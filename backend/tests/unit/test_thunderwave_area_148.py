"""Thunderwave saved cast/plan contracts; no cube geometry mocked as acceptance."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException


def thunderwave_spell():
    return {'name': '雷鸣波', 'name_en': 'Thunderwave', 'level': 1,
        'type': 'damage', 'aoe': True, 'save': 'con', 'half_on_save': True,
        'damage_type': 'thunder', 'damage_dice': '2d8', 'upcast_dice': '1d8'}


def plan(**changes):
    return {'version': 3, 'kind': 'thunderwave', 'center': {'x': 4, 'y': 5},
        'direction': {'x': 1, 'y': 0}, 'face_offset_ft': 0,
        'include_origin': False, 'creature_ids': ['victim'], 'inorganic_ids': [],
        'objects': [], 'push_origins': {'victim': {'x': 5, 'y': 5}}, **changes}


def test_thunderwave_original_level_dc_and_shared_typed_upcast(monkeypatch):
    from services import combat_area_cast_service as service, dnd_rules
    from services.combat_spell_resolution_service import build_spell_resolution_context
    derived = {'spell_save_dc': 15, 'spell_attack_bonus': 7, 'spell_mod': 4}
    snapshot = {'version': 1, 'spell': thunderwave_spell(), 'spell_level': 3,
        'derived': derived, 'spell_context': build_spell_resolution_context(derived)}
    saved = service.require_area_cast(snapshot)
    snapshot['spell'].update(damage_dice='99d20', damage_type='fire')
    snapshot['derived']['spell_save_dc'] = 99
    mocked = Mock(side_effect=lambda notation: {'notation': notation,
        'total': 9 if notation == '2d8' else 4, 'rolls': [4, 5] if notation == '2d8' else [4]})
    monkeypatch.setattr(dnd_rules, 'roll_dice', mocked)
    raw, dice = service.resolve_area_damage(saved)
    assert raw == 17 and saved['spell_context']['spell_save_dc'] == 15
    assert [call.args[0] for call in mocked.call_args_list] == ['2d8', '1d8', '1d8']
    assert dice['damage_components'] == [{'damage': 17, 'damage_type': 'thunder', 'magical': True}]
    assert service.is_thunderwave(saved['spell']) and service.is_supported_area_spell(saved['spell'])


@pytest.mark.parametrize('change', [
    {'version': 1}, {'kind': 'shatter'}, {'push_origins': {}},
    {'push_origins': {'victim': {'x': True, 'y': 5}}}, {'face_offset_ft': float('nan')},
    {'include_origin': 1}, {'inorganic_ids': ['victim']},
])
def test_thunderwave_requires_original_version3_push_facts(change):
    from services.combat_area_spell_service import require_area_plan
    original = plan()
    assert require_area_plan({'area_plan': original}) == original
    with pytest.raises(HTTPException) as error:
        require_area_plan({'area_plan': {**original, **change}})
    assert error.value.status_code == 409


@pytest.mark.parametrize('objects', [[], [{'id': 'crate'}]])
async def test_empty_or_object_only_thunderwave_has_no_damage_roll_or_words(monkeypatch, objects):
    from services import combat_area_spell_service as area, combat_area_cutting_words_service as words
    pending = {'id': 'cast', 'spell_name': '雷鸣波',
        'area_plan': plan(creature_ids=[], push_origins={}, objects=objects)}
    shared = AsyncMock(side_effect=AssertionError('No creature damage event'))
    monkeypatch.setattr(words, 'advance_area_shared_damage', shared)
    roll = Mock(side_effect=AssertionError('No creature means no damage roll'))
    moved = [{'id': 'crate', 'effect': 'forced_movement', 'public_visible': True,
        'from': {'x': 5, 'y': 5}, 'to': {'x': 7, 'y': 5}, 'distance_ft': 10}] if objects else []
    displacement = AsyncMock(return_value=moved)
    sound = AsyncMock(return_value={'effect': 'thunderous_boom', 'range_ft': 300,
        'origin': {'x': 4, 'y': 5}, 'hidden_revealed': False})
    arguments = dict(pending=pending, caster=SimpleNamespace(id='caster'),
        cast_state={'origin': {'source': 'component'}},
        session=SimpleNamespace(id='s', game_state={'enemies': []}), combat=SimpleNamespace(id='c'),
        session_id='s', caster_id='caster', enemies=[], target_ids=[],
        spell_name='雷鸣波', spell_level=1, spell_mod=4, spell=thunderwave_spell(),
        resolved_saves={}, resolve_damage=roll, displacement_hook=displacement, sound_hook=sound)
    first = await area.apply_area_targets(None, **arguments)
    second = await area.apply_area_targets(None, **arguments)
    assert first.result_damage == second.result_damage == 0
    assert first.dice_detail['object_results'] == second.dice_detail['object_results']
    assert 'base_roll' not in first.dice_detail and 'cutting_words_choices' not in first.dice_detail
    assert all('damage' not in row for row in first.dice_detail['object_results'])
    assert first.dice_detail['mechanical_summary'] == '区域雷鸣波已结算，产生300尺内可闻的雷鸣声。'
    assert first.dice_detail['sound_effect']['range_ft'] == 300
    roll.assert_not_called()
    shared.assert_not_called()
    displacement.assert_awaited_once()
    sound.assert_awaited_once()


@pytest.mark.parametrize('target,grid,extra,expected,reason', [
    ({'x': 5, 'y': 5}, {}, {}, {'x': 7, 'y': 5}, None),
    ({'x': 5, 'y': 6}, {}, {}, {'x': 7, 'y': 8}, None),
    ({'x': 5, 'y': 5}, {'6_5': 'wall'}, {}, {'x': 5, 'y': 5}, 'obstacle'),
    ({'x': 5, 'y': 5}, {}, {'other': {'x': 6, 'y': 5}}, {'x': 5, 'y': 5}, 'occupied'),
    ({'x': 4, 'y': 5}, {}, {}, {'x': 4, 'y': 5}, 'no_direction'),
])
def test_thunderwave_uses_original_center_and_existing_grid_push_policy(target, grid, extra, expected, reason):
    from services.combat_area_push_service import plan_area_push
    combat = SimpleNamespace(grid_data=grid, entity_positions={
        'caster': {'x': 19, 'y': 11}, 'victim': target, **extra})
    result = plan_area_push(combat, source_position={'x': 4, 'y': 5},
        target_id='victim', target_origin=target)
    assert result['from'] == target and result['to'] == expected
    assert result['blocked_by'] == reason and result['requested_distance_ft'] == 10
    assert result['distance_ft'] == len(result['path']) * 5


@pytest.mark.parametrize('success,expected', [(False, 7), (True, 3)])
async def test_thunderwave_saved_con_and_shared_max_words_keep_thunder(monkeypatch, success, expected):
    from services import combat_core_spell_service
    from services.combat_area_spell_service import refresh_area_checkpoint
    monkeypatch.setattr(combat_core_spell_service, 'resolve_target', AsyncMock(return_value={'id': 'victim', 'hp_current': 100}))
    sequence = {'shared_damage': {'raw': 12, 'dice': {'base_roll': {'total': 12}}},
        'checkpoints': {}, 'cutting_words': {'choices': [{'roll': 5}, {'roll': 2}]}}
    save = {'d20': 10, 'total': 10, 'dc': 15, 'success': success}
    checkpoint = {}
    await refresh_area_checkpoint(None, sequence, checkpoint, 'victim', {
        'enemies': [], 'spell_name': '雷鸣波', 'spell': thunderwave_spell(), 'resolved_saves': {'victim': save}})
    assert sequence['shared_damage']['reduction'] == 5
    assert checkpoint['save_ability'] == 'con' and checkpoint['save_damage']['damage'] == expected
    assert checkpoint['components'][0]['damage_type'] == 'thunder'
    assert checkpoint['save_result'] == save
