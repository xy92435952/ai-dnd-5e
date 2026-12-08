import asyncio
import hashlib
import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from models import Session

MAX_ACTION_IDEMPOTENCY_RECORDS = 20
ACTION_IDEMPOTENCY_STATE_KEY = "action_idempotency"
ACTION_IDEMPOTENCY_PENDING_TTL_SECONDS = 300

_locks: dict[tuple[str, str, str], asyncio.Lock] = {}
_lock_users: dict[tuple[str, str, str], int] = {}
_locks_guard = asyncio.Lock()


def normalize_idempotency_key(raw_key: Optional[str]) -> str:
    return (raw_key or "").strip()


@asynccontextmanager
async def action_idempotency_lock(session_id: str, user_id: str, key: str):
    """Serialize one idempotency key and reclaim its process-local lock safely."""
    lock_id = (session_id, user_id, key)
    async with _locks_guard:
        lock = _locks.get(lock_id)
        if lock is None:
            lock = asyncio.Lock()
            _locks[lock_id] = lock
        _lock_users[lock_id] = _lock_users.get(lock_id, 0) + 1

    acquired = False
    try:
        await lock.acquire()
        acquired = True
        yield
    finally:
        if acquired:
            lock.release()
        async with _locks_guard:
            remaining = _lock_users.get(lock_id, 1) - 1
            if remaining <= 0:
                _lock_users.pop(lock_id, None)
                if _locks.get(lock_id) is lock:
                    _locks.pop(lock_id, None)
            else:
                _lock_users[lock_id] = remaining


def action_payload_fingerprint(
    *,
    user_id: str,
    action_text: str,
    action_source: str,
    session_id: str,
    character_id: str | None = None,
    combat_id: str | None = None,
    expected_turn_token: str | None = None,
) -> str:
    payload = {
        "session_id": session_id,
        "user_id": user_id,
        "action_text": action_text,
        "action_source": action_source,
    }
    if character_id is not None:
        payload["character_id"] = character_id
    if combat_id is not None or expected_turn_token is not None:
        payload.update(combat_id=combat_id, expected_turn_token=expected_turn_token)
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def get_cached_action_response(
    session: Session,
    *,
    key: str,
    fingerprint: str,
    viewer_user_id: str | None = None,
) -> dict[str, Any] | None:
    record = _get_record(session, key)
    if not record:
        return None
    _assert_same_fingerprint(record, fingerprint)
    if record.get("status") == "completed":
        if isinstance(record.get("response"), dict):
            from services.exploration_reaction_service import project_saved_exploration_response
            return project_saved_exploration_response(session, record['response'],
                viewer_user_id=viewer_user_id)
        raise HTTPException(
            409,
            "Completed action response is no longer cached; refresh session state and use a new idempotency key",
        )
    if record.get("status") == "completed_tombstone":
        raise HTTPException(
            409,
            "Completed action response is no longer cached; refresh session state and use a new idempotency key",
        )
    if record.get("status") == "pending":
        if _is_pending_record_expired(record):
            raise HTTPException(
                409,
                "Previous action lease expired with an unknown outcome; refresh session state before retrying with a new idempotency key",
            )
        raise HTTPException(409, "Action is already in progress; retry with the same idempotency key after it completes")
    return None


def action_attack_receipt(session: Session, *, key: str, user_id: str) -> dict | None:
    record = _get_record(session, key)
    if record is not None and record.get("user_id") == user_id and record.get("status") == "completed":
        return record.get("combat_attack_receipt")
    return None


def action_receipt_status(session: Session, *, key: str, user_id: str) -> str:
    """Read an actor's delivery status without replaying or exposing narrative."""
    record = _get_record(session, key)
    if not record:
        return "not_found"
    if record.get("user_id") != user_id:
        raise HTTPException(403, "不能读取其他玩家的行动回执")
    if record.get("status") in {"completed", "completed_tombstone"}:
        return "completed"
    if record.get("status") == "pending":
        return "unknown" if _is_pending_record_expired(record) else "pending"
    return "unknown"


def mark_action_pending(
    session: Session,
    *,
    key: str,
    fingerprint: str,
    user_id: str,
) -> None:
    state = dict(session.game_state or {})
    records = dict(state.get(ACTION_IDEMPOTENCY_STATE_KEY) or {})
    record = records.get(key)
    if record:
        _assert_same_fingerprint(record, fingerprint)
        if record.get("status") in {"completed", "completed_tombstone"}:
            return
    records[key] = {
        "status": "pending",
        "fingerprint": fingerprint,
        "user_id": user_id,
        "created_at": _utc_now_iso(),
    }
    state[ACTION_IDEMPOTENCY_STATE_KEY] = _prune_records(records)
    session.game_state = state
    flag_modified(session, "game_state")


def mark_action_completed(
    session: Session,
    *,
    key: str,
    fingerprint: str,
    response: dict[str, Any],
    combat_attack_receipt: dict | None = None,
) -> None:
    state = dict(session.game_state or {})
    records = dict(state.get(ACTION_IDEMPOTENCY_STATE_KEY) or {})
    records[key] = {
        **dict(records.get(key) or {}),
        "status": "completed",
        "fingerprint": fingerprint,
        "response": _json_safe_response(response),
        "completed_at": _utc_now_iso(),
    }
    if combat_attack_receipt is not None:
        records[key]["combat_attack_receipt"] = combat_attack_receipt
    state[ACTION_IDEMPOTENCY_STATE_KEY] = _prune_records(records)
    session.game_state = state
    flag_modified(session, "game_state")


def clear_action_pending(
    session: Session,
    *,
    key: str,
    fingerprint: str,
) -> bool:
    state = dict(session.game_state or {})
    records = dict(state.get(ACTION_IDEMPOTENCY_STATE_KEY) or {})
    record = records.get(key)
    if not record:
        return False
    _assert_same_fingerprint(record, fingerprint)
    if record.get("status") != "pending":
        return False
    records.pop(key, None)
    state[ACTION_IDEMPOTENCY_STATE_KEY] = records
    session.game_state = state
    flag_modified(session, "game_state")
    return True


async def persist_pending_record(db: AsyncSession, session: Session, *, key: str, fingerprint: str, user_id: str) -> None:
    mark_action_pending(session, key=key, fingerprint=fingerprint, user_id=user_id)
    await db.commit()


async def persist_completed_record(db: AsyncSession, session: Session, *, key: str, fingerprint: str, response: dict[str, Any]) -> None:
    mark_action_completed(session, key=key, fingerprint=fingerprint, response=response)
    await db.commit()


async def clear_pending_record(db: AsyncSession, session_id: str, *, key: str, fingerprint: str) -> None:
    await db.rollback()
    fresh_session = await db.get(Session, session_id)
    if fresh_session and clear_action_pending(fresh_session, key=key, fingerprint=fingerprint):
        await db.commit()


def _get_record(session: Session, key: str) -> dict[str, Any] | None:
    records = ((session.game_state or {}).get(ACTION_IDEMPOTENCY_STATE_KEY) or {})
    record = records.get(key)
    return dict(record) if isinstance(record, dict) else None


def _assert_same_fingerprint(record: dict[str, Any], fingerprint: str) -> None:
    existing = record.get("fingerprint")
    if existing and existing != fingerprint:
        raise HTTPException(409, "Idempotency key already used for a different action")


def _is_pending_record_expired(
    record: dict[str, Any],
    *,
    now: datetime | None = None,
    ttl_seconds: int = ACTION_IDEMPOTENCY_PENDING_TTL_SECONDS,
) -> bool:
    created_at = record.get("created_at")
    if not isinstance(created_at, str) or not created_at.strip():
        # Legacy/malformed pending records cannot prove that work is still
        # active. Treat them as stale so a crashed request cannot block forever.
        return True
    try:
        parsed = datetime.fromisoformat(created_at.strip().replace("Z", "+00:00"))
    except ValueError:
        return True
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current - parsed.astimezone(timezone.utc) >= timedelta(seconds=max(0, ttl_seconds))


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _prune_records(records: dict[str, Any]) -> dict[str, Any]:
    """Bound full response payloads without forgetting that older keys completed."""
    pruned = {
        key: dict(record) if isinstance(record, dict) else record
        for key, record in records.items()
    }
    completed_with_responses = sorted(
        (
            (key, record)
            for key, record in pruned.items()
            if isinstance(record, dict)
            and record.get("status") == "completed"
            and isinstance(record.get("response"), dict)
            and not record['response'].get('pending_activity')
        ),
        key=lambda item: (
            item[1].get("completed_at")
            or item[1].get("created_at")
            or "",
        ),
    )
    pinned_count = sum(isinstance(record, dict) and isinstance(record.get('response'), dict)
                       and bool(record['response'].get('pending_activity')) for record in pruned.values())
    keep = max(0, MAX_ACTION_IDEMPOTENCY_RECORDS - pinned_count)
    evicted = completed_with_responses[:-keep] if keep else completed_with_responses
    for key, record in evicted:
        pruned[key] = {
            field: record[field]
            for field in ("status", "fingerprint", "user_id", "created_at", "completed_at")
            if field in record
        }
        pruned[key]["status"] = "completed_tombstone"

    for key, record in list(pruned.items()):
        if (
            isinstance(record, dict)
            and record.get("status") == "completed"
            and not isinstance(record.get("response"), dict)
        ):
            pruned[key] = {
                field: record[field]
                for field in ("fingerprint", "user_id", "created_at", "completed_at")
                if field in record
            }
            pruned[key]["status"] = "completed_tombstone"
    return pruned


def _json_safe_response(response: dict[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(response, ensure_ascii=False, default=str))
