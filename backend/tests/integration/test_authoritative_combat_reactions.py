import asyncio
import pytest
from api.auth import create_token
from models import CombatState
from services.combat_reaction_service import build_pending_attack_reaction

pytestmark = pytest.mark.integration


@pytest.fixture
async def reaction_battle(db_session, sample_session, sample_character, sample_user, combat_server_dice):
    hero, session = sample_character, sample_session
    hero.char_class = "Wizard"
    hero.level = 5
    hero.hp_current = 7
    hero.derived = {**hero.derived, "hp_max": 20}
    hero.known_spells = ["Shield", "Hellish Rebuke"]
    hero.spell_slots = {"1st": 2}
    session.combat_active = True
    session.game_state = {**session.game_state, "enemies": [{"id": "enemy", "name": "Enemy",
        "hp_current": 100, "hp_max": 100, "derived": {"hp_max": 100, "ac": 10, "ability_modifiers": {"dex": 0}}}]}
    pending = build_pending_attack_reaction(attacker_id="enemy", attacker_name="Enemy", target_id=hero.id,
        attack_events=[{"attack_total": 18, "target_ac": 16, "damage": 8, "damage_type": "slashing",
            "hp_before": 15, "hp_after": 7, "conditions_before": [], "hit": True}])
    combat = CombatState(session_id=session.id, round_number=1, current_turn_index=0,
        turn_order=[{"character_id": hero.id, "name": hero.name, "is_player": True}],
        turn_states={hero.id: {"pending_attack_reaction": pending}},
        entity_positions={hero.id: {"x": 5, "y": 5}, "enemy": {"x": 6, "y": 5}})
    db_session.add(combat)
    await db_session.commit()
    combat_server_dice(damage=[4], d20=[1])
    headers = {"Authorization": f"Bearer {create_token(sample_user.id, sample_user.username)}"}
    body = {"character_id": hero.id, "combat_id": combat.id,
        "pending_reaction_id": pending["pending_reaction_id"], "reaction_type": "shield", "target_id": "enemy"}
    return session, hero, combat, headers, body


async def test_concurrent_reaction_replays_one_result(client, db_session, reaction_battle):
    session, hero, _, headers, body = reaction_battle
    url = f"/game/combat/{session.id}/reaction"
    first, retry = await asyncio.gather(*(client.post(url, headers=headers, json=body) for _ in range(2)))
    assert first.status_code == retry.status_code == 200, (first.text, retry.text)
    assert first.json() == retry.json()
    await db_session.refresh(hero)
    assert hero.spell_slots["1st"] == 1 and hero.hp_current == 15
    changed = await client.post(url, headers=headers, json={**body, "reaction_type": "decline"})
    assert changed.status_code == 409


async def test_decline_unlocks_turn_and_cannot_be_changed(combat_turn_intent, client, db_session, reaction_battle):
    session, hero, _, headers, body = reaction_battle
    blocked = await client.post(f"/game/combat/{session.id}/end-turn", headers=headers, json=await combat_turn_intent(session.id))
    assert blocked.status_code == 409
    body["reaction_type"] = "decline"
    first = await client.post(f"/game/combat/{session.id}/reaction", headers=headers, json=body)
    retry = await client.post(f"/game/combat/{session.id}/reaction", headers=headers, json=body)
    assert first.status_code == retry.status_code == 200, first.text
    assert first.json() == retry.json()
    await db_session.refresh(hero)
    assert hero.spell_slots["1st"] == 2 and hero.hp_current == 7
    advanced = await client.post(f"/game/combat/{session.id}/end-turn", headers=headers, json=await combat_turn_intent(session.id))
    assert advanced.status_code == 200, advanced.text


async def test_old_receipt_does_not_consume_a_new_trigger(client, db_session, reaction_battle):
    session, hero, combat, headers, body = reaction_battle
    body["reaction_type"] = "decline"
    url = f"/game/combat/{session.id}/reaction"
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200, first.text
    await db_session.refresh(combat)
    new = build_pending_attack_reaction(attacker_id="enemy", attacker_name="Enemy", target_id=hero.id,
        attack_events=[{"attack_total": 18, "target_ac": 16, "damage": 8, "hp_before": 15, "hp_after": 7}])
    combat.turn_states = {hero.id: {"pending_attack_reaction": new}}
    await db_session.commit()
    replay = await client.post(url, headers=headers, json=body)
    assert replay.json() == first.json()
    await db_session.refresh(combat)
    assert combat.turn_states[hero.id]["pending_attack_reaction"]["pending_reaction_id"] == new["pending_reaction_id"]


async def test_forged_target_trigger_and_client_dice_are_rejected(client, db_session, reaction_battle):
    session, hero, _, headers, body = reaction_battle
    for change, status in [({"target_id": "another-enemy"}, 409), ({"pending_reaction_id": "old"}, 409),
        ({"combat_id": "old"}, 409), ({"cutting_words_roll": 6}, 422), ({"bardic_inspiration_roll": 6}, 422)]:
        result = await client.post(f"/game/combat/{session.id}/reaction", headers=headers, json={**body, **change})
        assert result.status_code == status, result.text
    await db_session.refresh(hero)
    assert hero.spell_slots["1st"] == 2


async def test_cutting_words_roll_is_generated_and_spent_once(client, db_session, reaction_battle):
    session, hero, _, headers, body = reaction_battle
    hero.char_class = "Bard"
    hero.subclass = "College of Lore"
    hero.derived = {**hero.derived, "subclass_effects": {"cutting_words": True, "inspiration_die": "d8"}}
    hero.class_resources = {"bardic_inspiration_remaining": 2}
    await db_session.commit()
    body["reaction_type"] = "cutting_words"
    url = f"/game/combat/{session.id}/reaction"
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert first.json()["dice_roll"]["rolls"] == [4]
    retry = await client.post(url, headers=headers, json=body)
    assert retry.json() == first.json()
    await db_session.refresh(hero)
    assert hero.class_resources["bardic_inspiration_remaining"] == 1 and hero.hp_current == 15


async def test_rebuke_displays_raw_dice_and_applies_fire_defense(client, db_session, reaction_battle):
    session, _, _, headers, body = reaction_battle
    session.game_state = {**session.game_state, "enemies": [{**session.game_state["enemies"][0], "resistances": ["fire"]}]}
    await db_session.commit()
    result = await client.post(f"/game/combat/{session.id}/reaction", headers=headers, json={**body, "reaction_type": "hellish_rebuke"})
    assert result.status_code == 200, result.text
    data = result.json()
    assert data["dice_roll"]["rolls"] == [4, 4] and data["dice_roll"]["result"] == 8
    assert data["reaction_effect"]["damage_dealt"] == 4
    assert data["target_state"]["hp_current"] == 96
    assert data["actor_state"]["hp_current"] == 7


async def test_winning_rebuke_replays_after_cleanup(client, db_session, reaction_battle):
    session, hero, _, headers, body = reaction_battle
    session.game_state = {**session.game_state, "enemies": [{**session.game_state["enemies"][0], "hp_current": 1}]}
    await db_session.commit()
    body["reaction_type"] = "hellish_rebuke"
    url = f"/game/combat/{session.id}/reaction"
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200 and first.json()["combat_over"], first.text
    retry = await client.post(url, headers=headers, json=body)
    assert retry.status_code == 200 and retry.json() == first.json()
    await db_session.refresh(hero)
    assert hero.spell_slots["1st"] == 1


@pytest.mark.parametrize("condition", ["unconscious", "blinded", "out-of-range"])
async def test_rebuke_requires_consciousness_and_visible_attacker_in_range(client, db_session, reaction_battle, condition):
    session, hero, combat, headers, body = reaction_battle
    if condition == "out-of-range":
        combat.entity_positions = {**combat.entity_positions, "enemy": {"x": 30, "y": 5}}
    else:
        hero.conditions = [condition]
        if condition == "unconscious":
            hero.hp_current = 0
    await db_session.commit()
    result = await client.post(f"/game/combat/{session.id}/reaction", headers=headers, json={**body, "reaction_type": "hellish_rebuke"})
    assert result.status_code == 400, result.text
    await db_session.refresh(hero)
    assert hero.spell_slots["1st"] == 2


async def test_legacy_snapshot_recovers_identity_options_and_attacker_target(client, db_session, reaction_battle):
    session, hero, combat, headers, _ = reaction_battle
    pending = dict(combat.turn_states[hero.id]["pending_attack_reaction"])
    pending.pop("pending_reaction_id")
    combat.turn_states = {hero.id: {"pending_attack_reaction": pending}}
    await db_session.commit()
    snapshot = await client.get(f"/game/combat/{session.id}", headers=headers)
    prompt = snapshot.json()["turn_states"][hero.id]["pending_attack_reaction"]
    assert prompt["target_id"] == "enemy" and prompt["pending_reaction_id"].startswith("legacy-")
    assert "shield" in [option["type"] for option in prompt["options"]]
    await db_session.refresh(combat)
    assert "pending_reaction_id" not in combat.turn_states[hero.id]["pending_attack_reaction"]
    result = await client.post(f"/game/combat/{session.id}/reaction", headers=headers, json={
        "reaction_type": "shield", "character_id": hero.id, "combat_id": combat.id,
        "pending_reaction_id": prompt["pending_reaction_id"], "target_id": prompt["target_id"]})
    assert result.status_code == 200, result.text
