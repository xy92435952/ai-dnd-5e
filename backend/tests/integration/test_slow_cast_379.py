"""Verify selected Slow targets through the combat spell endpoints."""
from copy import deepcopy

import pytest

from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401


pytestmark = pytest.mark.integration


@pytest.fixture
async def slow_field(db_session, spell_battle):
    session, caster, combat, headers, body = spell_battle
    caster.level = 7
    caster.known_spells = caster.prepared_spells = ['Slow']
    caster.spell_slots = {'3rd': 2, '4th': 1}
    caster.derived = calc_derived('Wizard', 7, caster.ability_scores)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['ability_scores'] = {'wis': 10}
    enemies[0]['speed'] = 30
    for identity in ('high_edge', 'over', 'outside', 'wall_side', 'b', 'c', 'd', 'e', 'spare'):
        enemies.append({'id': identity, 'name': identity, 'hp_current': 100,
            'ability_scores': {'wis': 10}, 'derived': {'hp_max': 100, 'ac': 10}})
        combat.turn_order = [*combat.turn_order, {'character_id': identity, 'is_enemy': True}]
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {caster.id: {'x': 7, 'y': 1}, 'target': {'x': 8, 'y': 5},
        'high_edge': {'x': 11, 'y': 5, 'z': 40}, 'over': {'x': 11, 'y': 5, 'z': 45},
        'outside': {'x': 12, 'y': 5}, 'wall_side': {'x': 4, 'y': 5},
        'b': {'x': 7, 'y': 6}, 'c': {'x': 8, 'y': 6}, 'd': {'x': 9, 'y': 6},
        'e': {'x': 10, 'y': 6}, 'spare': {'x': 10, 'y': 7}}
    combat.grid_data = {'6_5': 'wall'}
    body.update(spell_name='Slow', spell_level=3, target_ids=['target', 'high_edge'], aoe_center='7_5_0')
    await db_session.commit()
    return session, caster, combat, headers, body


@pytest.mark.parametrize('direct, level, selected', [
    (False, 3, ['target', 'high_edge']),
    (True, 4, ['target', 'high_edge', 'b', 'c', 'd', 'e']),
])
async def test_slow_saves_only_for_selected_creatures_and_replays_once(
        client, db_session, slow_field, combat_server_dice, direct, level, selected):
    session, caster, _, headers, body = slow_field
    original_dc = caster.derived['spell_save_dc']
    base = f'/game/combat/{session.id}'
    body.update(spell_level=level, target_ids=selected)
    combat_server_dice(d20=[1, *([20] * (len(selected) - 1))])
    if direct:
        url, command = base + '/spell', body
    else:
        preview = await client.post(base + '/spell-roll', headers=headers, json=body)
        assert preview.status_code == 200, preview.text
        assert [row['id'] for row in preview.json()['targets']] == selected
        await db_session.refresh(caster)
        assert caster.spell_slots == {'3rd': 2, '4th': 1}
        url = base + '/spell-confirm'
        command = {'pending_spell_id': preview.json()['pending_spell_id']}
    cast = await client.post(url, headers=headers, json=command)
    assert cast.status_code == 200, cast.text
    rows = cast.json()['target_results']
    assert [row['target_id'] for row in rows] == selected
    assert [(row['save']['ability'], row['save']['dc'], row['save']['success']) for row in rows] == [
        ('wis', original_dc, False), *[('wis', original_dc, True) for _ in selected[1:]]]
    assert (await client.post(url, headers=headers, json=command)).json() == cast.json()
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert caster.spell_slots == ({'3rd': 1, '4th': 1} if level == 3 else {'3rd': 2, '4th': 0})
    assert caster.concentration == '缓慢术'
    targets = session.game_state['enemies']
    assert [row['id'] for row in targets if 'slowed' in row.get('conditions', [])] == ['target']
    metadata = targets[0]['condition_durations']['slowed']
    assert metadata['save_dc'] == original_dc and metadata['source_id'] == str(caster.id)
    assert metadata['duration_rounds'] == 10


@pytest.mark.parametrize('selection', [
    ['outside'], ['over'], ['wall_side'], ['target', 'target'],
    ['target', 'high_edge', 'b', 'c', 'd', 'e', 'spare'], [],
])
async def test_slow_rejects_invalid_selection_without_paying(client, db_session, slow_field, selection):
    session, caster, _, headers, body = slow_field
    request = {**body, 'target_ids': selection}
    response = await client.post(f'/game/combat/{session.id}/spell', headers=headers, json=request)
    assert response.status_code == 400, response.text
    assert ('选择' in response.text or '范围' in response.text) and '尚未' not in response.text
    await db_session.refresh(caster)
    assert caster.spell_slots == {'3rd': 2, '4th': 1} and caster.concentration is None


async def test_real_slow_drives_reaction_speed_and_repeat_save(
        client, db_session, slow_field, combat_turn_intent, combat_server_dice, monkeypatch):
    from unittest.mock import AsyncMock

    from services import ai_combat_agent
    from services.combat_action_rules_service import can_take_reaction
    from services.combat_turn_limits_service import entity_movement_squares
    from services.dnd_dice import armor_class_against_attack, roll_saving_throw

    session, caster, _, headers, body = slow_field
    original_dc = caster.derived['spell_save_dc']
    base = f'/game/combat/{session.id}'
    combat_server_dice(d20=[1, 20])
    cast = await client.post(base + '/spell', headers=headers, json={**body, 'target_ids': ['target']})
    assert cast.status_code == 200, cast.text
    await db_session.refresh(session)
    actor = session.game_state['enemies'][0]
    assert not can_take_reaction(actor) and entity_movement_squares(actor) == 3
    assert armor_class_against_attack(14, actor['conditions']) == 12
    dexterity = roll_saving_throw(actor, 'dex', 12, d20_roller=lambda _: {'rolls': [13]})
    assert dexterity['total'] == 11 and not dexterity['success'] and not dexterity['disadvantage']
    caster.derived = {**caster.derived, 'spell_save_dc': 99}
    await db_session.commit()
    start = await client.post(base + '/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert start.status_code == 200, start.text
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', AsyncMock(return_value={
        'action_type': 'end_turn', '_planned': True}))
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    finish = await client.post(base + '/ai-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert finish.status_code == 200, finish.text
    await db_session.refresh(session)
    actor = session.game_state['enemies'][0]
    assert can_take_reaction(actor) and entity_movement_squares(actor) == 6
    from sqlalchemy import select

    from models import GameLog

    saved = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    events = [row.dice_result for row in saved if (row.dice_result or {}).get('condition') == 'slowed']
    assert any(row['save']['dc'] == original_dc and row['ended'] for row in events)


async def test_ai_slow_selects_hostiles_without_affecting_its_allies(
        client, db_session, slow_field, combat_server_dice, monkeypatch):
    from unittest.mock import AsyncMock

    from models import Character
    from services import ai_combat_agent
    from services.combat_death_save_service import turn_token

    session, hero, combat, headers, _ = slow_field
    ally = Character(id='slow-hero-ally', session_id=session.id, name='Second hero',
        race='Human', char_class='Fighter', level=1, hp_current=20, ability_scores={'wis': 10},
        derived={'hp_max': 20, 'ac': 12}, conditions=[], is_player=False)
    db_session.add(ally)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(level=5, known_spells=['Slow'], spell_slots={'3rd': 1},
        equipment={'gear': ['Component Pouch']},
        derived={'hp_max': 100, 'ac': 10, 'spell_save_dc': 16, 'spell_ability': 'int'})
    session.game_state = {**session.game_state, 'enemies': enemies, 'companion_ids': [ally.id]}
    combat.current_turn_index = 1
    combat.turn_order = [*combat.turn_order, {'character_id': ally.id, 'is_enemy': False}]
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 7, 'y': 1},
        hero.id: {'x': 7, 'y': 5}, ally.id: {'x': 8, 'y': 4}}
    await db_session.commit()
    ai = AsyncMock(return_value={'action_type': 'spell', 'action_name': 'Slow',
        'target_id': hero.id, 'spell_level': 3, '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', ai)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(d20=[1, 20])
    base = f'/game/combat/{session.id}/ai-turn'
    body = {'expected_turn_token': turn_token(combat)}
    cast = await client.post(base, headers=headers, json=body)
    assert cast.status_code == 200, cast.text
    assert [(row['target_id'], row['save']['dc']) for row in cast.json()['target_results']] == [
        (hero.id, 16), (ally.id, 16)]
    assert (await client.post(base, headers=headers, json=body)).json() == cast.json()
    await db_session.refresh(hero)
    await db_session.refresh(ally)
    await db_session.refresh(session)
    assert 'slowed' in hero.conditions and 'slowed' not in ally.conditions
    assert session.game_state['enemies'][0]['spell_slots'] == {'3rd': 0}
    assert all('slowed' not in (enemy.get('conditions') or []) for enemy in session.game_state['enemies'])
    assert ai.await_count == 1


async def test_slow_explicit_face_includes_only_the_requested_volume(
        client, db_session, slow_field, combat_server_dice):
    session, caster, combat, headers, body = slow_field
    combat.grid_data = {}
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 7, 'y': 5, 'z': 40}}
    await db_session.commit()
    url = f'/game/combat/{session.id}/spell'
    body = {**body, 'aoe_center': '7_5_40:top', 'target_ids': ['target']}
    rejected = await client.post(url, headers=headers, json=body)
    assert rejected.status_code == 400, rejected.text
    combat_server_dice(d20=[20, 1])
    response = await client.post(url, headers=headers,
        json={**body, 'area_include_origin': True, 'target_ids': ['target', 'high_edge']})
    assert response.status_code == 200, response.text
    assert [row['target_id'] for row in response.json()['target_results']] == ['target', 'high_edge']
    await db_session.refresh(caster)
    assert caster.spell_slots == {'3rd': 1, '4th': 1}
