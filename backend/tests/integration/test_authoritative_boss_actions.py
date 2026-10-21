"""Admit boss commands through actual end-turn windows, including lost responses."""
import asyncio
from copy import deepcopy

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import CombatState, GameLog

pytestmark = pytest.mark.integration


@pytest.fixture(params=["legendary", "lair"])
async def boss_battle(combat_turn_intent, request, client, db_session, sample_session, sample_character, sample_user, combat_server_dice):
    kind = request.param
    hero, session = sample_character, sample_session
    hero.hp_current = 20
    hero.derived = {**hero.derived, "hp_max": 20, "ac": 14}
    enemy = {"id": "boss", "name": "Boss", "hp_current": 50, "derived": {"hp_max": 50, "ac": 12},
        "legendary_action_uses": 3, f"{kind}_actions": [
            {"id": "tail", "name": "Tail", "cost": 1, "attack_bonus": 5, "damage_dice": "1d6", "damage_type": "slashing"},
            {"id": "watch", "name": "Watch", "cost": 1, "description": "Looks around."}]}
    session.combat_active = True
    session.game_state = {**session.game_state, "enemies": [enemy]}
    combat = CombatState(session_id=session.id, round_number=1, current_turn_index=0, turn_states={},
        turn_order=[{"character_id": hero.id, "name": hero.name, "is_player": True, "initiative": 24},
                    {"character_id": "boss", "name": "Boss", "is_enemy": True, "initiative": 10}],
        entity_positions={hero.id: {"x": 5, "y": 5}, "boss": {"x": 6, "y": 5}})
    db_session.add(combat)
    await db_session.commit()
    combat_server_dice(d20=[12], damage=[4])
    headers = {"Authorization": f"Bearer {create_token(sample_user.id, sample_user.username)}"}
    ended = await client.post(f"/game/combat/{session.id}/end-turn", headers=headers, json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    prompt = ended.json()[f"{kind}_action_prompt"]
    assert prompt["combat_id"] == combat.id and prompt["window_id"]
    intent = {"combat_id": combat.id, "window_id": prompt["window_id"], "action_id": "tail", "target_id": hero.id,
        ("actor_id" if kind == "legendary" else "source_id"): "boss"}
    return session, hero, combat, headers, kind, intent


def boss_url(battle, *, skip=False):
    session, _, _, _, kind, _ = battle
    return f"/game/combat/{session.id}/{kind}-action" + ("/skip" if skip else "")


async def test_boss_window_survives_refresh_and_replays_one_spend(client, db_session, boss_battle):
    session, hero, _, headers, kind, intent = boss_battle
    snapshot = (await client.get(f"/game/combat/{session.id}", headers=headers)).json()
    assert snapshot[f"{kind}_action_prompt"]["window_id"] == intent["window_id"]
    first, retry = await asyncio.gather(*(client.post(boss_url(boss_battle), headers=headers, json=intent) for _ in range(2)))
    assert first.status_code == retry.status_code == 200, (first.text, retry.text)
    assert first.json() == retry.json()
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.hp_current == 16
    if kind == "legendary":
        assert session.game_state["enemies"][0]["legendary_action_uses_remaining"] == 2
    logs = (await db_session.execute(select(GameLog).where(GameLog.session_id == session.id))).scalars().all()
    assert len([log for log in logs if (log.dice_result or {}).get("type") == f"{kind}_action"]) == 1
    changed = await client.post(boss_url(boss_battle), headers=headers, json={**intent, "action_id": "watch"})
    assert changed.status_code == 409
    skip = await client.post(boss_url(boss_battle, skip=True), headers=headers,
        json={key: intent[key] for key in ("combat_id", "window_id")})
    assert skip.status_code == 409


async def test_skip_is_a_final_replayable_window_choice(client, db_session, boss_battle):
    session, hero, _, headers, _, intent = boss_battle
    body = {key: intent[key] for key in ("combat_id", "window_id")}
    first = await client.post(boss_url(boss_battle, skip=True), headers=headers, json=body)
    retry = await client.post(boss_url(boss_battle, skip=True), headers=headers, json=body)
    assert first.status_code == retry.status_code == 200, first.text
    assert first.json() == retry.json()
    changed = await client.post(boss_url(boss_battle), headers=headers, json=intent)
    assert changed.status_code == 409
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.hp_current == 20
    assert not session.game_state.get("active_legendary_action_prompt")
    assert not session.game_state.get("active_lair_action_prompt")


async def test_boss_window_rejects_foreign_context_action_and_targets(client, db_session, boss_battle):
    _, hero, _, headers, kind, intent = boss_battle
    for change in [{"combat_id": "old"}, {"window_id": "old"}, {"action_id": "forged"},
                   {"target_id": "boss"}, {"target_ids": [hero.id, "boss"]},
                   {("actor_id" if kind == "legendary" else "source_id"): "another"}]:
        result = await client.post(boss_url(boss_battle), headers=headers, json={**intent, **change})
        assert result.status_code == 409, result.text
    result = await client.post(boss_url(boss_battle), headers=headers, json={**intent, "damage": 999})
    assert result.status_code == 422
    await db_session.refresh(hero)
    assert hero.hp_current == 20


async def test_active_window_blocks_turn_advance_and_new_attacks(combat_turn_intent, client, boss_battle, combat_attack_intent):
    session, hero, _, headers, _, _ = boss_battle
    for path, body in [("ai-turn", None), ("end-turn", await combat_turn_intent(session.id)), ("move", {"entity_id": hero.id, "to_x": 5, "to_y": 6})]:
        result = await client.post(f"/game/combat/{session.id}/{path}", headers=headers, json=body)
        assert result.status_code == 409, result.text
    intent = await combat_attack_intent(session.id, {"entity_id": hero.id, "target_id": "boss"})
    result = await client.post(f"/game/combat/{session.id}/attack-roll", headers=headers, json=intent)
    assert result.status_code == 409, result.text
    natural = await client.post("/game/action", headers=headers,
        json={"session_id": session.id, "character_id": hero.id, "action_text": "Attack the boss"})
    assert natural.status_code == 409, natural.text


async def test_retry_during_resulting_defensive_reaction_is_read_only(client, db_session, boss_battle):
    session, hero, combat, headers, _, intent = boss_battle
    hero.char_class = "Wizard"
    hero.known_spells = ["Shield"]
    hero.spell_slots = {"1st": 2}
    await db_session.commit()
    first = await client.post(boss_url(boss_battle), headers=headers, json=intent)
    assert first.status_code == 200 and first.json()["damage"] == 0, first.text
    assert first.json()["reaction_prompt"]["resolution_stage"] == "before_damage"
    retry = await client.post(boss_url(boss_battle), headers=headers, json=intent)
    assert retry.status_code == 200 and retry.json() == first.json()
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    assert hero.hp_current == 20 and combat.turn_states[hero.id]["pending_attack_reaction"]


async def test_old_receipt_does_not_clear_a_later_window(client, db_session, boss_battle):
    from api.combat._shared import _set_active_ai_control_prompt
    session, _, combat, headers, kind, intent = boss_battle
    await db_session.refresh(session)
    old_prompt = deepcopy(session.game_state[f"active_{kind}_action_prompt"])
    first = await client.post(boss_url(boss_battle), headers=headers, json=intent)
    assert first.status_code == 200, first.text
    await db_session.refresh(session)
    await db_session.refresh(combat)
    old_prompt.pop("window_id")
    _set_active_ai_control_prompt(session, combat=combat, **{f"{kind}_action_prompt": old_prompt})
    await db_session.commit()
    fresh_id = old_prompt["window_id"]
    retry = await client.post(boss_url(boss_battle), headers=headers, json=intent)
    assert retry.status_code == 200 and retry.json() == first.json()
    await db_session.refresh(session)
    assert session.game_state[f"active_{kind}_action_prompt"]["window_id"] == fresh_id


async def test_winning_retaliation_receipt_survives_combat_deletion(client, db_session, boss_battle):
    session, hero, _, headers, _, intent = boss_battle
    await db_session.refresh(session)
    session.game_state = {**session.game_state, "enemies": [{**session.game_state["enemies"][0], "hp_current": 5}]}
    hero.class_resources = {"temporary_hp": 5, "temporary_hp_source": "armor_of_agathys",
        "armor_of_agathys_active": True, "armor_of_agathys_damage": 5}
    await db_session.commit()
    first = await client.post(boss_url(boss_battle), headers=headers, json=intent)
    assert first.status_code == 200 and first.json()["combat_over"], first.text
    retry = await client.post(boss_url(boss_battle), headers=headers, json=intent)
    assert retry.status_code == 200 and retry.json() == first.json()
    await db_session.refresh(hero)
    assert hero.hp_current == 20 and hero.class_resources["temporary_hp"] == 1


async def test_legacy_window_identity_is_stable_without_get_mutations(client, db_session, boss_battle):
    session, _, _, headers, kind, intent = boss_battle
    await db_session.refresh(session)
    original = deepcopy(session.game_state[f"active_{kind}_action_prompt"])
    for key in ("window_id", "combat_id", "turn_token"):
        original.pop(key, None)
    session.game_state = {**session.game_state, f"active_{kind}_action_prompt": original}
    await db_session.commit()
    first = (await client.get(f"/game/combat/{session.id}", headers=headers)).json()
    second = (await client.get(f"/game/combat/{session.id}", headers=headers)).json()
    projected = first[f"{kind}_action_prompt"]
    assert projected["window_id"].startswith("legacy-")
    assert second[f"{kind}_action_prompt"]["window_id"] == projected["window_id"]
    await db_session.refresh(session)
    assert session.game_state[f"active_{kind}_action_prompt"] == original
    response = await client.post(boss_url(boss_battle), headers=headers,
        json={**intent, "window_id": projected["window_id"]})
    assert response.status_code == 200, response.text
