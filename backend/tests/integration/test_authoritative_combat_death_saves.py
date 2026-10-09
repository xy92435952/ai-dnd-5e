"""Death save lifecycle must follow actor turns for both human and AI control."""
import asyncio
import pytest
from api.auth import create_token
from models import CombatState
from services.character_control_service import set_character_control
from services.combat_death_save_service import record_turn_start

pytestmark = pytest.mark.integration

@pytest.fixture
async def dying_battle(db_session, sample_session, sample_character, sample_user, combat_server_dice):
    sample_session.combat_active = True
    sample_session.game_state = {**sample_session.game_state, "enemies": [{
        "id": "enemy", "name": "Enemy", "hp_current": 100, "derived": {"hp_max": 100, "ac": 10}}]}
    sample_character.hp_current = 0
    sample_character.conditions = ["unconscious"]
    sample_character.death_saves = {"successes": 0, "failures": 0, "stable": False}
    combat = CombatState(session_id=sample_session.id, round_number=1, current_turn_index=0,
        turn_order=[{"character_id": sample_character.id, "name": sample_character.name, "is_player": True}],
        turn_states={}, entity_positions={sample_character.id: {"x": 5, "y": 5}, "enemy": {"x": 7, "y": 5}})
    db_session.add(combat)
    await db_session.commit()
    record_turn_start(combat, sample_character)
    await db_session.commit()
    combat_server_dice(d20=[11], damage=[4])
    headers = {"Authorization": f"Bearer {create_token(sample_user.id, sample_user.username)}"}
    payload = {"character_id": sample_character.id, "combat_id": combat.id,
        "expected_turn_token": f"1:0:{sample_character.id}"}
    return sample_session, sample_character, combat, headers, payload

async def test_same_turn_retries_return_one_save_and_next_turn_can_roll(combat_turn_intent, client, db_session, dying_battle):
    session, hero, combat, headers, body = dying_battle
    url = f"/game/combat/{session.id}"
    first, retry = await asyncio.gather(*(client.post(url + "/death-save", headers=headers, json=body) for _ in range(2)))
    assert first.status_code == retry.status_code == 200, (first.text, retry.text)
    assert first.json() == retry.json()
    await db_session.refresh(hero)
    assert hero.death_saves["successes"] == 1
    advanced = await client.post(url + "/end-turn", headers=headers, json=await combat_turn_intent(session.id))
    assert advanced.status_code == 200, advanced.text
    old = await client.post(url + "/death-save", headers=headers, json=body)
    assert old.status_code == 200 and old.json() == first.json()
    new = await client.post(url + "/death-save", headers=headers,
        json={**body, "expected_turn_token": f"2:0:{hero.id}"})
    assert new.status_code == 200, new.text
    await db_session.refresh(hero)
    assert hero.death_saves["successes"] == 2

@pytest.mark.parametrize("d20,outcome,failures,hp", [(1, "failure", 2, 0), (20, "revive", 0, 1), (5, "failure", 1, 0)])
async def test_server_die_drives_death_outcome(client, db_session, dying_battle, combat_server_dice, d20, outcome, failures, hp):
    session, hero, _, headers, body = dying_battle
    combat_server_dice(d20=[d20])
    result = await client.post(f"/game/combat/{session.id}/death-save", headers=headers, json=body)
    assert result.status_code == 200, result.text
    assert result.json()["outcome"] == outcome
    await db_session.refresh(hero)
    assert hero.hp_current == hp and (hero.death_saves or {}).get("failures", 0) == failures
    replay = await client.post(f"/game/combat/{session.id}/death-save", headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == result.json()

async def test_stabilization_resets_both_counters(client, db_session, dying_battle):
    session, hero, _, headers, body = dying_battle
    hero.death_saves = {"successes": 2, "failures": 2, "stable": False}
    await db_session.commit()
    result = await client.post(f"/game/combat/{session.id}/death-save", headers=headers, json=body)
    assert result.status_code == 200 and result.json()["outcome"] == "stable", result.text
    await db_session.refresh(hero)
    assert hero.death_saves == {"successes": 0, "failures": 0, "stable": True}

async def test_cannot_roll_when_knocked_out_mid_turn(combat_turn_intent, client, db_session, dying_battle):
    session, hero, combat, headers, body = dying_battle
    combat.turn_states = {hero.id: {"turn_start_token": body["expected_turn_token"], "turn_start_hp": 12}}
    await db_session.commit()
    result = await client.post(f"/game/combat/{session.id}/death-save", headers=headers, json=body)
    assert result.status_code == 400
    advanced = await client.post(f"/game/combat/{session.id}/end-turn", headers=headers, json=await combat_turn_intent(session.id))
    assert advanced.status_code == 200, advanced.text
    result = await client.post(f"/game/combat/{session.id}/death-save", headers=headers,
        json={**body, "expected_turn_token": f"2:0:{hero.id}"})
    assert result.status_code == 200, result.text

async def test_client_dice_and_wrong_turn_are_rejected(client, db_session, dying_battle):
    session, hero, combat, headers, body = dying_battle
    url = f"/game/combat/{session.id}/death-save"
    for field in ("d20_value", "bardic_inspiration_roll"):
        rejected = await client.post(url, headers=headers, json={**body, field: 20})
        assert rejected.status_code == 422
    rejected = await client.post(url, headers=headers, json={**body, "combat_id": "previous"})
    assert rejected.status_code == 409
    combat.turn_order = [{"character_id": "enemy", "is_enemy": True}, {"character_id": hero.id, "is_player": True}]
    await db_session.commit()
    rejected = await client.post(url, headers=headers, json=body)
    assert rejected.status_code in (403, 409)

async def test_optional_bardic_die_is_spent_once(client, db_session, dying_battle, combat_server_dice):
    session, hero, _, headers, body = dying_battle
    hero.class_resources = {"bardic_inspiration": {"die": "d8", "uses_remaining": 1}}
    await db_session.commit()
    combat_server_dice(d20=[6], damage=[4])
    body = {**body, "use_bardic_inspiration": True}
    first = await client.post(f"/game/combat/{session.id}/death-save", headers=headers, json=body)
    second = await client.post(f"/game/combat/{session.id}/death-save", headers=headers, json=body)
    assert first.status_code == second.status_code == 200, (first.text, second.text)
    assert first.json() == second.json() and first.json()["total"] == 10
    await db_session.refresh(hero)
    assert hero.class_resources["bardic_inspiration"]["uses_remaining"] == 0

async def test_ai_controlled_dying_hero_uses_same_death_save_service(client, db_session, dying_battle):
    session, hero, combat, headers, body = dying_battle
    set_character_control(session, hero, user_id=None)
    await db_session.commit()
    result = await client.post(f"/game/combat/{session.id}/ai-turn", headers=headers,
        json={"expected_turn_token": body["expected_turn_token"]})
    assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.death_saves["successes"] == 1
    assert combat.round_number == 2


async def test_stable_at_turn_start_does_not_roll_after_mid_turn_damage(combat_turn_intent, client, db_session, dying_battle):
    session, hero, combat, headers, body = dying_battle
    combat.turn_states = {hero.id: {"turn_start_token": body["expected_turn_token"],
        "turn_start_hp": 0, "turn_start_life_state": "stable"}}
    await db_session.commit()
    result = await client.post(f"/game/combat/{session.id}/death-save", headers=headers, json=body)
    assert result.status_code == 400
    end = await client.post(f"/game/combat/{session.id}/end-turn", headers=headers, json=await combat_turn_intent(session.id))
    assert end.status_code == 200, end.text


async def test_invalid_bardic_choice_does_not_commit_a_death_save(client, db_session, dying_battle):
    session, hero, _, headers, body = dying_battle
    url = f"/game/combat/{session.id}/death-save"
    rejected = await client.post(url, headers=headers, json={**body, "use_bardic_inspiration": True})
    assert rejected.status_code == 400, rejected.text
    await db_session.refresh(hero)
    assert hero.death_saves["successes"] == 0
    valid = await client.post(url, headers=headers, json=body)
    assert valid.status_code == 200 and valid.json()["successes"] == 1, valid.text


async def test_ai_natural_twenty_recovers_before_deciding_its_action(client, db_session, dying_battle, combat_server_dice, monkeypatch):
    from unittest.mock import AsyncMock
    from services import ai_combat_agent
    session, hero, combat, headers, body = dying_battle
    set_character_control(session, hero, user_id=None)
    await db_session.commit()
    combat_server_dice(d20=[20], damage=[1])
    decide = AsyncMock(return_value={"action_type": "dodge", "target_id": hero.id})
    monkeypatch.setattr(ai_combat_agent, "get_ai_decision", decide)
    result = await client.post(f"/game/combat/{session.id}/ai-turn", headers=headers,
        json={"expected_turn_token": body["expected_turn_token"]})
    assert result.status_code == 200, result.text
    decide.assert_awaited_once()
    assert decide.call_args.kwargs["actor"]["hp_current"] == 1
    await db_session.refresh(hero)
    assert hero.hp_current == 1 and hero.death_saves is None
