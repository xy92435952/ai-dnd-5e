"""Original rest requests survive reload, retention and current-control changes."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from api.auth import create_token
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_character_controllers import room  # noqa: F401

pytestmark = pytest.mark.integration

def auth(user):
    return {"Authorization": f"Bearer {create_token(user.id, user.username)}"}

async def post_rest(client, session, user, body, rest_type="short"):
    return await client.post(f"/game/sessions/{session.id}/rest?rest_type={rest_type}", headers=auth(user), json=body)


async def test_rest_retry_after_retention_never_reexecutes(client, db_session, sample_session, sample_character, sample_user):
    first = None
    for i in range(9):
        response = await post_rest(client, sample_session, sample_user, {"request_id": f"rest-{i}"})
        assert response.status_code == 200, response.text
        if i == 0: first = response.json()
    await db_session.refresh(sample_session); await db_session.refresh(sample_character)
    saved = deepcopy((sample_session.game_state, sample_character.class_resources, sample_session.session_revision))
    retry = await post_rest(client, sample_session, sample_user, {"request_id": "rest-0"})
    assert retry.status_code == 410, retry.text
    await db_session.refresh(sample_session); await db_session.refresh(sample_character)
    assert (sample_session.game_state, sample_character.class_resources, sample_session.session_revision) == saved
    assert read_gameplay_state(sample_session).world.clock.elapsed_minutes == 540
    assert first["world_time_minutes"] == 60


async def test_original_payload_revision_and_concurrent_replay(client, db_session, sample_session, sample_character, sample_user):
    sample_character.hp_current, sample_character.hit_dice_remaining = 1, 1
    await db_session.commit()
    request = {"request_id": str(uuid4()), "expected_revision": int(sample_session.session_revision or 0)}
    replies = await asyncio.gather(*(post_rest(client, sample_session, sample_user, request) for _ in range(2)))
    assert all(r.status_code == 200 for r in replies)
    assert replies[0].json() == replies[1].json()
    changed = await post_rest(client, sample_session, sample_user, {**request, "hit_dice": {sample_character.id: 1}})
    assert changed.status_code == 409
    await db_session.refresh(sample_session); await db_session.refresh(sample_character)
    assert sample_character.hp_current == 1 and sample_character.hit_dice_remaining == 1
    assert read_gameplay_state(sample_session).world.clock.elapsed_minutes == 60
    stale = await post_rest(client, sample_session, sample_user, {**request, "request_id": str(uuid4())})
    assert stale.status_code == 409 and "未执行" in stale.json()["detail"]


@pytest.mark.parametrize("after", [False, True])
async def test_saved_request_with_actual_commit_fault(client, db_session, sample_session, sample_character, sample_user, monkeypatch, after):
    from sqlalchemy.ext.asyncio import AsyncSession
    sample_character.hp_current = 1
    await db_session.commit()
    body = {"request_id": str(uuid4()), "expected_revision": int(sample_session.session_revision or 0)}
    commit = AsyncSession.commit
    async def fail(db):
        if after: await commit(db)
        raise RuntimeError("rest recovery commit fault")
    monkeypatch.setattr(AsyncSession, "commit", fail)
    with pytest.raises(RuntimeError, match="rest recovery commit fault"):
        await post_rest(client, sample_session, sample_user, body)
    monkeypatch.setattr(AsyncSession, "commit", commit)
    recovered = await post_rest(client, sample_session, sample_user, body)
    assert recovered.status_code == 200, recovered.text
    await db_session.refresh(sample_session)
    assert read_gameplay_state(sample_session).world.clock.elapsed_minutes == 60
    assert len(read_gameplay_state(sample_session).rests.commands) == 1
    saved = deepcopy(sample_session.game_state)
    assert (await post_rest(client, sample_session, sample_user, body)).json() == recovered.json()
    await db_session.refresh(sample_session)
    assert sample_session.game_state == saved


@pytest.mark.parametrize("after", [False, True])
async def test_hit_die_fault_recovers_original_roll_and_current_snapshot(client, db_session, sample_session, sample_character, sample_user, monkeypatch, after):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import character_rest_service
    sample_character.level, sample_character.hp_current, sample_character.hit_dice_remaining = 3, 1, 3
    await db_session.commit()
    rest = await post_rest(client, sample_session, sample_user, {"request_id": "dice-rest"})
    assert rest.status_code == 200
    await db_session.refresh(sample_session)
    rolls = []
    def roll(notation):
        rolls.append(notation)
        return {"total": 2, "rolls": [2]}
    monkeypatch.setattr(character_rest_service, "roll_dice", roll)
    url = f"/game/sessions/{sample_session.id}/rest/dice-rest/hit-die"
    body = {"character_id": sample_character.id, "request_id": "die-recovery",
            "expected_revision": sample_session.session_revision}
    commit = AsyncSession.commit
    async def fail(db):
        if after: await commit(db)
        raise RuntimeError("die commit fault")
    monkeypatch.setattr(AsyncSession, "commit", fail)
    with pytest.raises(RuntimeError, match="die commit fault"):
        await client.post(url, headers=auth(sample_user), json=body)
    monkeypatch.setattr(AsyncSession, "commit", commit)
    done = await client.post(url, headers=auth(sample_user), json=body)
    assert done.status_code == 200, done.text
    assert len(rolls) == (1 if after else 2)
    assert done.json()["hit_dice_remaining"] == 2 and done.json()["hp_current"] == 5
    snapshot = await client.get(f"/game/sessions/{sample_session.id}", headers=auth(sample_user))
    assert snapshot.json()["player"]["hit_dice_remaining"] == 2
    replay = await client.post(url, headers=auth(sample_user), json=body)
    assert replay.json() == done.json() and len(rolls) == (1 if after else 2)
    await db_session.refresh(sample_session)
    assert read_gameplay_state(sample_session).world.clock.elapsed_minutes == 60
    assert "commands" not in snapshot.json()["game_state"]["gameplay"]
    assert "fingerprint" not in snapshot.text and "hit_die_history" not in snapshot.text


async def test_legacy_hit_die_retention_keeps_tombstone(client, db_session, sample_session, sample_character, sample_user, monkeypatch):
    from services import character_rest_service
    monkeypatch.setattr(character_rest_service, "roll_dice", lambda _: {"total": 1, "rolls": [1]})
    sample_character.level, sample_character.hp_current, sample_character.hit_dice_remaining = 3, 1, 3
    await db_session.commit()
    assert (await post_rest(client, sample_session, sample_user, {"request_id": "legacy-rest"})).status_code == 200
    url = f"/game/sessions/{sample_session.id}/rest/legacy-rest/hit-die"
    first = await client.post(url, headers=auth(sample_user), json={"character_id": sample_character.id, "request_id": "legacy-die"})
    assert first.status_code == 200
    await db_session.refresh(sample_session)
    state = read_gameplay_state(sample_session)
    # An imported bounded legacy ledger has no command identities.
    state.rests.commands.clear(); state.rests.hit_die_history.clear()
    for i in range(80):
        state.rests.hit_dice_results[f"old-{i}"] = deepcopy(first.json())
    write_gameplay_state(sample_session, state); await db_session.commit()
    second = await client.post(url, headers=auth(sample_user), json={"character_id": sample_character.id, "request_id": "fresh-die"})
    assert second.status_code == 200
    expired = await client.post(url, headers=auth(sample_user), json={"character_id": sample_character.id, "request_id": "legacy-die"})
    assert expired.status_code == 410, expired.text
    await db_session.refresh(sample_character)
    assert sample_character.hit_dice_remaining == 1


async def test_pending_agreement_retry_cannot_mutate_dice_and_handoff_checks_authority(client, db_session, sample_session, sample_character, sample_user):
    from models import Character, User, SessionMember
    from services.character_control_service import set_character_control
    guest = User(id=str(uuid4()), username=str(uuid4()), password_hash="unused")
    peer = Character(id=str(uuid4()), session_id=sample_session.id, user_id=guest.id, is_player=True,
                     name="Guest", race="Human", char_class="Fighter", level=3, hp_current=1,
                     derived=sample_character.derived, ability_scores=sample_character.ability_scores, hit_dice_remaining=3)
    db_session.add_all([guest, peer,
        SessionMember(session_id=sample_session.id, user_id=sample_user.id, character_id=sample_character.id, role="host"),
        SessionMember(session_id=sample_session.id, user_id=guest.id, character_id=peer.id, role="player")])
    sample_session.is_multiplayer, sample_session.host_user_id = True, sample_user.id
    set_character_control(sample_session, peer, user_id=guest.id)
    await db_session.commit()
    proposal = {"request_id": "guest-proposal", "hit_dice": {peer.id: 1}, "expected_revision": int(sample_session.session_revision or 0)}
    first = await post_rest(client, sample_session, guest, proposal)
    assert first.status_code == 200 and first.json()["status"] == "awaiting_consent"
    same = await post_rest(client, sample_session, guest, proposal)
    assert same.json() == first.json()
    changed = await post_rest(client, sample_session, guest, {**proposal, "hit_dice": {peer.id: 2}})
    assert changed.status_code == 409
    changed = await client.post(f"/game/sessions/{sample_session.id}/characters/{peer.id}/controller", headers=auth(guest), json={"kind": "ai"})
    assert changed.status_code == 200, changed.text
    old_user = await post_rest(client, sample_session, guest, proposal)
    assert old_user.status_code == 403
    host = await post_rest(client, sample_session, sample_user, {"proposal_id": "guest-proposal"})
    assert host.status_code == 200 and host.json()["status"] == "cancelled"
    await db_session.refresh(sample_session); await db_session.refresh(peer)
    assert read_gameplay_state(sample_session).world.clock.elapsed_minutes == 0
    assert peer.hit_dice_remaining == 3



async def test_current_ai_driver_can_recover_old_hit_die_but_former_controller_cannot(client, db_session, room, monkeypatch):
    from services import character_rest_service
    from services.character_control_service import set_character_control
    session, host, host_char, guest, peer, *_ = room
    peer.hp_current, peer.hit_dice_remaining, peer.level = 1, 3, 3
    set_character_control(session, peer, user_id=guest.id)
    await db_session.commit()
    assert (await post_rest(client, session, host, {"request_id": "party-dice"})).status_code == 200
    assert (await post_rest(client, session, guest, {"proposal_id": "party-dice"})).json()["status"] == "completed"
    monkeypatch.setattr(character_rest_service, "roll_dice", lambda _: {"total": 1, "rolls": [1]})
    url = f"/game/sessions/{session.id}/rest/party-dice/hit-die"
    body = {"request_id": "guest-die", "character_id": peer.id}
    original = await client.post(url, headers=auth(guest), json=body)
    assert original.status_code == 200, original.text
    changed = await client.post(f"/game/sessions/{session.id}/characters/{peer.id}/controller", headers=auth(guest), json={"kind": "ai"})
    assert changed.status_code == 200
    denied = await client.post(url, headers=auth(guest), json=body)
    assert denied.status_code == 403
    recovered = await client.post(url, headers=auth(host), json=body)
    assert recovered.status_code == 200 and recovered.json() == original.json()
    await db_session.refresh(peer)
    assert peer.hit_dice_remaining == 2


@pytest.mark.parametrize("remaining", [0, None, 2])
async def test_session_snapshot_exposes_real_hit_dice_including_zero(client, db_session, sample_session, sample_character, sample_user, remaining):
    sample_character.level, sample_character.hit_dice_remaining = 3, remaining
    await db_session.commit()
    response = await client.get(f"/game/sessions/{sample_session.id}", headers=auth(sample_user))
    assert response.status_code == 200
    assert response.json()["player"]["hit_dice_remaining"] == (3 if remaining is None else remaining)


async def test_retained_legacy_rest_is_adopted_before_eviction(client, db_session, sample_session, sample_user):
    original = await post_rest(client, sample_session, sample_user, {"request_id": "legacy"})
    assert original.status_code == 200
    await db_session.refresh(sample_session)
    state = read_gameplay_state(sample_session)
    state.rests.commands.clear(); state.rests.rest_history.clear()
    write_gameplay_state(sample_session, state); await db_session.commit()
    for i in range(8):
        assert (await post_rest(client, sample_session, sample_user, {"request_id": f"next-{i}"})).status_code == 200
    old = await post_rest(client, sample_session, sample_user, {"request_id": "legacy"})
    assert old.status_code == 410
    await db_session.refresh(sample_session)
    assert read_gameplay_state(sample_session).world.clock.elapsed_minutes == 540
