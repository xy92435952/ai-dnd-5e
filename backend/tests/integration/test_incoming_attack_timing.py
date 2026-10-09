"""Actual AI-turn -> saved hit -> reaction -> remaining attacks, through HTTP."""
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import CombatState, GameLog

pytestmark = pytest.mark.integration


@pytest.fixture
async def incoming_battle(db_session, sample_session, sample_character, sample_user, monkeypatch, combat_server_dice):
    import services.ai_combat_agent as ai_agent
    hero, session = sample_character, sample_session
    hero.char_class = "Wizard"
    hero.level = 5
    hero.hp_current = 30
    hero.derived = {**hero.derived, "hp_max": 30, "ac": 14, "spell_save_dc": 16}
    hero.known_spells = ["Shield"]
    hero.prepared_spells = []
    hero.spell_slots = {"1st": 3}
    hero.concentration = "Bless"
    hero.conditions = []
    hero.condition_durations = {}
    hero.class_resources = {}
    session.combat_active = True
    session.game_state = {**session.game_state, "enemies": [{
        "id": "enemy", "name": "Two attacks", "hp_current": 100,
        "derived": {"hp_max": 100, "ac": 10, "attack_bonus": 5, "damage_dice": "1d6", "damage_type": "slashing"},
        "multiattack": 2, "conditions": [],
    }]}
    combat = CombatState(session_id=session.id, round_number=1, current_turn_index=0,
        turn_order=[{"character_id": "enemy", "name": "Two attacks", "is_enemy": True},
                    {"character_id": hero.id, "name": hero.name, "is_player": True}],
        turn_states={}, entity_positions={"enemy": {"x": 5, "y": 5}, hero.id: {"x": 6, "y": 5}})
    db_session.add(combat)
    await db_session.commit()
    decision = AsyncMock(return_value={"action_type": "attack", "target_id": hero.id})
    monkeypatch.setattr(ai_agent, "get_ai_decision", decision)
    combat_server_dice(d20=[12], damage=[4])
    headers = {"Authorization": f"Bearer {create_token(sample_user.id, sample_user.username)}"}
    return session, hero, combat, headers, decision


async def ai_turn(client, battle):
    session, _, _, headers, _ = battle
    response = await client.post(f"/game/combat/{session.id}/ai-turn", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def react(client, battle, prompt, kind):
    session, hero, combat, headers, _ = battle
    return await client.post(f"/game/combat/{session.id}/reaction", headers=headers, json={
        "character_id": hero.id, "combat_id": combat.id,
        "pending_reaction_id": prompt["pending_reaction_id"], "reaction_type": kind, "target_id": "enemy"})


@pytest.mark.parametrize("kind", ["cutting_words_damage", "uncanny_dodge", "decline"])
async def test_raw_hit_reaction_before_resistance_and_retry(
    client, db_session, incoming_battle, combat_server_dice, kind,
):
    session, hero, combat, _, _ = incoming_battle
    hero.char_class, hero.subclass, hero.level = ("Rogue", None, 5) if kind == "uncanny_dodge" else ("Bard", "Lore", 5)
    hero.derived = {**hero.derived, "resistances": ["slashing"],
        "subclass_effects": {"cutting_words": True, "inspiration_die": "d8"}}
    hero.class_resources = {"bardic_inspiration_remaining": 2, "temporary_hp": 2}
    session.game_state = {**session.game_state, "enemies": [{**session.game_state["enemies"][0],
        "derived": {**session.game_state["enemies"][0]["derived"], "damage_dice": "1d12", "damage_bonus": 0}}]}
    await db_session.commit()
    combat_server_dice(d20=[12], damage=[8])
    first = await ai_turn(client, incoming_battle)
    await db_session.refresh(combat)
    pending = combat.turn_states[hero.id]["pending_attack_reaction"]
    raw = pending["events"][0]["damage"]
    assert pending["damage_basis"] == "raw_v1"
    # Use the actual raw roll, preserving any existing stat-block modifier.
    combat_server_dice(d20=[20], damage=[4])
    expected = ((raw - 4) // 2 if kind == "cutting_words_damage" else
                (raw // 2) // 2 if kind == "uncanny_dodge" else raw // 2)
    result = await react(client, incoming_battle, first["reaction_prompt"], kind)
    assert result.status_code == 200, result.text
    settled = result.json()["reaction_effect"]["incoming_attack"]
    assert settled["damage"] == expected
    await db_session.refresh(hero)
    assert hero.hp_current == 30 - max(0, expected - 2)
    assert (await react(client, incoming_battle, first["reaction_prompt"], kind)).json() == result.json()


async def test_absorb_elements_does_not_stack_existing_resistance(client, db_session, incoming_battle):
    session, hero, combat, _, _ = incoming_battle
    hero.known_spells = ["Absorb Elements"]
    hero.derived = {**hero.derived, "resistances": ["fire"]}
    session.game_state = {**session.game_state, "enemies": [{**session.game_state["enemies"][0],
        "derived": {**session.game_state["enemies"][0]["derived"], "damage_type": "fire"}}]}
    await db_session.commit()
    first = await ai_turn(client, incoming_battle)
    await db_session.refresh(combat)
    raw = combat.turn_states[hero.id]["pending_attack_reaction"]["events"][0]["damage"]
    result = await react(client, incoming_battle, first["reaction_prompt"], "absorb_elements")
    assert result.status_code == 200, result.text
    assert result.json()["reaction_effect"]["incoming_attack"]["damage"] == raw // 2
    await db_session.refresh(hero)
    assert hero.spell_slots["1st"] == 2


async def test_legacy_saved_pending_hit_is_not_resisted_twice(client, db_session, incoming_battle):
    _, hero, combat, _, _ = incoming_battle
    hero.derived = {**hero.derived, "resistances": ["slashing"]}
    await db_session.commit()
    first = await ai_turn(client, incoming_battle)
    await db_session.refresh(combat)
    states = dict(combat.turn_states)
    pending = dict(states[hero.id]["pending_attack_reaction"])
    pending.pop("damage_basis")
    event = {**pending["events"][0], "damage": 4}
    event.pop("damage_components")
    pending.update(events=[event], incoming_damage=4)
    states[hero.id] = {**states[hero.id], "pending_attack_reaction": pending}
    combat.turn_states = states
    await db_session.commit()
    response = await react(client, incoming_battle, first["reaction_prompt"], "decline")
    assert response.status_code == 200, response.text
    assert response.json()["reaction_effect"]["incoming_attack"]["damage"] == 4
    await db_session.refresh(hero)
    assert hero.hp_current == 26


async def test_shield_precedes_lethal_damage_concentration_and_retaliation(client, db_session, incoming_battle):
    session, hero, combat, headers, decision = incoming_battle
    hero.hp_current = 2
    hero.class_resources = {"temporary_hp": 1, "temporary_hp_source": "armor_of_agathys",
        "armor_of_agathys_active": True, "armor_of_agathys_damage": 5}
    await db_session.commit()
    attack = await ai_turn(client, incoming_battle)
    assert attack["reaction_prompt"]["resolution_stage"] == "before_damage"
    assert attack["damage"] == 0 and attack["target_new_hp"] == 2
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == 2 and hero.concentration == "Bless" and not hero.death_saves
    assert hero.class_resources["temporary_hp"] == 1
    assert combat.current_turn_index == 0
    assert combat.turn_states["enemy"]["attacks_made"] == 1
    snapshot = (await client.get(f"/game/combat/{session.id}", headers=headers)).json()
    assert "ai_attack_continuation" not in snapshot["turn_states"]["enemy"]
    assert snapshot["turn_states"][hero.id]["pending_attack_reaction"]["pending_reaction_id"] == attack["reaction_prompt"]["pending_reaction_id"]
    premature = await react(client, incoming_battle, attack["reaction_prompt"], "hellish_rebuke")
    assert premature.status_code == 409
    blocked = await client.post(f"/game/combat/{session.id}/ai-turn", headers=headers)
    assert blocked.status_code == 409
    result = await react(client, incoming_battle, attack["reaction_prompt"], "shield")
    assert result.status_code == 200, result.text
    assert result.json()["reaction_effect"]["incoming_attack"]["damage"] == 0
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.hp_current == 2 and hero.concentration == "Bless"
    assert session.game_state["enemies"][0]["hp_current"] == 100
    continuation = await ai_turn(client, incoming_battle)
    assert continuation["damage"] == 0 and continuation["next_turn_index"] == 1
    assert decision.await_count == 1
    await db_session.refresh(hero)
    assert "shield_spell" not in hero.conditions  # Gone at the start of this turn.


async def test_decline_applies_one_hit_then_knockout_and_concentration_loss(client, db_session, incoming_battle):
    session, hero, combat, _, _ = incoming_battle
    hero.hp_current = 2
    hero.known_spells = ["Shield", "Hellish Rebuke"]
    await db_session.commit()
    attack = await ai_turn(client, incoming_battle)
    prompt = attack["reaction_prompt"]
    first = await react(client, incoming_battle, prompt, "decline")
    assert first.status_code == 200, first.text
    assert first.json()["target_state"]["hp_current"] == 0
    assert first.json()["target_state"]["concentration"] is None
    assert "pending_attack_reaction" not in first.json()["turn_state"]
    retry = await react(client, incoming_battle, prompt, "decline")
    assert retry.json() == first.json()
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.death_saves["failures"] == 0 and combat.current_turn_index == 0
    assert hero.spell_slots["1st"] == 3


async def test_declining_first_hit_does_not_waive_second_hit(client, db_session, incoming_battle):
    _, hero, combat, _, decision = incoming_battle
    first = await ai_turn(client, incoming_battle)
    resolved = await react(client, incoming_battle, first["reaction_prompt"], "decline")
    assert resolved.status_code == 200, resolved.text
    first_damage = resolved.json()["reaction_effect"]["incoming_attack"]["damage"]
    second = await ai_turn(client, incoming_battle)
    assert second["reaction_prompt"]["pending_reaction_id"] != first["reaction_prompt"]["pending_reaction_id"]
    await db_session.refresh(hero)
    assert hero.hp_current == 30 - first_damage
    replay = await react(client, incoming_battle, first["reaction_prompt"], "decline")
    assert replay.json() == resolved.json()
    shield = await react(client, incoming_battle, second["reaction_prompt"], "shield")
    assert shield.status_code == 200, shield.text
    await db_session.refresh(hero)
    assert hero.hp_current == 30 - first_damage
    finished = await ai_turn(client, incoming_battle)
    await db_session.refresh(combat)
    assert finished["next_turn_index"] == 1
    assert combat.turn_states["enemy"]["attacks_made"] == 2
    assert decision.await_count == 1


async def test_each_hit_checks_concentration_and_reaction_is_not_reset_early(client, db_session, incoming_battle):
    session, hero, combat, _, _ = incoming_battle
    combat.turn_states = {hero.id: {"reaction_used": True}}
    await db_session.commit()
    result = await ai_turn(client, incoming_battle)
    assert not result["reaction_prompt"]
    assert len(result["concentration_checks"]) == 2
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    concentration = [log for log in logs if (log.dice_result or {}).get("type") == "concentration"]
    assert len(concentration) == 2
    await db_session.refresh(hero)
    assert hero.hp_current < 30


async def test_rebuke_gets_its_own_post_damage_window_and_can_stop_remaining_attacks(client, db_session, incoming_battle):
    session, hero, _, headers, _ = incoming_battle
    hero.known_spells = ["Shield", "Hellish Rebuke"]
    session.game_state = {**session.game_state, "enemies": [{**session.game_state["enemies"][0], "hp_current": 1}]}
    await db_session.commit()
    first = await ai_turn(client, incoming_battle)
    assert "hellish_rebuke" not in [item["type"] for item in first["reaction_prompt"]["options"]]
    decline = await react(client, incoming_battle, first["reaction_prompt"], "decline")
    assert decline.status_code == 200, decline.text
    after = decline.json()["turn_state"]["pending_attack_reaction"]
    assert after["resolution_stage"] == "after_damage"
    snapshot = (await client.get(f"/game/combat/{session.id}", headers=headers)).json()
    restored = snapshot["turn_states"][hero.id]["pending_attack_reaction"]
    assert [item["type"] for item in restored["options"]] == ["hellish_rebuke"]
    late_shield = await react(client, incoming_battle, after, "shield")
    assert late_shield.status_code == 409
    rebuke = await react(client, incoming_battle, after, "hellish_rebuke")
    assert rebuke.status_code == 200 and rebuke.json()["combat_over"], rebuke.text
    await db_session.refresh(hero)
    assert hero.hp_current == decline.json()["target_state"]["hp_current"]
    retry = await react(client, incoming_battle, after, "hellish_rebuke")
    assert retry.json() == rebuke.json()


async def test_unseen_attacker_does_not_offer_an_unusable_rebuke(client, db_session, incoming_battle):
    session, hero, _, _, _ = incoming_battle
    hero.known_spells = ["Hellish Rebuke"]
    session.game_state = {**session.game_state, "enemies": [
        {**session.game_state["enemies"][0], "conditions": ["invisible"]}]}
    await db_session.commit()
    result = await ai_turn(client, incoming_battle)
    assert not result["reaction_prompt"] and result["next_turn_index"] == 1
    await db_session.refresh(hero)
    assert hero.hp_current < 30 and hero.spell_slots["1st"] == 3


async def test_last_hit_reaction_does_not_skip_post_attack_reposition(client, db_session, incoming_battle, monkeypatch):
    import api.combat.ai_turn_attack as attacks
    session, _, combat, _, _ = incoming_battle
    session.game_state = {**session.game_state, "enemies": [
        {**session.game_state["enemies"][0], "multiattack": 1}]}
    await db_session.commit()
    attack = await ai_turn(client, incoming_battle)
    response = await react(client, incoming_battle, attack["reaction_prompt"], "shield")
    assert response.status_code == 200, response.text
    monkeypatch.setattr(attacks, "choose_skirmisher_reposition", lambda **kwargs: {
        "x": 4, "y": 5, "from": {"x": 5, "y": 5}, "steps": 1})
    finished = await ai_turn(client, incoming_battle)
    assert finished["next_turn_index"] == 1
    assert finished["skirmisher_reposition"]["to"] == {"x": 4, "y": 5}
    await db_session.refresh(combat)
    assert combat.turn_states["enemy"]["attacks_made"] == 1


async def test_zero_damage_hit_still_triggers_armor_retaliation(client, db_session, incoming_battle):
    session, hero, _, _, _ = incoming_battle
    hero.known_spells = []
    hero.derived = {**hero.derived, "immunities": ["slashing"]}
    hero.class_resources = {"temporary_hp": 5, "temporary_hp_source": "armor_of_agathys",
        "armor_of_agathys_active": True, "armor_of_agathys_damage": 5}
    await db_session.commit()
    result = await ai_turn(client, incoming_battle)
    assert result["damage"] == 0 and not result["concentration_checks"]
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.hp_current == 30 and hero.class_resources["temporary_hp"] == 5
    assert session.game_state["enemies"][0]["hp_current"] == 90


@pytest.fixture
async def legendary_battle(db_session, incoming_battle):
    session, _, _, _, _ = incoming_battle
    enemy = {**session.game_state["enemies"][0], "attack_bonus": 5,
        "legendary_action_uses": 3, "legendary_action_uses_remaining": 3,
        "legendary_actions": [{"id": "tail", "name": "Tail", "cost": 1,
            "attack_bonus": 5, "damage_dice": "1d6", "damage_type": "slashing"}]}
    session.game_state = {**session.game_state, "enemies": [enemy]}
    await db_session.commit()
    return incoming_battle


async def legendary_hit(client, battle, boss_window_intent):
    session, hero, _, headers, _ = battle
    response = await client.post(f"/game/combat/{session.id}/legendary-action", headers=headers,
        json=await boss_window_intent(session.id, "legendary", {"actor_id": "enemy", "action_id": "tail", "target_id": hero.id}, declare=True))
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("reaction", ["shield", "decline"])
async def test_legendary_lethal_hit_waits_before_damage_and_settles_once(boss_window_intent, client, db_session, legendary_battle, reaction, combat_server_dice):
    session, hero, combat, _, _ = legendary_battle
    from services.combat_concentration_effect_service import track_concentration_condition
    hero.hp_current = 2
    hero.class_resources = {"temporary_hp": 1, "temporary_hp_source": "armor_of_agathys",
        "armor_of_agathys_active": True, "armor_of_agathys_damage": 5}
    enemy = dict(session.game_state["enemies"][0])
    enemy["conditions"] = ["blessed"]
    track_concentration_condition(enemy, "blessed", caster_id=hero.id, spell_name="Bless", condition_preexisting=False)
    session.game_state = {**session.game_state, "enemies": [enemy]}
    await db_session.commit()
    combat_server_dice(d20=[8], damage=[4])  # Bless adds 4: 8 + 5 + 4 < Shield AC 19.
    hit = await legendary_hit(client, legendary_battle, boss_window_intent)
    assert hit["damage"] == 0 and hit["target_state"]["hp_current"] == 2
    assert hit["reaction_prompt"]["resolution_stage"] == "before_damage"
    assert "awaiting" in hit["narration"]
    await db_session.refresh(hero)
    assert hero.concentration == "Bless" and hero.class_resources["temporary_hp"] == 1
    result = await react(client, legendary_battle, hit["reaction_prompt"], reaction)
    assert result.status_code == 200, result.text
    retry = await react(client, legendary_battle, hit["reaction_prompt"], reaction)
    assert retry.json() == result.json()
    await db_session.refresh(hero)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    enemy = session.game_state["enemies"][0]
    assert enemy["legendary_action_uses_remaining"] == 2
    assert hero.hp_current == (2 if reaction == "shield" else 0)
    assert hero.concentration == ("Bless" if reaction == "shield" else None)
    assert enemy["hp_current"] == (100 if reaction == "shield" else 95)
    assert ("blessed" in enemy["conditions"]) == (reaction == "shield")
    assert combat.current_turn_index == 0


async def test_legendary_attack_respects_existing_shield_until_next_turn(boss_window_intent, client, db_session, legendary_battle):
    _, hero, _, _, _ = legendary_battle
    first = await legendary_hit(client, legendary_battle, boss_window_intent)
    shield = await react(client, legendary_battle, first["reaction_prompt"], "shield")
    assert shield.status_code == 200, shield.text
    second = await legendary_hit(client, legendary_battle, boss_window_intent)
    assert second["attack"]["target_ac"] == 19 and not second["hit"]
    assert second["damage"] == 0 and not second["reaction_prompt"]
    await db_session.refresh(hero)
    assert hero.hp_current == 30 and hero.spell_slots["1st"] == 2


async def test_legendary_immediate_damage_preserves_concentration_cleanup(boss_window_intent, client, db_session, legendary_battle):
    from services.combat_concentration_effect_service import track_concentration_condition
    session, hero, _, _, _ = legendary_battle
    hero.hp_current = 2
    hero.known_spells = []
    enemy = dict(session.game_state["enemies"][0])
    enemy["conditions"] = ["blessed"]
    track_concentration_condition(enemy, "blessed", caster_id=hero.id, spell_name="Bless", condition_preexisting=False)
    session.game_state = {**session.game_state, "enemies": [enemy]}
    await db_session.commit()
    hit = await legendary_hit(client, legendary_battle, boss_window_intent)
    assert hit["damage"] == 4 and hit["target_state"]["hp_current"] == 0
    assert hit["concentration_check"]["broke"] is True
    assert not hit["reaction_prompt"]
    await db_session.refresh(session)
    assert session.game_state["enemies"][0]["legendary_action_uses_remaining"] == 2
    assert "blessed" not in session.game_state["enemies"][0]["conditions"]
    logs = (await db_session.execute(select(GameLog).where(GameLog.session_id == session.id))).scalars().all()
    assert len([log for log in logs if (log.dice_result or {}).get("type") == "concentration"]) == 1


async def test_legendary_damage_then_distinct_rebuke_window(boss_window_intent, client, db_session, legendary_battle):
    session, hero, _, headers, _ = legendary_battle
    hero.known_spells = ["Hellish Rebuke"]
    hero.concentration = None
    await db_session.commit()
    hit = await legendary_hit(client, legendary_battle, boss_window_intent)
    assert hit["damage"] == 4 and hit["target_state"]["hp_current"] == 26
    prompt = hit["reaction_prompt"]
    assert prompt["resolution_stage"] == "after_damage"
    assert [option["type"] for option in prompt["available_reactions"]] == ["hellish_rebuke"]
    blocked = await client.post(f"/game/combat/{session.id}/legendary-action", headers=headers,
        json={"actor_id": "enemy", "action_id": "tail", "target_id": hero.id, "combat_id": hit["combat_id"], "window_id": "stale-window"})
    assert blocked.status_code == 409
    result = await react(client, legendary_battle, prompt, "hellish_rebuke")
    assert result.status_code == 200, result.text
    retry = await react(client, legendary_battle, prompt, "hellish_rebuke")
    assert retry.json() == result.json()
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.hp_current == 26 and hero.spell_slots["1st"] == 2
    assert session.game_state["enemies"][0]["hp_current"] == 92


async def test_legendary_retaliation_victory_keeps_cleanup_and_spent_resource(boss_window_intent, client, db_session, legendary_battle):
    session, hero, combat, _, _ = legendary_battle
    hero.known_spells = []
    hero.class_resources = {"temporary_hp": 5, "temporary_hp_source": "armor_of_agathys",
        "armor_of_agathys_active": True, "armor_of_agathys_damage": 5}
    hero.derived = {**hero.derived, "immunities": ["slashing"]}
    session.game_state = {**session.game_state, "enemies": [{**session.game_state["enemies"][0], "hp_current": 5}]}
    await db_session.commit()
    combat_id = combat.id
    hit = await legendary_hit(client, legendary_battle, boss_window_intent)
    assert hit["combat_over"] is True and hit["outcome"] == "victory" and hit["combat"] is None
    assert hit["damage"] == 0 and hit["target_state"]["hp_current"] == 30
    await db_session.refresh(session)
    assert not session.combat_active
    assert session.game_state["enemies"][0]["hp_current"] == 0
    assert session.game_state["enemies"][0]["legendary_action_uses_remaining"] == 2
    assert (await db_session.execute(select(CombatState).where(CombatState.id == combat_id))).scalar_one_or_none() is None
