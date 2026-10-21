"""The confirmed hit owns a single optional Smite choice, including declining it."""
import asyncio
import pytest
from api.auth import create_token
from models import CombatState
from services.combat_smite_service import build_pending_smite, smite_turn_token

pytestmark = pytest.mark.integration


@pytest.fixture
async def smite_battle(db_session, sample_session, sample_character, sample_user, combat_server_dice):
    hero, session = sample_character, sample_session
    hero.char_class = "Paladin"
    hero.level = 5
    hero.spell_slots = {"1st": 2, "5th": 1, "9th": 1}
    session.combat_active = True
    session.game_state = {**session.game_state, "enemies": [{"id": "enemy", "name": "Enemy",
        "hp_current": 100, "hp_max": 100, "derived": {"hp_max": 100, "ac": 10}}]}
    combat = CombatState(session_id=session.id, round_number=1, current_turn_index=0,
        turn_order=[{"character_id": hero.id, "name": hero.name, "is_player": True}],
        turn_states={}, entity_positions={hero.id: {"x": 5, "y": 5}, "enemy": {"x": 6, "y": 5}})
    db_session.add(combat)
    await db_session.flush()
    pending = build_pending_smite(combat, target_id="enemy", target_name="Enemy", is_crit=False, source="test")
    combat.turn_states = {hero.id: {"pending_smite": pending}}
    await db_session.commit()
    combat_server_dice(damage=[4], d20=[15])
    headers = {"Authorization": f"Bearer {create_token(sample_user.id, sample_user.username)}"}
    body = {"character_id": hero.id, "combat_id": combat.id,
        "expected_turn_token": smite_turn_token(combat), "pending_smite_id": pending["pending_smite_id"], "slot_level": 1}
    return session, hero, combat, headers, body


async def test_concurrent_retries_spend_one_slot_and_damage_once(client, db_session, smite_battle):
    session, hero, combat, headers, body = smite_battle
    url = f"/game/combat/{session.id}/smite"
    results = await asyncio.gather(*(client.post(url, headers=headers, json=body) for _ in range(2)))
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    assert results[0].json() == results[1].json()
    assert results[0].json()["damage_roll"]["rolls"] == [4, 4]
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.spell_slots["1st"] == 1
    assert session.game_state["enemies"][0]["hp_current"] == 92
    conflicting = await client.post(url, headers=headers, json={**body, "slot_level": 5})
    assert conflicting.status_code == 409
    await db_session.refresh(combat)
    assert "pending_smite" not in combat.turn_states[hero.id]


async def test_decline_is_saved_and_cannot_be_changed_to_spend(combat_turn_intent, client, db_session, smite_battle):
    session, hero, combat, headers, body = smite_battle
    body.update(decline=True, slot_level=None)
    url = f"/game/combat/{session.id}/smite"
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200 and first.json()["declined"], first.text
    retry = await client.post(url, headers=headers, json=body)
    assert retry.status_code == 200 and retry.json() == first.json()
    changed = await client.post(url, headers=headers, json={**body, "decline": False, "slot_level": 1})
    assert changed.status_code == 409
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.spell_slots["1st"] == 2 and "pending_smite" not in combat.turn_states[hero.id]
    advanced = await client.post(f"/game/combat/{session.id}/end-turn", headers=headers, json=await combat_turn_intent(session.id))
    assert advanced.status_code == 200, advanced.text


async def test_pending_choice_blocks_other_actions_until_resolved(combat_turn_intent, client, smite_battle, combat_attack_intent):
    session, hero, _, headers, _ = smite_battle
    for suffix, body in [("end-turn", await combat_turn_intent(session.id)), ("action", {"action_text": "dodge"}),
        ("attack-roll", await combat_attack_intent(session.id, {"entity_id": hero.id, "target_id": "enemy"}))]:
        result = await client.post(f"/game/combat/{session.id}/{suffix}", headers=headers, json=body)
        assert result.status_code == 409 and "神圣斩击" in result.text, result.text


async def test_forged_dice_and_stale_context_have_no_effects(client, db_session, smite_battle):
    session, hero, _, headers, body = smite_battle
    for change, status in [({"damage_values": [100]}, 422), ({"damage_values": []}, 422),
        ({"pending_smite_id": "another-hit"}, 409), ({"combat_id": "previous"}, 409),
        ({"expected_turn_token": "0:0:old"}, 409), ({"slot_level": 0}, 422), ({"slot_level": 10}, 422)]:
        result = await client.post(f"/game/combat/{session.id}/smite", headers=headers, json={**body, **change})
        assert result.status_code == status, result.text
    await db_session.refresh(hero)
    assert hero.spell_slots["1st"] == 2


@pytest.mark.parametrize("level,undead,critical,dice", [(5, False, False, 5), (9, False, True, 10), (5, True, True, 12)])
async def test_2014_cap_undead_and_critical_dice(client, db_session, smite_battle, level, undead, critical, dice):
    session, hero, combat, headers, body = smite_battle
    enemy = {**session.game_state["enemies"][0], "type": "undead" if undead else "humanoid"}
    session.game_state = {**session.game_state, "enemies": [enemy]}
    pending = {**combat.turn_states[hero.id]["pending_smite"], "is_crit": critical}
    combat.turn_states = {hero.id: {"pending_smite": pending}}
    await db_session.commit()
    result = await client.post(f"/game/combat/{session.id}/smite", headers=headers, json={**body, "slot_level": level})
    assert result.status_code == 200, result.text
    assert result.json()["smite_dice"] == f"{dice}d8" and result.json()["damage"] == dice * 4


@pytest.mark.parametrize("trait,expected", [("resistances", 4), ("immunities", 0), ("vulnerabilities", 16)])
async def test_radiant_defense_applies_to_server_damage(client, db_session, smite_battle, trait, expected):
    session, _, _, headers, body = smite_battle
    enemy = {**session.game_state["enemies"][0], trait: ["radiant"]}
    session.game_state = {**session.game_state, "enemies": [enemy]}
    await db_session.commit()
    result = await client.post(f"/game/combat/{session.id}/smite", headers=headers, json=body)
    assert result.status_code == 200, result.text
    assert result.json()["damage"] == expected
    assert result.json()["damage_roll"]["total"] == 8
    assert result.json()["target_new_hp"] == 100 - expected


async def test_winning_smite_receipt_survives_combat_cleanup(client, db_session, smite_battle):
    session, hero, _, headers, body = smite_battle
    session.game_state = {**session.game_state, "enemies": [{**session.game_state["enemies"][0], "hp_current": 1}]}
    await db_session.commit()
    url = f"/game/combat/{session.id}/smite"
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200 and first.json()["combat_over"], first.text
    retry = await client.post(url, headers=headers, json=body)
    assert retry.status_code == 200 and retry.json() == first.json()
    await db_session.refresh(hero)
    assert hero.spell_slots["1st"] == 1


@pytest.mark.parametrize("ranged,hp,slots", [(True, 100, 1), (False, 1, 1), (False, 100, 0)])
async def test_invalid_hits_do_not_offer_smite(client, db_session, smite_battle, combat_attack_intent, ranged, hp, slots):
    session, hero, combat, headers, _ = smite_battle
    combat.turn_states = {}
    hero.spell_slots = {"1st": slots}
    if ranged:
        hero.equipment = {"weapons": [{"name": "Javelin", "equipped": True, "damage": "1d6", "type": "simple_melee", "properties": ["thrown"], "quantity": 2}]}
    session.game_state = {**session.game_state, "enemies": [
        {**session.game_state["enemies"][0], "hp_current": hp},
        {"id": "other", "name": "Other", "hp_current": 100, "derived": {"hp_max": 100}}]}
    await db_session.commit()
    attack = await client.post(f"/game/combat/{session.id}/attack-roll", headers=headers,
        json=await combat_attack_intent(session.id, {"entity_id": hero.id, "target_id": "enemy", "action_type": "ranged" if ranged else "melee"}))
    assert attack.status_code == 200 and attack.json()["hit"], attack.text
    damage = await client.post(f"/game/combat/{session.id}/damage-roll", headers=headers,
        json={"pending_attack_id": attack.json()["pending_attack_id"]})
    assert damage.status_code == 200, damage.text
    assert not damage.json()["can_smite"] and "pending_smite" not in damage.json()["turn_state"]
