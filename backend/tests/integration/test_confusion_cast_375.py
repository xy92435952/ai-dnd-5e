"""Native declarations and original receipts for the 2014 Confusion spell."""
from copy import deepcopy

import pytest

from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_ice_storm_152_acceptance import burning_battle, ice_battle, shield_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def confusion_field(db_session, spell_battle):
    session, caster, combat, headers, body = spell_battle
    caster.level = 9
    caster.known_spells = caster.prepared_spells = ['Confusion']
    caster.spell_slots = {'4th': 2, '5th': 1}
    caster.derived = calc_derived('Wizard', 9, caster.ability_scores)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['ability_scores'] = {'wis': 10}
    for identity in ('upcast', 'above', 'behind_wall', 'outside'):
        enemies.append({'id': identity, 'name': identity, 'hp_current': 100,
            'ability_scores': {'wis': 10}, 'derived': {'hp_max': 100, 'ac': 10}})
        combat.turn_order = [*combat.turn_order, {'character_id': identity, 'is_enemy': True}]
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {caster.id: {'x': 7, 'y': 1}, 'target': {'x': 7, 'y': 5},
        'upcast': {'x': 9, 'y': 6}, 'above': {'x': 7, 'y': 5, 'z': 10},
        'behind_wall': {'x': 5, 'y': 5}, 'outside': {'x': 10, 'y': 7}}
    combat.grid_data = {'6_5': 'wall'}
    body.update(spell_name='Confusion', spell_level=4, target_ids=['behind_wall'], aoe_center='7_5')
    await db_session.commit()
    return session, caster, combat, headers, body


@pytest.mark.parametrize('direct, level, expected', [
    (False, 4, ['target', 'above']), (True, 5, ['target', 'upcast', 'above']),
])
async def test_confusion_area_uses_actual_members_and_original_wisdom_saves(
        client, db_session, confusion_field, combat_server_dice, direct, level, expected):
    session, caster, _, headers, body = confusion_field
    url = f'/game/combat/{session.id}'
    body['spell_level'] = level
    combat_server_dice(d20=[1, 20, 20])
    if direct:
        route, request = '/spell', body
    else:
        prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
        assert prepared.status_code == 200, prepared.text
        assert [row['id'] for row in prepared.json()['targets']] == expected
        await db_session.refresh(caster)
        assert caster.spell_slots == {'4th': 2, '5th': 1}
        route, request = '/spell-confirm', {'pending_spell_id': prepared.json()['pending_spell_id']}
    response = await client.post(url + route, headers=headers, json=request)
    assert response.status_code == 200, response.text
    result = response.json()
    assert [row['target_id'] for row in result['target_results']] == expected
    assert [(row['save']['ability'], row['save']['d20']) for row in result['target_results']] == [
        ('wis', 1), *[('wis', 20) for _ in expected[1:]]]
    assert (await client.post(url + route, headers=headers, json=request)).json() == result
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert caster.spell_slots == ({'4th': 1, '5th': 1} if level == 4 else {'4th': 2, '5th': 0})
    assert caster.concentration == '混乱术'
    targets = session.game_state['enemies']
    assert [row['id'] for row in targets if 'confused' in row.get('conditions', [])] == ['target']
    assert targets[0]['hp_current'] == 100
    metadata = targets[0]['condition_durations']['confused']
    assert metadata['save_dc'] == result['target_results'][0]['save']['dc']
    assert metadata['source_id'] == str(caster.id)
    assert metadata['duration_rounds'] == 10


async def test_confusion_out_of_range_center_rejected_before_payment(client, db_session, confusion_field):
    session, caster, _, headers, body = confusion_field
    response = await client.post(f'/game/combat/{session.id}/spell', headers=headers,
        json={**body, 'aoe_center': '7_5_91'})
    assert response.status_code == 400, response.text
    assert '90尺' in response.text
    await db_session.refresh(caster)
    assert caster.spell_slots == {'4th': 2, '5th': 1}
    assert caster.concentration is None


async def test_real_confusion_cast_drives_turn_table_and_repeat_save(
        client, db_session, confusion_field, combat_turn_intent, combat_server_dice):
    from services.combat_action_rules_service import can_take_reaction

    session, caster, combat, headers, body = confusion_field
    url = f'/game/combat/{session.id}'
    original_dc = caster.derived['spell_save_dc']
    combat_server_dice(d20=[1, 20], damage=[3])
    cast = await client.post(url + '/spell', headers=headers, json=body)
    assert cast.status_code == 200, cast.text
    await db_session.refresh(session)
    target = session.game_state['enemies'][0]
    assert not can_take_reaction(target)
    caster.derived = {**caster.derived, 'spell_save_dc': 99}
    await db_session.commit()
    start = await client.post(url + '/end-turn', headers=headers,
        json=await combat_turn_intent(session.id))
    assert start.status_code == 200, start.text
    assert start.json()['confusion_turn']['roll'] == 3
    await db_session.refresh(combat)
    followup = await client.post(url + '/ai-turn', headers=headers,
        json=await combat_turn_intent(session.id))
    assert followup.status_code == 200, followup.text
    save = followup.json()['confusion_end_save']
    assert save['save']['ability'] == 'wis' and save['save']['dc'] == original_dc
    assert save['save']['d20'] == 20 and save['ended']
    await db_session.refresh(session)
    assert can_take_reaction(session.game_state['enemies'][0])


async def test_ending_original_concentration_clears_all_failed_targets(
        client, db_session, confusion_field, combat_server_dice):
    session, caster, _, headers, body = confusion_field
    combat_server_dice(d20=[1, 1])
    url = f'/game/combat/{session.id}'
    cast = await client.post(url + '/spell', headers=headers, json=body)
    assert cast.status_code == 200, cast.text
    await db_session.refresh(session)
    assert [row['id'] for row in session.game_state['enemies'] if 'confused' in row.get('conditions', [])] == [
        'target', 'above']
    end = await client.post(url + '/concentration/end', headers=headers, json={'character_id': caster.id})
    assert end.status_code == 200, end.text
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert caster.concentration is None
    assert not any('confused' in row.get('conditions', []) for row in session.game_state['enemies'])


async def test_enemy_confusion_uses_the_full_saved_area(
        client, db_session, confusion_field, combat_server_dice, monkeypatch):
    from unittest.mock import AsyncMock

    from services import ai_combat_agent
    from services.combat_death_save_service import turn_token

    session, hero, combat, headers, _ = confusion_field
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(level=9, known_spells=['Confusion'], spell_slots={'5th': 1},
        equipment={'gear': ['Component Pouch']},
        derived={'hp_max': 100, 'ac': 10, 'spell_save_dc': 16, 'spell_ability': 'int'})
    combat.current_turn_index = 1
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 7, 'y': 1},
        hero.id: {'x': 7, 'y': 5}}
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': 'Confusion',
        'target_id': hero.id, 'spell_level': 5, '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    combat_server_dice(d20=[20, 1, 20])
    done = await client.post(f'/game/combat/{session.id}/ai-turn', headers=headers,
        json={'expected_turn_token': turn_token(combat)})
    assert done.status_code == 200, done.text
    rows = done.json()['target_results']
    assert [(row['target_id'], row['save']['dc']) for row in rows] == [
        (hero.id, 16), ('upcast', 16), ('above', 16)]
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['spell_slots'] == {'5th': 0}
    assert 'confused' in session.game_state['enemies'][1]['conditions']
    assert decision.await_count == 1


async def test_ready_confusion_uses_fixed_center_and_original_dc(
        client, db_session, ice_battle, combat_turn_intent, combat_server_dice):
    session, caster, combat, headers, _, mover = ice_battle
    caster.known_spells = caster.prepared_spells = ['Confusion']
    caster.equipment = {'gear': ['Component Pouch']}
    combat.entity_positions = {caster.id: {'x': 3, 'y': 5}, mover.id: {'x': 3, 'y': 8},
        'target': {'x': 10, 'y': 5}, 'keepalive': {'x': 19, 'y': 10}}
    await db_session.commit()
    combat_server_dice(d20=[1])
    url = f'/game/combat/{session.id}'
    declaration = {'entity_id': caster.id, 'action_type': 'spell', 'target_id': mover.id,
        'trigger': 'target_moves', 'trigger_match': 'any_movement', 'spell_name': 'Confusion',
        'spell_level': 4, 'aoe_center': '10_5', **await combat_turn_intent(session.id)}
    declared = await client.post(url + '/ready-action', headers=headers, json=declaration)
    assert declared.status_code == 200, declared.text
    await db_session.refresh(caster)
    assert caster.spell_slots == {'4th': 1, '5th': 1}
    original_dc = caster.derived['spell_save_dc']
    caster.derived = {**caster.derived, 'spell_save_dc': 99}
    await db_session.commit()
    next_turn = await client.post(url + '/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert next_turn.status_code == 200, next_turn.text
    movement = {'entity_id': mover.id, 'to_x': 4, 'to_y': 8, **await combat_turn_intent(session.id)}
    waiting = await client.post(url + '/move', headers=headers, json=movement)
    assert waiting.status_code == 200 and waiting.json().get('pending_movement'), waiting.text
    current = await client.get(url, headers=headers)
    prompt = current.json()['turn_states'][caster.id]['pending_ready_trigger']
    answer = {'character_id': caster.id, 'combat_id': combat.id, 'reaction_type': 'ready_spell',
        'target_id': mover.id, 'pending_reaction_id': prompt['pending_reaction_id']}
    released = await client.post(url + '/reaction', headers=headers, json=answer)
    assert released.status_code == 200 and not released.json().get('pending_movement'), released.text
    replay = await client.post(url + '/move', headers=headers, json=movement)
    assert replay.status_code == 200 and not replay.json().get('pending_movement'), replay.text
    outcome, = replay.json()['ready_action_results']
    assert outcome.get('applied'), outcome
    affected, = outcome['target_results']
    assert affected['target_id'] == 'target' and affected['save']['dc'] == original_dc
    await db_session.refresh(caster)
    await db_session.refresh(mover)
    await db_session.refresh(session)
    assert caster.spell_slots == {'4th': 1, '5th': 1} and caster.concentration == '混乱术'
    assert 'confused' in session.game_state['enemies'][0]['conditions']
    assert 'confused' not in (mover.conditions or [])
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == released.json()


async def test_confusion_selected_behind_wall_forms_on_near_side(
        client, db_session, confusion_field, combat_server_dice):
    session, caster, combat, headers, body = confusion_field
    combat.grid_data = {'7_4': 'wall'}
    await db_session.commit()
    combat_server_dice(d20=[20])
    response = await client.post(f'/game/combat/{session.id}/spell', headers=headers,
        json={**body, 'aoe_center': '7_8'})
    assert response.status_code == 200, response.text
    row, = response.json()['target_results']
    assert row['target_id'] == caster.id and row['save']['success']
    await db_session.refresh(caster)
    assert caster.spell_slots == {'4th': 1, '5th': 1}


async def test_ninth_ring_keeps_the_exact_sphere_boundary_and_pays_once(
        client, db_session, confusion_field, combat_server_dice):
    session, caster, combat, headers, body = confusion_field
    caster.level = 17
    caster.derived = calc_derived('Wizard', 17, caster.ability_scores)
    caster.spell_slots = {'9th': 1}
    combat.entity_positions = {caster.id: {'x': 3, 'y': 1}, 'target': {'x': 19, 'y': 5},
        'upcast': {'x': 19, 'y': 6}, 'above': {'x': 19, 'y': 5, 'z': 5},
        'behind_wall': {'x': 1, 'y': 5}, 'outside': {'x': 2, 'y': 5}}
    combat.grid_data = {}
    await db_session.commit()
    combat_server_dice(d20=[1])
    url = f'/game/combat/{session.id}/spell'
    command = {**body, 'spell_level': 9, 'aoe_center': '12_5'}
    original = await client.post(url, headers=headers, json=command)
    assert original.status_code == 200, original.text
    row, = original.json()['target_results']
    assert row['target_id'] == 'target' and row['save']['ability'] == 'wis' and not row['save']['success']
    assert (await client.post(url, headers=headers, json=command)).json() == original.json()
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert caster.spell_slots == {'9th': 0}
    assert [actor['id'] for actor in session.game_state['enemies'] if 'confused' in actor.get('conditions', [])] == [
        'target']
