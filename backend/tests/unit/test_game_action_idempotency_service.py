import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from models import Session
from services import game_action_idempotency_service as service


def _session_with_record(key: str, record: dict) -> Session:
    return Session(
        id="session-idempotency",
        module_id="module-idempotency",
        game_state={service.ACTION_IDEMPOTENCY_STATE_KEY: {key: record}},
    )


def test_fresh_pending_record_still_rejects_duplicate():
    key = "fresh-key"
    fingerprint = "same-fingerprint"
    session = _session_with_record(key, {
        "status": "pending",
        "fingerprint": fingerprint,
        "created_at": datetime.now(timezone.utc).isoformat(),
    })

    with pytest.raises(HTTPException, match="already in progress") as exc:
        service.get_cached_action_response(session, key=key, fingerprint=fingerprint)

    assert exc.value.status_code == 409


def test_stale_pending_record_reports_unknown_outcome_without_replaying():
    key = "stale-key"
    fingerprint = "same-fingerprint"
    stale_created_at = datetime.now(timezone.utc) - timedelta(
        seconds=service.ACTION_IDEMPOTENCY_PENDING_TTL_SECONDS + 1,
    )
    session = _session_with_record(key, {
        "status": "pending",
        "fingerprint": fingerprint,
        "user_id": "old-worker",
        "created_at": stale_created_at.isoformat(),
    })

    with pytest.raises(HTTPException, match="unknown outcome") as exc:
        service.get_cached_action_response(
            session,
            key=key,
            fingerprint=fingerprint,
        )

    assert exc.value.status_code == 409
    assert session.game_state[service.ACTION_IDEMPOTENCY_STATE_KEY][key]["created_at"] == stale_created_at.isoformat()


def test_malformed_legacy_pending_record_is_treated_as_unknown_outcome():
    key = "legacy-key"
    fingerprint = "same-fingerprint"
    session = _session_with_record(key, {
        "status": "pending",
        "fingerprint": fingerprint,
    })

    with pytest.raises(HTTPException, match="unknown outcome") as exc:
        service.get_cached_action_response(
            session,
            key=key,
            fingerprint=fingerprint,
        )

    assert exc.value.status_code == 409


def test_completed_tombstone_blocks_reexecution_when_response_was_evicted():
    key = "evicted-key"
    fingerprint = "same-fingerprint"
    session = _session_with_record(key, {
        "status": "completed_tombstone",
        "fingerprint": fingerprint,
        "completed_at": "2026-07-13T00:00:00Z",
    })

    with pytest.raises(HTTPException, match="no longer cached") as exc:
        service.get_cached_action_response(session, key=key, fingerprint=fingerprint)

    assert exc.value.status_code == 409


def test_pruning_keeps_unresolved_records_and_replaces_old_responses_with_tombstones():
    records = {
        "pending-old": {
            "status": "pending",
            "fingerprint": "pending-fingerprint",
            "created_at": "2026-07-01T00:00:00Z",
        },
    }
    total_completed = service.MAX_ACTION_IDEMPOTENCY_RECORDS + 3
    for index in range(total_completed):
        records[f"completed-{index:02d}"] = {
            "status": "completed",
            "fingerprint": f"fingerprint-{index}",
            "response": {"type": "exploration", "narrative": f"turn-{index}"},
            "created_at": f"2026-07-12T00:{index:02d}:00Z",
            "completed_at": f"2026-07-12T00:{index:02d}:30Z",
        }

    pruned = service._prune_records(records)

    assert pruned["pending-old"]["status"] == "pending"
    full_responses = [
        record for record in pruned.values()
        if record.get("status") == "completed" and isinstance(record.get("response"), dict)
    ]
    assert len(full_responses) == service.MAX_ACTION_IDEMPOTENCY_RECORDS
    for index in range(3):
        tombstone = pruned[f"completed-{index:02d}"]
        assert tombstone["status"] == "completed_tombstone"
        assert tombstone["fingerprint"] == f"fingerprint-{index}"
        assert "response" not in tombstone


@pytest.mark.asyncio
async def test_action_idempotency_lock_serializes_waiters_and_is_reclaimed():
    lock_id = ("session-lock", "user-lock", "key-lock")
    first_entered = asyncio.Event()
    release_first = asyncio.Event()
    order: list[str] = []

    async def first():
        async with service.action_idempotency_lock(*lock_id):
            order.append("first-enter")
            first_entered.set()
            await release_first.wait()
            order.append("first-exit")

    async def second():
        await first_entered.wait()
        async with service.action_idempotency_lock(*lock_id):
            order.append("second-enter")

    first_task = asyncio.create_task(first())
    second_task = asyncio.create_task(second())
    await first_entered.wait()
    await asyncio.sleep(0)
    assert order == ["first-enter"]

    release_first.set()
    await asyncio.gather(first_task, second_task)

    assert order == ["first-enter", "first-exit", "second-enter"]
    assert lock_id not in service._locks
    assert lock_id not in service._lock_users


@pytest.mark.asyncio
async def test_cancelled_lock_waiter_releases_its_reference():
    lock_id = ("session-cancel", "user-cancel", "key-cancel")
    owner_entered = asyncio.Event()
    release_owner = asyncio.Event()

    async def owner():
        async with service.action_idempotency_lock(*lock_id):
            owner_entered.set()
            await release_owner.wait()

    async def waiter():
        async with service.action_idempotency_lock(*lock_id):
            raise AssertionError("cancelled waiter must not enter")

    owner_task = asyncio.create_task(owner())
    await owner_entered.wait()
    waiter_task = asyncio.create_task(waiter())
    await asyncio.sleep(0)
    waiter_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter_task

    assert service._lock_users[lock_id] == 1
    release_owner.set()
    await owner_task
    assert lock_id not in service._locks
    assert lock_id not in service._lock_users
