"""HTTP turn commands survive retries, changed turns and combat deletion."""
import asyncio
from copy import deepcopy

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import CombatState, User, Character, SessionMember
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.character_control_service import set_character_control

pytestmark = pytest.mark.integration


@pytest.fixture
async def turn_battle(db_session, sample_session, sample_character, sample_user, combat_turn_intent):
    session, hero = sample_session, sample_character
    session.combat_active = True
    session.game_state = {**session.game_state, "enemies": [{
        "id": "enemy", "name": "Guard", "hp_current": 100,
        "derived": {"hp_max": 100, "ac": 12}}]}
    combat = CombatState(session_id=session.id, current_turn_index=0, round_number=1,
        turn_order=[{"character_id": hero.id, "name": hero.name, "is_player": True},
                    {"character_id": "enemy", "name": "Guard", "is_enemy": True}],
        turn_states={}, entity_positions={hero.id: {"x": 5, "y": 5}, "enemy": {"x": 6, "y": 5}})
    db_session.add(combat)
    await db_session.commit()
    headers = {"Authorization": f"Bearer {create_token(sample_user.id, sample_user.username)}"}
    intent = await combat_turn_intent(session.id)
    return session, hero, combat, headers, intent


@pytest.mark.parametrize("kind", ["end-turn", "delay-turn"])
async def test_turn_command_retries_advance_once_even_with_new_pending_work(client, db_session, turn_battle, kind):
    session, hero, combat, headers, intent = turn_battle
    url = f"/game/combat/{session.id}/{kind}"
    responses = await asyncio.gather(*(client.post(url, headers=headers, json=intent) for _ in range(3)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert all(r.json() == responses[0].json() for r in responses)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert session.combat_revision == 1
    assert combat.turn_order[combat.current_turn_index]["character_id"] == "enemy"
    assert len(read_gameplay_state(session).adjudication.combat_commands) == 1
    combat.turn_states = {"enemy": {"pending_attack": {"hit": True}}}
    await db_session.commit()
    retry = await client.post(url, headers=headers, json=intent)
    assert retry.status_code == 200 and retry.json() == responses[0].json(), retry.text
    changed = await client.post(url, headers=headers, json={**intent, "request_id": "new-stale-command"})
    assert changed.status_code == 409 and "stale" in changed.text
    await db_session.refresh(session)
    assert session.combat_revision == 1


@pytest.mark.parametrize("kind", ["end-turn", "delay-turn"])
@pytest.mark.parametrize("missing", ["body", "combat_id", "request_id", "expected_turn_token"])
async def test_turn_command_requires_complete_context(client, db_session, turn_battle, kind, missing):
    session, _, combat, headers, intent = turn_battle
    body = None if missing == "body" else {key: value for key, value in intent.items() if key != missing}
    response = await client.post(f"/game/combat/{session.id}/{kind}", headers=headers, json=body)
    assert response.status_code == 422, response.text
    await db_session.refresh(combat)
    assert combat.current_turn_index == 0 and combat.round_number == 1


async def test_command_id_cannot_change_end_to_delay_or_options(client, turn_battle):
    session, _, _, headers, intent = turn_battle
    url = f"/game/combat/{session.id}"
    first = await client.post(url + "/end-turn", headers=headers, json=intent)
    assert first.status_code == 200, first.text
    for endpoint, extra in [("end-turn", {"use_bardic_inspiration": True}), ("delay-turn", {})]:
        changed = await client.post(url + "/" + endpoint, headers=headers, json={**intent, **extra})
        assert changed.status_code == 409 and "请求 ID" in changed.text


async def test_end_turn_receipt_survives_completed_combat_and_cannot_enter_new_battle(client, db_session, turn_battle):
    session, _, combat, headers, intent = turn_battle
    state = deepcopy(session.game_state)
    state["enemies"][0]["hp_current"] = 0
    session.game_state = state
    await db_session.commit()
    url = f"/game/combat/{session.id}/end-turn"
    result = await client.post(url, headers=headers, json=intent)
    assert result.status_code == 200 and result.json()["combat_over"] is True, result.text
    assert await db_session.scalar(select(CombatState).where(CombatState.id == intent["combat_id"])) is None
    retry = await client.post(url, headers=headers, json=intent)
    assert retry.status_code == 200 and retry.json() == result.json(), retry.text
    await db_session.refresh(session)
    session.combat_active = True
    fresh = CombatState(session_id=session.id, current_turn_index=0, round_number=1,
                        turn_order=deepcopy(combat.turn_order), turn_states={})
    db_session.add(fresh)
    await db_session.commit()
    replay = await client.post(url, headers=headers, json=intent)
    assert replay.status_code == 200 and replay.json() == result.json(), replay.text
    late = await client.post(url, headers=headers, json={**intent, "request_id": "old-battle-new-id"})
    assert late.status_code == 409
    await db_session.refresh(fresh)
    assert fresh.current_turn_index == 0


async def test_evicted_receipt_is_not_reexecuted(client, db_session, turn_battle):
    session, _, combat, headers, intent = turn_battle
    url = f"/game/combat/{session.id}/end-turn"
    first = await client.post(url, headers=headers, json=intent)
    assert first.status_code == 200
    await db_session.refresh(session)
    state = read_gameplay_state(session)
    next(iter(state.adjudication.combat_commands.values())).response = None
    write_gameplay_state(session, state)
    await db_session.commit()
    retry = await client.post(url, headers=headers, json=intent)
    assert retry.status_code == 409 and "回执已过期" in retry.text
    await db_session.refresh(combat)
    assert combat.current_turn_index == 1


async def test_room_member_cannot_replay_another_players_command(client, db_session, turn_battle, sample_user):
    session, hero, _, headers, intent = turn_battle
    guest = User(id="turn-guest", username="turn-guest", password_hash="unused")
    guest_char = Character(id="turn-guest-char", user_id=guest.id, session_id=session.id,
                           is_player=True, name="Guest", race="Human", char_class="Fighter", level=1,
                           ability_scores=hero.ability_scores, derived=hero.derived, hp_current=12)
    session.is_multiplayer = True
    session.host_user_id = sample_user.id
    session.room_code = "192837"
    db_session.add_all([guest, guest_char,
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role="host"),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=guest_char.id, role="player")])
    await db_session.commit()
    url = f"/game/combat/{session.id}/end-turn"
    result = await client.post(url, headers=headers, json=intent)
    assert result.status_code == 200, result.text
    other = {"Authorization": f"Bearer {create_token(guest.id, guest.username)}"}
    forbidden = await client.post(url, headers=other, json=intent)
    assert forbidden.status_code == 403
    await db_session.refresh(session)
    assert session.combat_revision == 1


async def test_ai_delay_replay_uses_original_window_not_the_new_actor(client, db_session, turn_battle):
    session, hero, combat, headers, intent = turn_battle
    set_character_control(session, hero, user_id=None)
    await db_session.commit()
    url = f"/game/combat/{session.id}/delay-turn"
    first = await client.post(url, headers=headers, json=intent)
    assert first.status_code == 200, first.text
    retry = await client.post(url, headers=headers, json=intent)
    assert retry.status_code == 200 and retry.json() == first.json(), retry.text
    await db_session.refresh(combat)
    assert combat.current_turn_index == 0
    assert combat.turn_order[0]["character_id"] == "enemy"


@pytest.mark.parametrize("kind", ["end-turn", "delay-turn"])
async def test_failed_commit_rolls_back_both_turn_and_receipt(client, db_session, turn_battle, monkeypatch, kind):
    from api.combat import turns
    session, _, combat, headers, intent = turn_battle
    original = turns.commit_revisioned

    async def fail_before_commit(db, *args, **kwargs):
        await db.flush()
        raise RuntimeError("simulated commit failure")

    monkeypatch.setattr(turns, "commit_revisioned", fail_before_commit)
    url = f"/game/combat/{session.id}/{kind}"
    with pytest.raises(RuntimeError, match="simulated commit failure"):
        await client.post(url, headers=headers, json=intent)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert session.combat_revision == 0
    assert combat.current_turn_index == 0 and combat.turn_order[0]["character_id"] != "enemy"
    assert not read_gameplay_state(session).adjudication.combat_commands
    monkeypatch.setattr(turns, "commit_revisioned", original)
    retry = await client.post(url, headers=headers, json=intent)
    assert retry.status_code == 200, retry.text


async def test_lost_post_commit_response_replays_without_another_broadcast(client, db_session, turn_battle, monkeypatch):
    from api.combat import turns
    session, _, combat, headers, intent = turn_battle
    broadcasts = []

    async def lose_response(*args, **kwargs):
        broadcasts.append(1)
        raise RuntimeError("simulated response loss")

    monkeypatch.setattr(turns, "_broadcast_combat", lose_response)
    url = f"/game/combat/{session.id}/end-turn"
    with pytest.raises(RuntimeError, match="simulated response loss"):
        await client.post(url, headers=headers, json=intent)
    retry = await client.post(url, headers=headers, json=intent)
    assert retry.status_code == 200 and retry.json()["combat_revision"] == 1, retry.text
    await db_session.refresh(combat)
    assert combat.current_turn_index == 1 and len(broadcasts) == 1
