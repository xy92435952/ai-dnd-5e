"""Live aim choices for two paid Slow-delayed area spells."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import GameLog

from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_fire_bolt_145 import spy_dice
from tests.integration.test_slow_ai_spell_delay import post, turn
from tests.integration.test_slow_turn_budget_380 import slowed_fighter  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(('handoff', 'kind'), [
    (False, 'offset-reset'), (True, 'offset-add'), (False, 'ice'), (True, 'ice'),
    (True, 'burning_hands'), (True, 'lightning_bolt'),
])
async def test_slow_area_accepts_a_live_geometry_change_without_repaying(
        client, db_session, slowed_fighter, combat_server_dice, monkeypatch, handoff, kind):
    session, caster, combat, headers, url, _ = slowed_fighter
    ice = kind == 'ice'
    reset = kind == 'offset-reset'
    thunderwave = kind.startswith('offset-')
    shape = 'thunderwave' if thunderwave else 'ice_storm' if ice else kind
    spell, level, slot, damage = {
        'ice_storm': ('Ice Storm', 4, '4th', 18),
        'thunderwave': ('Thunderwave', 1, '1st', 6),
        'burning_hands': ('Burning Hands', 1, '1st', 9),
        'lightning_bolt': ('Lightning Bolt', 3, '3rd', 24),
    }[shape]
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 7
    caster.derived = calc_derived('Wizard', 7, caster.ability_scores)
    caster.hp_current = 50
    caster.known_spells = caster.prepared_spells = [spell]
    caster.spell_slots = {slot: 2}
    caster.equipment = {'gear': ['Component Pouch']}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'],
        {'id': 'new-target', 'name': 'New target', 'hp_current': 100,
         'derived': {'hp_max': 100, 'ac': 10, 'saving_throws': {'con': 0, 'dex': 0}}}]}
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, 'target': {'x': 8, 'y': 5},
        'new-target': {'x': 18, 'y': 11}}
    await db_session.commit()
    center = '8_5_40' if ice else '8_5'
    declarations = {'aoe_center': center}
    if not ice:
        declarations['area_include_origin'] = reset
    if thunderwave:
        declarations['area_face_offset_ft'] = 5 if reset else 0
    ai = AsyncMock(return_value={'action_type': 'spell', 'action_name': spell, 'spell_level': level,
        'target_id': 'target', '_planned': True, **declarations})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', ai)
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    control = f'/game/sessions/{session.id}/characters/{caster.id}'
    combat_server_dice(d20=[11, 20], damage=[3])
    if handoff:
        await post(client, control, headers, 'controller', {'kind': 'ai', 'policy': 'automatic'})
        route, declaration = 'ai-turn', turn(combat)
    else:
        proposal = await post(client, url, headers, 'spell-roll', {**turn(combat), 'request_id': str(uuid4()),
            'caster_id': caster.id, 'spell_name': spell, 'spell_level': level, **declarations})
        route, declaration = 'spell-confirm', {'pending_spell_id': proposal['pending_spell_id']}
    paid = await post(client, url, headers, route, declaration)
    assert (paid.get('dice_detail') or paid['spell_result']['dice'])['slow_spell_delayed']
    if handoff:
        await post(client, control, headers, 'controller', {'kind': 'human'})
    else:
        await db_session.refresh(combat)
        await post(client, url, headers, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
    ai.return_value = {'action_type': 'end_turn', '_planned': True}
    await db_session.refresh(combat)
    await post(client, url, headers, 'ai-turn', turn(combat))
    await db_session.refresh(combat)
    if ice:
        combat.entity_positions = {**combat.entity_positions, 'new-target': {'x': 14, 'y': 8, 'z': 40}}
    else:
        combat.entity_positions = {caster.id: {'x': 6, 'y': 6}, 'target': {'x': 8, 'y': 5},
            'new-target': {'x': 4, 'y': (7 if reset else 4) if thunderwave else 6}}
    await db_session.commit()
    board = (await client.get(url, headers=headers)).json()
    choice, = board['turn_states'][caster.id]['slow_spell_completions']
    original_aim = ({'kind': shape, 'origin_height': 40} if ice else
        {'kind': shape, 'direction': '1_0', 'include_origin': reset})
    if thunderwave:
        original_aim['face_offset_ft'] = 5 if reset else 0
    confirmation = {'pending_spell_id': choice['pending_spell_id']}
    invalid = ({'completion_aoe_center': '14_8_15'} if ice else
        {'completion_aoe_center': '4_6', 'completion_aoe_direction': '-1_0'})
    combat_server_dice(d20=[1, 1], damage=[3])
    rolls = spy_dice(monkeypatch)
    response = await client.post(url+'/spell-confirm', headers=headers, json={**confirmation, **invalid})
    assert response.status_code == 400, response.text
    assert choice.get('area_selection') == original_aim
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    assert not get_turn_state(combat, caster.id)['action_used'] and caster.spell_slots == {slot: 1}
    assert rolls.call_count == 0
    if ice:
        confirmation['completion_aoe_center'] = '14_8'
    else:
        confirmation.update(completion_aoe_direction='-1_0', completion_area_include_origin=not reset)
        if thunderwave:
            confirmation['completion_area_face_offset_ft'] = 0 if reset else 5
    done = await post(client, url, headers, 'spell-confirm', confirmation)
    dice = done['dice_detail']
    target_ids = {row['target_id'] for row in done['target_results']}
    assert target_ids == ({'new-target'} if ice or reset else {caster.id, 'new-target'})
    if ice:
        assert dice['area_origin'] == {'x': 14, 'y': 8, 'z': 0}
    elif thunderwave:
        moved = next(row['forced_movement'] for row in done['target_results'] if row['target_id'] == 'new-target')
        assert moved['to']['x'] < 4
        await db_session.refresh(combat)
        assert combat.entity_positions[caster.id] == {'x': 6, 'y': 6}
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert caster.hp_current == (50 if ice or reset else 50 - damage)
    assert caster.spell_slots == {slot: 1}
    assert [enemy['hp_current'] for enemy in session.game_state['enemies']] == [100, 100 - damage]
    before = deepcopy(session.game_state)
    count = rolls.call_count
    assert await post(client, url, headers, 'spell-confirm', confirmation) == done
    assert await post(client, url, headers, route, declaration) == paid
    different = dict(confirmation)
    if ice:
        different['completion_aoe_center'] = '14_8_40'
    else:
        different['completion_area_include_origin'] = reset
    collision = await client.post(url+'/spell-confirm', headers=headers, json=different)
    assert collision.status_code == 409
    await db_session.refresh(session)
    assert before == session.game_state and rolls.call_count == count



@pytest.mark.parametrize('handoff', [False, True])
async def test_delayed_slow_cube_changes_face_height_and_origin_permission(
        client, db_session, slowed_fighter, combat_server_dice, monkeypatch, handoff):
    session, caster, combat, headers, url, _ = slowed_fighter
    caster.char_class, caster.subclass = 'Wizard', None
    caster.derived = calc_derived('Wizard', caster.level, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Slow']
    caster.spell_slots = {'3rd': 2}
    caster.equipment = {'gear': ['Component Pouch']}
    added = [
        {'id': identity, 'name': identity, 'hp_current': 100, 'ability_scores': {'wis': 10},
         'derived': {'hp_max': 100, 'ac': 10}}
        for identity in ('elevated', 'at-origin', 'below')
    ]
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], *added]}
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, 'target': {'x': 8, 'y': 5},
        'elevated': {'x': 18, 'y': 10}, 'at-origin': {'x': 19, 'y': 10}, 'below': {'x': 12, 'y': 5}}
    await db_session.commit()
    aim = {'aoe_center': '9_5_0:east', 'area_include_origin': handoff}
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': 'Slow',
        'spell_level': 3, 'target_id': 'target', '_planned': True, **aim})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decision)
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    control = f'/game/sessions/{session.id}/characters/{caster.id}'
    combat_server_dice(d20=[11, 20])
    if handoff:
        await post(client, control, headers, 'controller', {'kind': 'ai', 'policy': 'automatic'})
        route, declaration = 'ai-turn', turn(combat)
    else:
        proposed = await post(client, url, headers, 'spell-roll', {**turn(combat), 'request_id': str(uuid4()),
            'caster_id': caster.id, 'spell_name': 'Slow', 'spell_level': 3, 'target_ids': ['target'], **aim})
        route, declaration = 'spell-confirm', {'pending_spell_id': proposed['pending_spell_id']}
    paid = await post(client, url, headers, route, declaration)
    assert (paid.get('dice_detail') or paid['spell_result']['dice'])['slow_spell_delayed']
    if handoff:
        await post(client, control, headers, 'controller', {'kind': 'human'})
    else:
        await db_session.refresh(combat)
        await post(client, url, headers, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
    decision.return_value = {'action_type': 'end_turn', '_planned': True}
    await db_session.refresh(combat)
    await post(client, url, headers, 'ai-turn', turn(combat))
    await db_session.refresh(combat)
    combat.entity_positions = {**combat.entity_positions, 'elevated': {'x': 11, 'y': 5, 'z': 30},
        'at-origin': {'x': 9, 'y': 5, 'z': 30}}
    await db_session.commit()
    board = (await client.get(url, headers=headers)).json()
    choice, = board['turn_states'][caster.id]['slow_spell_completions']
    assert choice['aoe_center'] == '9_5_0:east'
    assert choice['slow_selection'] == {'targets': ['target'], 'include_origin': handoff}
    command = {'pending_spell_id': choice['pending_spell_id'],
        'completion_aoe_center': '9_5_30:west', 'completion_area_include_origin': not handoff}
    combat_server_dice(d20=[1, 1])
    probes = [
        ({'completion_aoe_center': '9_5_126:west', 'completion_target_ids': ['elevated']}, '120尺'),
        ({'completion_aoe_center': '9_5_30:side', 'completion_target_ids': ['elevated']}, '出发面'),
        ({'completion_target_ids': ['below']}, '立方范围内'),
        ({'completion_area_include_origin': False, 'completion_target_ids': ['at-origin']}, '立方范围内'),
    ]
    before = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    for changes, error in probes:
        refused = await client.post(url+'/spell-confirm', headers=headers, json={**command, **changes})
        assert refused.status_code == 400 and error in refused.json()['detail']
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    assert not get_turn_state(combat, caster.id)['action_used'] and caster.spell_slots == {'3rd': 1}
    assert len((await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()) == len(before)
    targets = ['elevated'] if handoff else ['elevated', 'at-origin']
    command['completion_target_ids'] = targets
    done = await post(client, url, headers, 'spell-confirm', command)
    assert [row['target_id'] for row in done['target_results']] == targets
    assert done['turn_state']['action_used']
    assert all(row['save']['ability'] == 'wis' and not row['save']['success'] for row in done['target_results'])
    await db_session.refresh(session)
    await db_session.refresh(caster)
    slowed = {actor['id'] for actor in session.game_state['enemies'] if 'slowed' in actor.get('conditions', [])}
    assert slowed == set(targets) and caster.spell_slots == {'3rd': 1}
    state = deepcopy(session.game_state)
    assert await post(client, url, headers, 'spell-confirm', command) == done
    assert await post(client, url, headers, route, declaration) == paid
    conflict = await client.post(url+'/spell-confirm', headers=headers,
        json={**command, 'completion_area_include_origin': handoff})
    assert conflict.status_code == 409
    await db_session.refresh(session)
    assert session.game_state == state



@pytest.mark.parametrize(('handoff', 'level', 'slot', 'radius'), [
    (False, 4, '4th', 10), (True, 5, '5th', 15),
])
async def test_delayed_confusion_rebuilds_sphere_at_requested_height(
        client, db_session, slowed_fighter, combat_server_dice, monkeypatch, handoff, level, slot, radius):
    session, caster, combat, headers, url, _ = slowed_fighter
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 9
    caster.derived = calc_derived('Wizard', 9, caster.ability_scores)
    save_dc = caster.derived['spell_save_dc']
    caster.known_spells = caster.prepared_spells = ['Confusion']
    caster.spell_slots = {slot: 2}
    caster.equipment = {'gear': ['Component Pouch']}
    positions = {
        'high': {'x': 7, 'y': 5, 'z': 25},
        'upcast-only': {'x': 7, 'y': 5, 'z': 30},
        'outside': {'x': 7, 'y': 5, 'z': 31},
        'behind-wall': {'x': 9, 'y': 5, 'z': 15},
    }
    added = [{'id': identity, 'name': identity, 'hp_current': 100, 'ability_scores': {'wis': 10},
        'derived': {'hp_max': 100, 'ac': 10}} for identity in positions]
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], *added]}
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, 'target': {'x': 8, 'y': 5}}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': 'Confusion',
        'spell_level': level, 'aoe_center': '8_5', 'target_id': 'target', '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decision)
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    control = f'/game/sessions/{session.id}/characters/{caster.id}'
    combat_server_dice(d20=[11, 20])
    if handoff:
        await post(client, control, headers, 'controller', {'kind': 'ai', 'policy': 'automatic'})
        route, declaration = 'ai-turn', turn(combat)
    else:
        proposed = await post(client, url, headers, 'spell-roll', {**turn(combat), 'request_id': str(uuid4()),
            'caster_id': caster.id, 'spell_name': 'Confusion', 'spell_level': level, 'aoe_center': '8_5'})
        route, declaration = 'spell-confirm', {'pending_spell_id': proposed['pending_spell_id']}
    paid = await post(client, url, headers, route, declaration)
    assert (paid.get('dice_detail') or paid['spell_result']['dice'])['slow_spell_delayed']
    if handoff:
        await post(client, control, headers, 'controller', {'kind': 'human'})
    else:
        await db_session.refresh(combat)
        await post(client, url, headers, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
    decision.return_value = {'action_type': 'end_turn', '_planned': True}
    await db_session.refresh(combat)
    await post(client, url, headers, 'ai-turn', turn(combat))
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 12, 'y': 9}, **positions}
    combat.grid_data = {'8_5': 'wall'}
    caster.derived = {**caster.derived, 'spell_save_dc': 99}
    await db_session.commit()
    board = (await client.get(url, headers=headers)).json()
    choice, = board['turn_states'][caster.id]['slow_spell_completions']
    assert choice['aoe_center'] == '8_5'
    assert choice.get('area_selection') == {'kind': 'confusion', 'origin_height': 0, 'spell_level': level}
    command = {'pending_spell_id': choice['pending_spell_id']}
    combat_server_dice(d20=[1, 1])
    rolls = spy_dice(monkeypatch)
    invalid = await client.post(url+'/spell-confirm', headers=headers,
        json={**command, 'completion_aoe_center': '9_5_91'})
    assert invalid.status_code == 400 and '90尺' in invalid.json()['detail']
    await db_session.refresh(combat)
    assert not get_turn_state(combat, caster.id)['action_used'] and rolls.call_count == 0
    command['completion_aoe_center'] = '9_5_15'
    done = await post(client, url, headers, 'spell-confirm', command)
    targets = ['high', 'upcast-only'] if radius == 15 else ['high']
    assert [row['target_id'] for row in done['target_results']] == targets
    assert [(row['save']['ability'], row['save']['dc'], row['save']['success']) for row in done['target_results']] == [
        ('wis', save_dc, False) for _ in targets]
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert caster.spell_slots == {slot: 1} and caster.concentration == '混乱术'
    assert [enemy['id'] for enemy in session.game_state['enemies'] if 'confused' in enemy.get('conditions', [])] == targets
    count, state = rolls.call_count, deepcopy(session.game_state)
    assert await post(client, url, headers, 'spell-confirm', command) == done
    assert await post(client, url, headers, route, declaration) == paid
    different = await client.post(url+'/spell-confirm', headers=headers,
        json={**command, 'completion_aoe_center': '9_5_16'})
    assert different.status_code == 409
    await db_session.refresh(session)
    assert rolls.call_count == count and session.game_state == state


@pytest.mark.parametrize('handoff', [False, True])
async def test_delayed_sleep_uses_paid_ring_and_public_height_without_target_overrides(
        client, db_session, slowed_fighter, combat_server_dice, monkeypatch, handoff):
    session, caster, combat, headers, url, _ = slowed_fighter
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 9
    caster.derived = calc_derived('Wizard', 9, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Sleep']
    caster.spell_slots = {'4th': 2}
    caster.equipment = {'gear': ['Component Pouch']}
    caster.hp_current = 50
    enemies = deepcopy(session.game_state['enemies'])
    enemies += [{'id': name, 'name': name, 'hp_current': 30, 'derived': {'hp_max': 30}}
        for name in ('edge', 'above', 'behind')]
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {caster.id:{'x': 5, 'y': 5}, 'target':{'x': 8, 'y': 5}}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': 'Sleep',
        'spell_level': 4, 'aoe_center': '8_5_5', 'target_id': 'target', '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decision)
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    control = f'/game/sessions/{session.id}/characters/{caster.id}'
    combat_server_dice(d20=[11, 20], damage=[3])
    if handoff:
        await post(client, control, headers, 'controller', {'kind': 'ai', 'policy': 'automatic'})
        route, declaration = 'ai-turn', turn(combat)
    else:
        proposed = await post(client, url, headers, 'spell-roll', {**turn(combat), 'request_id': str(uuid4()),
            'caster_id': caster.id, 'spell_name': 'Sleep', 'spell_level': 4, 'aoe_center': '8_5_5'})
        route, declaration = 'spell-confirm', {'pending_spell_id': proposed['pending_spell_id']}
    paid = await post(client, url, headers, route, declaration)
    assert (paid.get('dice_detail') or paid['spell_result']['dice'])['slow_spell_delayed']
    if handoff:
        await post(client, control, headers, 'controller', {'kind': 'human'})
    else:
        await db_session.refresh(combat)
        await post(client, url, headers, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
    decision.return_value = {'action_type': 'end_turn', '_planned': True}
    await db_session.refresh(combat)
    await post(client, url, headers, 'ai-turn', turn(combat))
    await db_session.refresh(combat)
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, 'target': {'x': 12, 'y': 9},
        'edge': {'x': 7, 'y': 5, 'z': 30}, 'above': {'x': 7, 'y': 5, 'z': 31},
        'behind': {'x': 9, 'y': 5, 'z': 10}}
    combat.grid_data = {'8_5': 'wall'}
    await db_session.commit()
    board = (await client.get(url, headers=headers)).json()
    [held] = board['turn_states'][caster.id]['slow_spell_completions']
    assert held['aoe_center'] == '8_5_5'
    assert held.get('area_selection') == {'kind': 'sleep', 'origin_height': 5, 'spell_level': 4}
    assert not held.get('target_ids')
    command = {'pending_spell_id': held['pending_spell_id'], 'completion_aoe_center': '9_5_10'}
    rolls = spy_dice(monkeypatch)
    for changed in ({'completion_aoe_center': '9_5_91'}, {'completion_target_ids': ['behind']}):
        invalid = await client.post(url+'/spell-confirm', headers=headers, json={**command, **changed})
        assert invalid.status_code == 400, invalid.text
    await db_session.refresh(combat)
    assert not get_turn_state(combat, caster.id)['action_used'] and rolls.call_count == 0
    done = await post(client, url, headers, 'spell-confirm', command)
    dice = done.get('dice_detail') or done['spell_result']['dice']
    assert dice['sleep_pool'] == 33 and dice['pool_remaining'] == 3
    assert await post(client, url, headers, 'spell-confirm', command) == done
    assert await post(client, url, headers, route, declaration) == paid
    assert [draw.args for draw in rolls.call_args_list] == [(1, 8)] * 11
    for obj in (session, caster, combat):
        await db_session.refresh(obj)
    assert caster.spell_slots == {'4th': 1} and get_turn_state(combat, caster.id)['action_used']
    assert {actor['id'] for actor in session.game_state['enemies']
        if 'unconscious' in actor.get('conditions', [])} == {'edge'}
