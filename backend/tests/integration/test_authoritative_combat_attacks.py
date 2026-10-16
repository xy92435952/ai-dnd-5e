"""Real HTTP boundaries with deterministic server RNG, including retry/restore."""
import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select, func

from api.auth import create_token
from models import CombatState, GameLog
from services.gameplay_domain import read_gameplay_state

pytestmark = pytest.mark.integration


@pytest.fixture
async def battle(db_session, sample_session, sample_character, sample_user, monkeypatch):
    from services import dnd_dice
    from api.combat import attack_rolls
    sample_session.combat_active = True
    sample_session.game_state = {**sample_session.game_state, "enemies": [{
        "id": "target", "name": "Target", "hp_current": 100, "derived": {"hp_max": 100, "ac": 10}}]}
    sample_character.equipment = {"weapons": [{"name": "Greatsword", "damage": "2d6", "equipped": True, "type": "martial_melee"}]}
    combat = CombatState(session_id=sample_session.id, round_number=1, current_turn_index=0,
                         turn_order=[{"character_id": sample_character.id, "is_player": True}, {"character_id": "target", "is_enemy": True}],
                         entity_positions={sample_character.id: {"x": 5, "y": 5}, "target": {"x": 6, "y": 5}}, turn_states={})
    db_session.add(combat)
    await db_session.commit()
    calls = []
    def rng(low, high):
        calls.append(high)
        return 15 if high == 20 else 3
    monkeypatch.setattr(dnd_dice.random, "randint", rng)
    monkeypatch.setattr(attack_rolls, "narrate_action", AsyncMock(return_value="mechanical test"))
    headers = {"Authorization": f"Bearer {create_token(sample_user.id, sample_user.username)}"}
    body = {"entity_id": sample_character.id, "target_id": "target", "combat_id": combat.id,
            "expected_turn_token": f"1:0:{sample_character.id}", "request_id": str(uuid4())}
    return sample_session, combat, headers, body, calls


async def test_attack_and_damage_retry_once_and_hide_receipts(client, db_session, battle):
    session, combat, headers, body, calls = battle
    url = f"/game/combat/{session.id}"
    a, b = await asyncio.gather(*(client.post(url + "/attack-roll", headers=headers, json=body) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json() and a.json()["d20"] == 15
    assert calls.count(20) == 1
    pending_id = a.json()["pending_attack_id"]
    snapshot = await client.get(url, headers=headers)
    assert snapshot.json()["combat_id"] == combat.id
    assert snapshot.json()["turn_states"][body["entity_id"]]["pending_attack"]["pending_attack_id"] == pending_id
    c, d = await asyncio.gather(*(client.post(url + "/damage-roll", headers=headers,
                                             json={"pending_attack_id": pending_id}) for _ in range(2)))
    assert c.status_code == d.status_code == 200, (c.text, d.text)
    assert c.json() == d.json()
    assert c.json()["damage_rolls"] == [3, 3]
    await db_session.refresh(session)
    assert session.game_state["enemies"][0]["hp_current"] == 100 - c.json()["total_damage"]
    assert session.combat_revision == 2
    assert len(read_gameplay_state(session).adjudication.combat_commands) == 2
    public = await client.get(f"/game/sessions/{session.id}", headers=headers)
    assert "combat_commands" not in str(public.json()["game_state"])
    assert await db_session.scalar(select(func.count()).select_from(GameLog).where(GameLog.session_id == session.id, GameLog.log_type == "combat")) == 2


@pytest.mark.parametrize("field,value", [("d20_value", 20), ("second_d20_value", 20), ("lucky_d20_value", 20), ("bardic_inspiration_roll", 99)])
async def test_client_dice_rejected_before_spending(client, db_session, battle, field, value):
    session, combat, headers, body, calls = battle
    result = await client.post(f"/game/combat/{session.id}/attack-roll", headers=headers, json={**body, field: value})
    assert result.status_code == 422
    assert calls == []
    await db_session.refresh(combat)
    assert combat.turn_states == {}


async def test_pending_hit_blocks_overwrite_other_actions_and_changed_retry(combat_turn_intent, client, battle):
    session, _, headers, body, _ = battle
    url = f"/game/combat/{session.id}"
    first = await client.post(url + "/attack-roll", headers=headers, json=body)
    assert first.status_code == 200, first.text
    for route, payload in [("attack-roll", {**body, "request_id": str(uuid4())}),
                           ("attack-roll", {**body, "target_id": "other"}),
                           ("end-turn", await combat_turn_intent(session.id)), ("ai-turn", {}), ("action", {"action_text": "dodge"}),
                           ("move", {"entity_id": body["entity_id"], "to_x": 4, "to_y": 5})]:
        response = await client.post(url + "/" + route, headers=headers, json=payload)
        assert response.status_code == 409, (route, response.text)
    forged = await client.post(url + "/damage-roll", headers=headers,
                               json={"pending_attack_id": first.json()["pending_attack_id"], "damage_values": [999]})
    assert forged.status_code == 422
    narrative = await client.post("/game/action", headers=headers, json={"session_id": session.id, "action_text": "attack"})
    assert narrative.status_code == 409


async def test_attack_cannot_enter_another_battle_with_recycled_turn_number(client, battle):
    session, _, headers, body, calls = battle
    response = await client.post(f"/game/combat/{session.id}/attack-roll", headers=headers, json={**body, "combat_id": "previous-battle"})
    assert response.status_code == 409 and calls == []


async def test_killing_damage_receipt_survives_combat_cleanup(client, db_session, battle):
    from schemas.gameplay import WorldEntity
    from services.gameplay_domain import write_gameplay_state
    session, _, headers, body, _ = battle
    session.game_state = {**session.game_state, "enemies": [{"id": "target", "name": "Target", "hp_current": 1, "derived": {"hp_max": 1, "ac": 10}}]}
    core = read_gameplay_state(session)
    core.world.entities["named-npc"] = WorldEntity(id="named-npc", kind="npc", name="Target", state={"hp": 1})
    write_gameplay_state(session, core)
    await db_session.commit()
    url = f"/game/combat/{session.id}"
    attack = await client.post(url + "/attack-roll", headers=headers, json=body)
    damage_body = {"pending_attack_id": attack.json()["pending_attack_id"]}
    result = await client.post(url + "/damage-roll", headers=headers, json=damage_body)
    assert result.status_code == 200 and result.json()["combat_over"], result.text
    retry = await client.post(url + "/damage-roll", headers=headers, json=damage_body)
    assert retry.status_code == 200 and retry.json() == result.json()
    await db_session.refresh(session)
    assert not session.combat_active and session.combat_revision == 2
    npc = read_gameplay_state(session).world.entities["named-npc"]
    assert npc.state == {"hp": 0, "hp_current": 0, "dead": True, "life_state": "dead"}


async def test_server_critical_rolls_all_weapon_dice(client, battle, monkeypatch):
    from services import dnd_dice
    session, _, headers, body, _ = battle
    monkeypatch.setattr(dnd_dice.random, "randint", lambda low, high: 20 if high == 20 else 3)
    url = f"/game/combat/{session.id}"
    attack = await client.post(url + "/attack-roll", headers=headers, json=body)
    assert attack.status_code == 200 and attack.json()["is_crit"], attack.text
    damage = await client.post(url + "/damage-roll", headers=headers, json={"pending_attack_id": attack.json()["pending_attack_id"]})
    assert damage.status_code == 200, damage.text
    assert damage.json()["damage_rolls"] == [3, 3]
    assert damage.json()["critical_damage_rolls"] == [3, 3]
    assert damage.json()["crit_extra"] == 6


async def test_optional_resource_dice_are_server_generated_and_spent_once(client, db_session, battle, sample_character):
    session, _, headers, body, calls = battle
    sample_character.class_resources = {"lucky_points_remaining": 2, "bardic_inspiration": {"die": "d6", "uses_remaining": 1}}
    await db_session.commit()
    payload = {**body, "use_lucky": True, "use_bardic_inspiration": True}
    url = f"/game/combat/{session.id}/attack-roll"
    first = await client.post(url, headers=headers, json=payload)
    assert first.status_code == 200, first.text
    second = await client.post(url, headers=headers, json=payload)
    assert second.json() == first.json()
    assert first.json()["lucky"]["rolled_d20"] == 15
    assert first.json()["bardic_inspiration"]["roll"] == 3
    assert calls == [20, 20, 6]
    await db_session.refresh(sample_character)
    assert sample_character.class_resources["lucky_points_remaining"] == 1
    assert sample_character.class_resources["bardic_inspiration"]["uses_remaining"] == 0


async def test_invalid_optional_resource_rolls_back_other_costs_and_receipt(client, db_session, battle, sample_character):
    session, combat, headers, body, _ = battle
    sample_character.class_resources = {"lucky_points_remaining": 2}
    await db_session.commit()
    response = await client.post(f"/game/combat/{session.id}/attack-roll", headers=headers,
                                 json={**body, "use_lucky": True, "use_bardic_inspiration": True})
    assert response.status_code == 400, response.text
    await db_session.refresh(sample_character)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert sample_character.class_resources["lucky_points_remaining"] == 2
    assert not combat.turn_states
    assert not read_gameplay_state(session).adjudication.combat_commands
    assert session.combat_revision == 0


async def test_evicted_receipt_remains_spent_and_does_not_repeat(client, db_session, battle):
    from services.combat_command_service import remember_combat_response
    session, combat, headers, body, calls = battle
    url = f"/game/combat/{session.id}/attack-roll"
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200, first.text
    await db_session.refresh(session)
    for index in range(65):
        remember_combat_response(session, key=f"test:{index}", combat_id=combat.id,
                                 actor_id=body["entity_id"], payload={"test": index}, response={"result": index})
    await db_session.commit()
    response = await client.post(url, headers=headers, json=body)
    assert response.status_code == 409 and "已结算" in response.text
    assert calls == [20]
    assert session.combat_revision == 1


async def test_pending_hit_survives_ai_handoff_and_damage_receipt_checks_current_operator(client, db_session, battle, sample_character, sample_user):
    from services.character_control_service import set_character_control
    session, _, headers, body, _ = battle
    url = f"/game/combat/{session.id}"
    attack = await client.post(url + "/attack-roll", headers=headers, json=body)
    assert attack.status_code == 200, attack.text
    change = await client.post(f"/game/sessions/{session.id}/characters/{sample_character.id}/controller", headers=headers, json={"kind": "ai"})
    assert change.status_code == 200, change.text
    snapshot = await client.get(url, headers=headers)
    assert snapshot.json()["turn_states"][sample_character.id]["pending_attack"]["pending_attack_id"] == attack.json()["pending_attack_id"]
    payload = {"pending_attack_id": attack.json()["pending_attack_id"]}
    damage = await client.post(url + "/damage-roll", headers=headers, json=payload)
    assert damage.status_code == 200, damage.text
    await db_session.refresh(session)
    # A former operator cannot retrieve a private receipt after losing control.
    set_character_control(session, sample_character, user_id="different-controller")
    await db_session.commit()
    denied = await client.post(url + "/damage-roll", headers=headers, json=payload)
    assert denied.status_code == 403


async def test_legacy_attack_receipt_replays_after_combat_cleanup_without_target(client, db_session, battle):
    session, combat, headers, body, calls = battle
    session.game_state = {**session.game_state, "enemies": [{"id": "target", "name": "Target", "hp_current": 1, "derived": {"hp_max": 1, "ac": 10}}]}
    await db_session.commit()
    request = {k: v for k, v in body.items() if k != 'target_id'}
    request['action_text'] = 'attack'
    url = f'/game/combat/{session.id}/action'
    first = await client.post(url, headers=headers, json=request)
    assert first.status_code == 200 and first.json()['combat_over'], first.text
    replay = await client.post(url, headers=headers, json=request)
    assert replay.status_code == 200 and replay.json() == first.json(), replay.text
    assert calls == [20, 6, 6]


async def test_offhand_uses_other_weapon_and_keeps_negative_modifier(client, db_session, battle, sample_character):
    session, combat, headers, body, calls = battle
    sample_character.equipment = {'weapons': [
        {'name': 'Handaxe', 'damage': '1d6', 'damage_type': 'slashing', 'equipped': True, 'type': 'simple_melee', 'properties': ['light']},
        {'name': 'Club', 'damage': '1d4', 'damage_type': 'bludgeoning', 'equipped': True, 'type': 'simple_melee', 'properties': ['light']},
    ]}
    sample_character.derived = {**sample_character.derived, 'ability_modifiers': {'str': -1, 'dex': -2}, 'attack_bonus': 5}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    main = await client.post(url+'/action', headers=headers, json={**body, 'action_text': 'attack', 'weapon_name': 'Handaxe'})
    assert main.status_code == 200, main.text
    request = {**body, 'request_id': str(uuid4()), 'is_offhand': True}
    hit = await client.post(url+'/attack-roll', headers=headers, json=request)
    assert hit.status_code == 200, hit.text
    assert hit.json()['damage_dice'] == '1d4-1'
    damage = await client.post(url+'/damage-roll', headers=headers, json={'pending_attack_id': hit.json()['pending_attack_id']})
    assert damage.status_code == 200 and damage.json()['total_damage'] == 2, damage.text
    assert damage.json()['damage_type'] == 'bludgeoning'
    assert calls == [20, 6, 20, 4]
    await db_session.refresh(combat)
    assert combat.turn_states[body['entity_id']]['attacks_made'] == 1
    assert combat.turn_states[body['entity_id']]['bonus_action_used'] is True
