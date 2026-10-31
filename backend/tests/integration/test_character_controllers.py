import json
import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock
from unittest.mock import Mock

import pytest

from api.auth import create_token
from api.deps import assert_can_act, assert_character_write_access
from fastapi import HTTPException
from models import Character, CombatState, SessionMember, User
from services.adjudication_service import register_pending_check, store_check_result
from services.character_control_service import set_character_control
from services.gameplay_domain import controller_for, initialize_gameplay, read_gameplay_state
from services.room_lifecycle_service import leave_room
from services.room_member_service import claim_character, transfer_host
from services.langgraph_client import langgraph_client

pytestmark = pytest.mark.integration


def auth(user):
    return {"Authorization": f"Bearer {create_token(user.id, user.username)}"}


@pytest.fixture
async def room(db_session, sample_session, sample_character, sample_user):
    guest = User(id="control-guest", username="control-guest", password_hash="unused")
    character = Character(id="control-guest-char", user_id=guest.id, session_id=sample_session.id,
                          is_player=True, name="Guest", race="Human", char_class="Fighter", level=1,
                          hp_current=5, derived=sample_character.derived, ability_scores=sample_character.ability_scores)
    sample_session.is_multiplayer = True
    sample_session.host_user_id = sample_user.id
    sample_session.room_code = "CTR123"
    sample_session.game_state = {**(sample_session.game_state or {}), "multiplayer": {
        "current_speaker_user_id": guest.id, "game_started": True,
    }}
    host_member = SessionMember(session_id=sample_session.id, user_id=sample_user.id,
                                character_id=sample_character.id, role="host", last_seen_at=datetime.utcnow())
    guest_member = SessionMember(session_id=sample_session.id, user_id=guest.id,
                                 character_id=character.id, role="player", last_seen_at=datetime.utcnow())
    db_session.add_all([guest, character, host_member, guest_member])
    initialize_gameplay(sample_session, [sample_character, character])
    await db_session.commit()
    return sample_session, sample_user, sample_character, guest, character, host_member, guest_member


async def pending_roll(db, session, user, character):
    record = register_pending_check(session, {"check_type": "运动", "dc": 15},
                                    character_id=character.id, user_id=user.id, action_text="lift the gate",
                                    visibility={"knowledge_scope": "actor", "visible_to_user_ids": [user.id]})
    result = {"check_id": record.id, "character_id": character.id, "d20": 7, "modifier": 3,
              "total": 10, "dc": 15, "success": False, "skill": "运动"}
    store_check_result(session, record, result)
    await db.commit()
    return record, result


async def test_leave_claim_preserves_roll_and_continues_original_character(client, db_session, room, monkeypatch):
    session, host, host_char, guest, guest_char, *_ = room
    record, rolled = await pending_roll(db_session, session, guest, guest_char)
    await leave_room(db_session, guest.id, session.id)
    assert controller_for(session, guest_char).kind == "ai"
    assert controller_for(session, guest_char).owner_user_id == guest.id
    denied = await client.post("/game/skill-check", headers=auth(guest), json={
        "session_id": session.id, "character_id": guest_char.id, "check_id": record.id})
    assert denied.status_code == 403

    # The host may complete the delegated character's check without changing seats.
    snapshot = await client.get(f"/game/sessions/{session.id}", headers=auth(host))
    assert snapshot.status_code == 200, snapshot.text
    assert snapshot.json()["player"]["id"] == host_char.id
    restored = snapshot.json()["game_state"]["last_turn"]["needs_check"]
    assert restored["character_id"] == guest_char.id
    assert restored["result"] == rolled
    replay = await client.post("/game/skill-check", headers=auth(host), json={
        "session_id": session.id, "character_id": guest_char.id, "check_id": record.id})
    assert replay.status_code == 200, replay.text
    assert replay.json()["d20"] == 7
    assert replay.json()["replayed"] is True

    from services.langgraph_client import langgraph_client
    dm = AsyncMock(return_value={"success": True, "result": json.dumps({
        "narrative": "The gate stays shut.", "needs_check": {"required": False}, "state_delta": {},
    })})
    monkeypatch.setattr(langgraph_client, "call_dm_agent", dm)
    continued = await client.post("/game/action", headers=auth(host), json={
        "session_id": session.id, "action_text": "ignored", "resolution_id": record.id, "idempotency_key": "handoff-continuation"})
    assert continued.status_code == 200, continued.text
    assert json.loads(dm.call_args.kwargs["game_state"])["current_actor_id"] == guest_char.id
    retried = await client.post("/game/action", headers=auth(host), json={
        "session_id": session.id, "action_text": "ignored", "resolution_id": record.id, "idempotency_key": "handoff-continuation"})
    assert retried.json() == continued.json()
    assert dm.await_count == 1
    await db_session.refresh(session)
    assert read_gameplay_state(session).adjudication.checks[record.id].phase == "completed"
    await claim_character(db_session, host.id, session.id, guest_char.id)
    assert controller_for(session, guest_char).user_id == host.id
    assert controller_for(session, host_char).kind == "ai"


async def test_pending_check_claim_moves_operator_and_keeps_private_scope(client, db_session, room):
    session, host, host_char, guest, guest_char, *_ = room
    record, rolled = await pending_roll(db_session, session, guest, guest_char)
    await leave_room(db_session, guest.id, session.id)
    await claim_character(db_session, host.id, session.id, guest_char.id)
    state = read_gameplay_state(session)
    transferred = state.adjudication.checks[record.id]
    assert transferred.result == rolled
    assert transferred.actor_user_id == host.id
    assert transferred.visibility["visible_to_user_ids"] == [host.id]
    restored = await client.get(f"/game/sessions/{session.id}", headers=auth(host))
    assert set(restored.json()["controlled_character_ids"]) == {host_char.id, guest_char.id}
    assert len(restored.json()["companions"]) == 1


async def test_departure_cancels_rest_consent_and_host_can_restart(client, db_session, room):
    session, host, _, guest, guest_char, *_ = room
    url = f"/game/sessions/{session.id}/rest?rest_type=short"
    response = await client.post(url, headers=auth(host), json={"request_id": "old-consent"})
    assert response.json()["status"] == "awaiting_consent"
    await leave_room(db_session, guest.id, session.id)
    state = read_gameplay_state(session)
    assert state.rests.pending is None
    assert state.world.clock.elapsed_minutes == 0
    old_retry = await client.post(url, headers=auth(host), json={"request_id": "old-consent"})
    assert old_retry.json()["status"] == "cancelled"
    new_rest = await client.post(url, headers=auth(host), json={"request_id": "new-consent", "hit_dice": {guest_char.id: 1}})
    assert new_rest.status_code == 200, new_rest.text
    assert new_rest.json()["status"] == "completed"
    assert new_rest.json()["world_time_minutes"] == 60


async def test_reclaiming_same_character_does_not_cancel_existing_consent(client, db_session, room):
    session, host, character, *_ = room
    proposal = await client.post(f"/game/sessions/{session.id}/rest?rest_type=short",
                                 headers=auth(host), json={"request_id": "keep-consent"})
    assert proposal.json()["status"] == "awaiting_consent"
    await claim_character(db_session, host.id, session.id, character.id)
    assert read_gameplay_state(session).rests.pending.id == "keep-consent"


async def test_delegation_keeps_identity_but_changes_authority_and_initiative(client, db_session, room):
    session, host, _, guest, character, *_ = room
    session.combat_active = True
    combat = CombatState(session_id=session.id, turn_order=[{
        "character_id": character.id, "name": character.name, "initiative": 10,
        "is_player": True, "is_enemy": False}], current_turn_index=0, round_number=1)
    db_session.add(combat)
    await db_session.commit()
    endpoint = f"/game/sessions/{session.id}/characters/{character.id}/controller"
    response = await client.post(endpoint, headers=auth(guest), json={"kind": "ai"})
    assert response.status_code == 200, response.text
    await db_session.refresh(character)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert character.user_id == guest.id and character.is_player is True
    assert controller_for(session, character).owner_user_id == guest.id
    assert combat.turn_order[0]["is_player"] is False
    assert session.combat_revision == 1
    await assert_can_act(session, host.id, character.id, db_session)
    with pytest.raises(HTTPException) as forbidden:
        await assert_character_write_access(character, guest.id, db_session)
    assert forbidden.value.status_code == 403
    snapshot = await client.get(f"/game/combat/{session.id}", headers=auth(host))
    assert snapshot.status_code == 200, snapshot.text
    assert snapshot.json()["entities"][character.id]["is_player"] is False
    resume = await client.post(endpoint, headers=auth(guest), json={"kind": "human"})
    assert resume.status_code == 200, resume.text
    await db_session.refresh(session)
    await assert_can_act(session, guest.id, character.id, db_session)
    with pytest.raises(HTTPException):
        await assert_can_act(session, host.id, character.id, db_session)


async def test_host_cannot_delegate_or_claim_another_members_character(client, db_session, room):
    session, host, _, _, character, *_ = room
    response = await client.post(f"/game/sessions/{session.id}/characters/{character.id}/controller",
                                 headers=auth(host), json={"kind": "ai"})
    assert response.status_code == 403
    with pytest.raises(HTTPException) as claimed:
        await claim_character(db_session, host.id, session.id, character.id)
    assert claimed.value.status_code == 409


async def test_unbound_other_users_character_cannot_be_claimed(db_session, room):
    session, host, _, _, character, *_ = room
    orphan = Character(name="Private", user_id=character.user_id, is_player=True,
                        race="Human", char_class="Fighter", level=1, hp_current=1,
                        ability_scores=character.ability_scores, derived=character.derived)
    db_session.add(orphan)
    await db_session.commit()
    with pytest.raises(HTTPException) as forbidden:
        await claim_character(db_session, host.id, session.id, orphan.id)
    assert forbidden.value.status_code == 403


async def test_presence_driver_projection_does_not_write_or_reveal_to_other_viewers(client, db_session, room):
    session, host, host_char, guest, character, host_member, _ = room
    record, rolled = await pending_roll(db_session, session, host, host_char)
    set_character_control(session, host_char, user_id=None)
    host_member.last_seen_at = datetime.utcnow() - timedelta(minutes=1)
    await db_session.commit()
    before = session.game_state
    guest_snapshot = await client.get(f"/game/sessions/{session.id}", headers=auth(guest))
    assert guest_snapshot.json()["game_state"]["last_turn"]["needs_check"]["result"] == rolled
    host_snapshot = await client.get(f"/game/sessions/{session.id}", headers=auth(host))
    assert not host_snapshot.json()["game_state"]["last_turn"].get("needs_check")
    await db_session.refresh(session)
    assert session.game_state["gameplay"] == before["gameplay"]
    assert read_gameplay_state(session).adjudication.checks[record.id].actor_user_id == host.id


async def test_host_transfer_reassigns_ai_reaction_without_spending_resources(client, db_session, room):
    session, host, host_char, guest, _, *_ = room
    set_character_control(session, host_char, user_id=None)
    session.game_state = {**session.game_state, "pending_exploration_reaction": {
        "id": "already-rolled", "reactor_character_id": host_char.id,
        "reactor_user_id": host.id, "trap_resolution": {"rolled_damage": 8},
    }}
    await db_session.commit()
    await transfer_host(db_session, host.id, session.id, guest.id)
    pending = session.game_state["pending_exploration_reaction"]
    assert pending["reactor_user_id"] == guest.id
    assert pending["trap_resolution"]["rolled_damage"] == 8
    assert host_char.hp_current == 12


async def test_single_owner_can_control_companion_without_recreating_character(client, db_session, sample_session, sample_character, sample_user):
    companion = Character(name="Companion", race="Human", char_class="Fighter", level=1,
                          is_player=False, session_id=sample_session.id, hp_current=4,
                          ability_scores=sample_character.ability_scores, derived=sample_character.derived)
    db_session.add(companion)
    await db_session.flush()
    sample_session.game_state = {**sample_session.game_state, "companion_ids": [companion.id]}
    await db_session.commit()
    url = f"/game/sessions/{sample_session.id}/characters/{companion.id}/controller"
    first = await client.post(url, headers=auth(sample_user), json={"kind": "human"})
    second = await client.post(url, headers=auth(sample_user), json={"kind": "human"})
    assert first.status_code == 200, first.text
    assert first.json() == second.json()
    await db_session.refresh(companion)
    assert companion.hp_current == 4 and companion.is_player is False
    snapshot = await client.get(f"/game/sessions/{sample_session.id}", headers=auth(sample_user))
    assert set(snapshot.json()["controlled_character_ids"]) == {sample_character.id, companion.id}
    await db_session.refresh(sample_session)
    from services.character_roster import CharacterRoster
    roster = CharacterRoster(db_session, sample_session)
    assert companion.id in [c.id for c in await roster.party()]
    assert companion.id not in [c.id for c in await roster.companions()]


async def test_selected_solo_actor_is_authorized_and_bound_to_retry_key(client, db_session, sample_session, sample_character, sample_user, monkeypatch):
    companion = Character(name="Second hero", race="Human", char_class="Fighter", level=1,
                          is_player=False, session_id=sample_session.id, hp_current=4,
                          ability_scores=sample_character.ability_scores, derived=sample_character.derived)
    db_session.add(companion)
    await db_session.flush()
    sample_session.game_state = {**sample_session.game_state, "companion_ids": [companion.id]}
    set_character_control(sample_session, companion, user_id=sample_user.id)
    await db_session.commit()
    dm = AsyncMock(return_value={"success": True, "result": json.dumps({"narrative": "Second hero speaks.", "needs_check": {"required": False}})})
    monkeypatch.setattr(langgraph_client, "call_dm_agent", dm)
    body = {"session_id": sample_session.id, "character_id": companion.id, "action_text": "Ask the guard", "idempotency_key": "actor-key"}
    first = await client.post("/game/action", headers=auth(sample_user), json=body)
    assert first.status_code == 200, first.text
    assert json.loads(dm.call_args.kwargs["game_state"])["current_actor_id"] == companion.id
    changed = await client.post("/game/action", headers=auth(sample_user), json={**body, "character_id": sample_character.id})
    assert changed.status_code == 409
    assert dm.await_count == 1


async def test_cannot_select_other_human_or_take_over_online_member(client, room, monkeypatch):
    session, host, _, guest, character, *_ = room
    dm = AsyncMock()
    monkeypatch.setattr(langgraph_client, "call_dm_agent", dm)
    action = await client.post("/game/action", headers=auth(host), json={
        "session_id": session.id, "character_id": character.id, "action_text": "spend your gold"})
    assert action.status_code == 403
    takeover = await client.post(f"/game/sessions/{session.id}/ai-takeover", headers=auth(host),
                                 json={"request_id": "online-refused"})
    assert takeover.status_code == 409
    dm.assert_not_awaited()


async def test_offline_takeover_continues_saved_result_and_replays_once(client, db_session, room, monkeypatch):
    session, host, _, guest, character, _, guest_member = room
    record, rolled = await pending_roll(db_session, session, guest, character)
    guest_member.last_seen_at = datetime.utcnow() - timedelta(minutes=1)
    await db_session.commit()
    dm = AsyncMock(return_value={"success": True, "result": json.dumps({"narrative": "The gate stays shut.", "needs_check": {"required": False}})})
    monkeypatch.setattr(langgraph_client, "call_dm_agent", dm)
    generate = AsyncMock()
    monkeypatch.setattr(langgraph_client, "generate_takeover_action", generate)
    url = f"/game/sessions/{session.id}/ai-takeover"
    first = await client.post(url, headers=auth(host), json={"request_id": "resume-check"})
    second = await client.post(url, headers=auth(host), json={"request_id": "resume-check"})
    assert first.status_code == second.status_code == 200, (first.text, second.text)
    assert first.json() == second.json()
    dm.assert_awaited_once()
    generate.assert_not_awaited()
    await db_session.refresh(session)
    check = read_gameplay_state(session).adjudication.checks[record.id]
    assert check.phase == "completed" and check.result == rolled
    assert controller_for(session, character).kind == "ai"
    assert character.user_id == guest.id and character.is_player
    assert session.game_state["multiplayer"]["current_speaker_user_id"] == host.id


async def test_solo_ai_roll_is_retained_after_narration_failure(client, db_session, sample_session, sample_character, sample_user, monkeypatch):
    from api.game_routes import checks
    set_character_control(sample_session, sample_character, user_id=None)
    await db_session.commit()
    generate = AsyncMock(return_value="Push the gate")
    monkeypatch.setattr(langgraph_client, "generate_takeover_action", generate)
    dm = AsyncMock(side_effect=[
        {"success": True, "result": json.dumps({"narrative": "Roll Athletics.", "needs_check": {"required": True, "check_type": "运动", "dc": 15}})},
        {"success": False, "error": "temporary model outage"},
        {"success": True, "result": json.dumps({"narrative": "The gate responds to the saved result.", "needs_check": {"required": False}})},
    ])
    monkeypatch.setattr(langgraph_client, "call_dm_agent", dm)
    dice = Mock(wraps=checks.roll_skill_check)
    monkeypatch.setattr(checks, "roll_skill_check", dice)
    url = f"/game/sessions/{sample_session.id}/ai-takeover"
    body = {"character_id": sample_character.id, "request_id": "solo-ai-retry"}
    first = await client.post(url, headers=auth(sample_user), json=body)
    assert first.status_code == 200, first.text
    assert first.json()["retryable"] is True
    await db_session.refresh(sample_session)
    saved = read_gameplay_state(sample_session).adjudication
    original_roll = saved.checks[saved.active_check_id].result
    second = await client.post(url, headers=auth(sample_user), json=body)
    assert second.status_code == 200, second.text
    assert second.json()["narrative"] == "The gate responds to the saved result."
    assert dice.call_count == 1
    assert generate.await_count == 1
    assert json.loads(dm.call_args.kwargs["game_state"])["resolved_check"]["result"] == original_roll


async def test_reaction_retry_cannot_spend_twice_or_answer_a_new_prompt(client, db_session, sample_session, sample_character, sample_user):
    from services.exploration_reaction_service import persist_pending_exploration_reaction
    sample_character.char_class = "Bard"
    sample_character.known_spells = ["Feather Fall"]
    sample_character.equipment = {'gear': ['Small Feather']}
    sample_character.spell_slots = {"1st": 1}
    prompt = {"id": "reaction-once", "type": "feather_fall", "reactor_character_id": sample_character.id,
              "target_character_id": sample_character.id, "reactor_user_id": sample_user.id,
              "trap": {"id": "pit", "name": "Pit", "damage_type": "fall", "fall_distance_ft": 20},
              "trap_resolution": {"trap_id": "pit", "name": "Pit", "target_id": sample_character.id,
                                  "target_name": sample_character.name, "final_damage": 7, "rolled_damage": 7,
                                  "damage_type": "fall", "conditions_applied": [], "mutates_hp": False}}
    persist_pending_exploration_reaction(sample_session, prompt)
    await db_session.commit()
    url = f"/game/sessions/{sample_session.id}/exploration-reaction"
    body = {"prompt_id": prompt["id"], "character_id": sample_character.id, "reaction_type": "feather_fall"}
    responses = await asyncio.gather(*(client.post(url, headers=auth(sample_user), json=body) for _ in range(3)))
    assert all(response.status_code == 200 for response in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json() == responses[2].json()
    await db_session.refresh(sample_character)
    assert sample_character.spell_slots["1st"] == 0
    assert sample_character.hp_current == 12
    changed = await client.post(url, headers=auth(sample_user), json={**body, "reaction_type": "decline"})
    assert changed.status_code == 409
    await db_session.refresh(sample_session)
    persist_pending_exploration_reaction(sample_session, {**prompt, "id": "new-prompt"})
    await db_session.commit()
    replay = await client.post(url, headers=auth(sample_user), json=body)
    assert replay.json() == responses[0].json()
    await db_session.refresh(sample_session)
    assert sample_session.game_state["pending_exploration_reaction"]["id"] == "new-prompt"


async def test_ai_fall_prompt_targets_driver_then_takeover_resolves_it(client, db_session, room):
    from services.state_applicator import StateApplicator
    session, host, target, _, caster, *_ = room
    caster.char_class = "Bard"
    caster.known_spells = ["Feather Fall"]
    caster.equipment = {'gear': ['Small Feather']}
    caster.spell_slots = {"1st": 1}
    set_character_control(session, caster, user_id=None)
    applied = await StateApplicator(db_session).apply(session, json.dumps({
        "narrative": "A floor gives way.", "state_delta": {"trap_triggers": [{
            "target_character_id": target.id, "feather_fall_caster_id": caster.id,
            "trap": {"id": "pit", "name": "Pit", "damage_type": "fall", "damage_dice": "2d6", "fall_distance_ft": 20},
        }]},
    }), characters=[target, caster], actor_user_id=host.id)
    assert applied.exploration_reaction_prompt["reactor_user_id"] == host.id
    assert caster.spell_slots["1st"] == 1
    assert target.hp_current == 12
    await db_session.commit()
    response = await client.post(f"/game/sessions/{session.id}/ai-takeover", headers=auth(host),
                                 json={"character_id": caster.id, "request_id": "ai-react"})
    assert response.status_code == 200, response.text
    assert response.json()["type"] == "exploration_reaction"
    await db_session.refresh(caster)
    assert caster.spell_slots["1st"] == 0


async def test_legacy_pending_proposal_survives_leaving_and_claiming(client, db_session, room):
    session, host, _, guest, character, *_ = room
    session.game_state = {**session.game_state, "last_turn": {
        "last_actor_user_id": guest.id, "needs_check": {"required": True, "check_type": "运动", "dc": 17},
    }}
    await db_session.commit()
    await leave_room(db_session, guest.id, session.id)
    active = read_gameplay_state(session).adjudication
    record = active.checks[active.active_check_id]
    assert record.dc == 17 and record.actor_character_id == character.id
    assert record.actor_user_id == host.id
    response = await client.post("/game/skill-check", headers=auth(host), json={
        "session_id": session.id, "character_id": character.id, "check_id": record.id})
    assert response.status_code == 200, response.text


async def test_ai_waits_for_online_human_reaction_and_receipt_completes_after_answer(client, db_session, room, monkeypatch):
    session, host, target, guest, caster, *_ = room
    caster.char_class = "Bard"
    caster.known_spells = ["Feather Fall"]
    caster.equipment = {'gear': ['Small Feather']}
    caster.spell_slots = {"1st": 1}
    set_character_control(session, target, user_id=None)
    session.game_state = {**session.game_state, "multiplayer": {**session.game_state["multiplayer"], "current_speaker_user_id": host.id}}
    await db_session.commit()
    monkeypatch.setattr(langgraph_client, "generate_takeover_action", AsyncMock(return_value="Explore the pit"))
    dm = AsyncMock(return_value={"success": True, "result": json.dumps({
        "narrative": "The floor gives way.", "state_delta": {"trap_triggers": [{
            "target_character_id": target.id,
            "trap": {"id": "pit", "name": "Pit", "damage_type": "fall", "damage_dice": "2d6", "fall_distance_ft": 20},
        }]},
    })})
    monkeypatch.setattr(langgraph_client, "call_dm_agent", dm)
    url = f"/game/sessions/{session.id}/ai-takeover"
    body = {"character_id": target.id, "request_id": "wait-human"}
    first = await client.post(url, headers=auth(host), json=body)
    assert first.status_code == 200, first.text
    await db_session.refresh(caster)
    await db_session.refresh(session)
    pending = session.game_state["pending_exploration_reaction"]
    assert pending["reactor_user_id"] == guest.id
    assert caster.spell_slots["1st"] == 1
    repeat = await client.post(url, headers=auth(host), json=body)
    assert repeat.status_code == 200
    assert dm.await_count == 1
    answer = await client.post(f"/game/sessions/{session.id}/exploration-reaction", headers=auth(guest), json={
        "prompt_id": pending["id"], "character_id": caster.id, "reaction_type": "feather_fall"})
    assert answer.status_code == 200, answer.text
    completed = await client.post(url, headers=auth(host), json=body)
    assert completed.json()["type"] == "exploration_reaction"
    await db_session.refresh(caster)
    assert caster.spell_slots["1st"] == 0
