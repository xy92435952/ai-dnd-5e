from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.combat_ai_area_targets import planned_area_targets
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_ice_storm_152_acceptance import burning_battle, ice_battle, shield_battle  # noqa: F401
from tests.integration.test_slow_ai_spell_delay import post, turn

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('direct', [False, True])
async def test_sleep_clips_requested_center_and_uses_exact_3d_occupants(
        client, db_session, spell_battle, combat_server_dice, monkeypatch, direct):
    session, caster, combat, headers, body = spell_battle
    caster.known_spells = caster.prepared_spells = ['Sleep']
    caster.hp_current = 44
    fixtures = {
        'edge': {'x': 8, 'y': 9, 'z': 10},
        'raised': {'x': 8, 'y': 5, 'z': 30},
        'over-edge': {'x': 8, 'y': 9, 'z': 15},
        'above': {'x': 8, 'y': 5, 'z': 31},
        'behind': {'x': 10, 'y': 5, 'z': 10},
        'other-plane': {'x': 8, 'y': 6, 'z': 10},
    }
    enemies = [{'id': identity, 'name': identity, 'hp_current': 3, 'derived': {'hp_max': 3},
        'class_resources': {'current_plane': 'ethereal'} if identity == 'other-plane' else {}}
        for identity in fixtures]
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.turn_order[1] = {'character_id': 'edge', 'is_enemy': True}
    combat.turn_order = list(combat.turn_order)
    combat.entity_positions = {caster.id: {'x': 2, 'y': 5}, **fixtures}
    combat.grid_data = {'9_5': 'wall', '3_5': {'terrain': 'floor', 'blocks_sight': True}, '8_8': 'half_cover'}
    await db_session.commit()
    combat_server_dice(damage=[3])
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    url = f'/game/combat/{session.id}'
    invalid = await client.post(url+'/spell-roll', headers=headers,
        json={**body, 'spell_name': 'Sleep', 'aoe_center': '8_5_91'})
    assert invalid.status_code == 400 and '90尺' in invalid.json()['detail']
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st': 3}
    intent = {**body, 'spell_name': 'Sleep', 'request_id': str(uuid4()),
        'aoe_center': '12_5_10', 'target_ids': ['above','behind']}
    if direct:
        route, command = 'spell', intent
    else:
        staged = await post(client, url, headers, 'spell-roll', intent)
        assert {row['id'] for row in staged['targets']} == {'edge','raised'}
        route, command = 'spell-confirm', {'pending_spell_id': staged['pending_spell_id']}
    result = await post(client, url, headers, route, command)
    assert result['dice_detail']['sleep_pool'] == 15 and result['dice_detail']['pool_remaining'] == 9
    await db_session.refresh(session)
    await db_session.refresh(caster)
    saved = session.game_state['enemies']
    assert {actor['id'] for actor in saved if 'unconscious' in actor.get('conditions', [])} == {'edge','raised'}
    assert caster.spell_slots == {'1st': 2}
    assert await post(client, url, headers, route, command) == result


def test_sleep_ai_targeting_drops_old_half_cell_allowance_and_accounts_for_height():
    spell = {'name':'睡眠', 'name_en':'Sleep', 'type':'utility', 'aoe':True, 'level':1, 'radius':4}
    hostiles = [{'id': name, 'hp_current': 3} for name in ('center','boundary','diagonal','above')]
    positions = {'caster': {'x': 2,'y': 5}, 'center': {'x': 8,'y': 5,'z':10},
        'boundary': {'x':8,'y':5,'z':30}, 'diagonal': {'x':12,'y':6,'z':10},
        'above': {'x':8,'y':5,'z':31}}
    assert planned_area_targets(spell, 'caster', 'center', hostiles, [], positions, {}) == ['center','boundary']


async def test_ready_sleep_spends_once_and_catches_live_occupants_independent_of_trigger(
        client, db_session, ice_battle, combat_server_dice, monkeypatch):
    session, caster, combat, headers, _, mover = ice_battle
    caster.known_spells = caster.prepared_spells = ['Sleep']
    caster.spell_slots = {'1st': 2}
    caster.equipment = {'gear': ['Component Pouch']}
    enemies = list(session.game_state['enemies'])
    enemies[0] = {**enemies[0], 'hp_current': 3}
    enemies[-1] = {**enemies[-1], 'hp_current': 3}
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {caster.id: {'x': 2, 'y': 5}, mover.id: {'x': 2, 'y': 9},
        'target': {'x': 12, 'y': 5, 'z': 10}, 'keepalive': {'x': 19, 'y': 11}}
    combat.grid_data = {}
    await db_session.commit()
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(damage=[3])
    url = f'/game/combat/{session.id}'
    command = {**turn(combat), 'request_id': str(uuid4()), 'entity_id': caster.id,
        'action_type': 'spell', 'target_id': mover.id, 'trigger': 'target_moves',
        'trigger_match': 'any_movement', 'spell_name': 'Sleep', 'spell_level': 1, 'aoe_center': '12_5_10'}
    declared = await post(client, url, headers, 'ready-action', command)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.spell_slots == {'1st': 1} and caster.concentration
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 10,'y': 5,'z': 10},
        'keepalive': {'x': 8,'y': 5,'z': 30}}
    combat.grid_data = {'9_5': 'wall'}
    await db_session.commit()
    await post(client, url, headers, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
    await db_session.refresh(combat)
    move = {**turn(combat), 'request_id': str(uuid4()), 'entity_id': mover.id, 'to_x': 3, 'to_y': 9}
    waiting = await post(client, url, headers, 'move', move)
    assert waiting.get('pending_movement'), waiting
    view = (await client.get(url, headers=headers)).json()
    prompt = view['turn_states'][caster.id]['pending_ready_trigger']
    release = {'character_id': caster.id, 'combat_id': combat.id, 'reaction_type': 'ready_spell',
        'target_id': mover.id, 'pending_reaction_id': prompt['pending_reaction_id']}
    confirmed = await post(client, url, headers, 'reaction', release)
    finished = await post(client, url, headers, 'move', move)
    assert not finished.get('pending_movement')
    outcome, = finished['ready_action_results']
    assert outcome.get('applied') and outcome['dice_detail']['pool_remaining'] == 12, outcome
    assert await post(client, url, headers, 'reaction', release) == confirmed
    assert await post(client, url, headers, 'ready-action', command) == declared
    for obj in (caster, session, mover, combat):
        await db_session.refresh(obj)
    assert caster.spell_slots == {'1st': 1} and caster.concentration is None
    assert combat.turn_states[caster.id]['reaction_used']
    assert 'unconscious' not in (mover.conditions or ())
    assert 'unconscious' not in session.game_state['enemies'][0].get('conditions', [])
    assert 'unconscious' in session.game_state['enemies'][-1]['conditions']


async def test_paid_enemy_ready_sleep_catches_occupant_outside_trigger_area(
        client, db_session, ice_battle, combat_turn_intent, combat_server_dice):
    from copy import deepcopy

    from services.combat_area_cast_service import capture_area_cast
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
    from services.spell_service import spell_service

    session, defender, combat, headers, _, mover = ice_battle
    defender.hp_current = 6
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    original = {'hp_max': 100, 'ac': 10, 'spell_save_dc': 16, 'spell_ability': 'int'}
    enemy.update(level=9, spell_slots={'1st': 1}, known_spells=[],
        derived=original, concentration=build_ready_spell_concentration_name('Sleep'))
    held = build_ready_spell_payload(actor_id='target', actor_name=enemy['name'],
        target_id=mover.id, target_name=mover.name, spell_name='Sleep', spell_level=1,
        trigger_match='any_movement', slot_already_consumed=True, slot_key='1st', slots_remaining=1)
    held.update(area_spell_policy=1, aoe_center='10_5_10',
        area_cast_snapshot=capture_area_cast(enemy, spell_service.get('睡眠'), 1, original))
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {'target': {'x': 2, 'y': 5}, defender.id: {'x': 10, 'y': 5, 'z': 30},
        mover.id: {'x': 15, 'y': 5}, 'keepalive': {'x': 19, 'y': 10}}
    combat.turn_states = {'target': {'action_used': True, 'ready_action': held}}
    combat.current_turn_index = 1
    await db_session.commit()
    combat_server_dice(damage=[3])
    url = f'/game/combat/{session.id}'
    move = {'entity_id': mover.id, 'to_x': 16, 'to_y': 5, **await combat_turn_intent(session.id)}
    response = await post(client, url, headers, 'move', move)
    assert not response.get('pending_movement'), response
    outcome, = response['ready_action_results']
    assert outcome['applied'] and outcome['dice_detail']['pool_remaining'] == 9, outcome
    assert await post(client, url, headers, 'move', move) == response
    for entity in (session, defender, mover, combat):
        await db_session.refresh(entity)
    assert 'unconscious' in (defender.conditions or [])
    assert 'unconscious' not in (mover.conditions or [])
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 1}
    assert combat.turn_states['target']['reaction_used']
    assert not combat.turn_states['target'].get('ready_action')
