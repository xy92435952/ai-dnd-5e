"""Fireball's saved executor facts; explicit plans do not verify propagation."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException


def fireball_spell():
    return {'name': '火球术', 'name_en': 'Fireball', 'level': 3,
        'type': 'damage', 'aoe': True, 'save': 'dex', 'half_on_save': True,
        'damage_type': 'fire', 'damage_dice': '8d6', 'upcast_dice': '1d6'}


def plan(**changes):
    value = {'version': 4, 'kind': 'fireball', 'center': {'x': 8, 'y': 5},
        'creature_ids': ['victim'], 'inorganic_ids': [], 'objects': [], **changes}
    value.setdefault('save_cover', {key: None for key in value['creature_ids']})
    return value


def snapshot(level=3):
    from services.combat_spell_resolution_service import build_spell_resolution_context
    derived = {'spell_save_dc': 15, 'spell_attack_bonus': 7, 'spell_mod': 4}
    return {'version': 1, 'spell': fireball_spell(), 'spell_level': level,
        'derived': derived, 'spell_context': build_spell_resolution_context(derived)}


@pytest.mark.parametrize('level,expected,count', [(3, 24, 8), (5, 30, 10)])
def test_fireball_retains_original_level_dice_dc_and_typed_fire(monkeypatch, level, expected, count):
    from services import combat_area_cast_service as service, dnd_rules
    original = snapshot(level)
    saved = service.require_area_cast(original)
    original['spell'].update(damage_dice='99d20', damage_type='cold')
    original['derived']['spell_save_dc'] = 99
    dice = Mock(side_effect=lambda notation: {'notation': notation,
        'total': 24 if notation == '8d6' else 3,
        'rolls': [3] * (8 if notation == '8d6' else 1)})
    monkeypatch.setattr(dnd_rules, 'roll_dice', dice)
    raw, result = service.resolve_area_damage(saved)
    assert raw == expected and saved['spell_context']['spell_save_dc'] == 15
    assert [call.args[0] for call in dice.call_args_list] == ['8d6'] + ['1d6'] * (level - 3)
    assert sum(len(row['rolls']) for row in [result['base_roll'], *result['extra_rolls']]) == count
    assert result['damage_components'] == [{'damage': expected, 'damage_type': 'fire', 'magical': True}]
    assert service.is_fireball(saved['spell'])


@pytest.mark.parametrize('change', [
    {'version': 1}, {'kind': 'shatter'}, {'inorganic_ids': ['victim']},
    {'save_cover': {}}, {'save_cover': {'victim': {'bonus': True}}},
    {'center': {'x': 20, 'y': 5}}, {'center': {'x': 8, 'y': False}},
])
def test_fireball_paid_plan_requires_original_burst_and_each_save_cover(change):
    from services.combat_area_spell_service import require_area_plan
    original = plan(save_cover={'victim': {'bonus': 5, 'source': 'original_propagation'}})
    assert require_area_plan({'area_plan': original}) == original
    with pytest.raises(HTTPException) as error:
        require_area_plan({'area_plan': {**original, **change}})
    assert error.value.status_code == 409


@pytest.mark.parametrize('change', [{'spell_level': 2},
    {'spell': {**fireball_spell(), 'damage_type': 'thunder'}},
    {'spell': {**fireball_spell(), 'save': 'con'}}])
def test_fireball_rejects_mismatched_original_cast_without_live_repair(change):
    from services.combat_area_cast_service import require_area_cast
    with pytest.raises(HTTPException) as error:
        require_area_cast({**snapshot(), **change})
    assert error.value.status_code == 409


@pytest.mark.parametrize('objects', [[], [{'id': 'crate'}, {'id': 'secret'}]])
async def test_fireball_without_creatures_has_only_saved_ignition_no_damage_or_words(monkeypatch, objects):
    from services import combat_area_spell_service as area, combat_area_cutting_words_service as words
    from services import combat_fireball_object_service as object_service
    pending = {'id': 'fireball-cast', 'spell_name': '火球术',
        'area_plan': plan(creature_ids=[], objects=objects)}
    shared = AsyncMock(side_effect=AssertionError('Ignition is not a damage event'))
    monkeypatch.setattr(words, 'advance_area_shared_damage', shared)
    roll = Mock(side_effect=AssertionError('No creature damage roll'))
    rows = ([{'id': 'crate', 'effect': 'ignition', 'public_visible': True,
        'hp_before': 30, 'hp_current': 30, 'hp_max': 30, 'burning': True, 'ignited': True},
        {'id': 'secret', 'name': 'Private object', 'effect': 'ignition', 'public_visible': False,
         'burning': True}] if objects else [])
    ignition = Mock(side_effect=lambda _session, _combat, saved, **_: next(
        deepcopy(row) for row in rows if row['id'] == saved['id']))
    monkeypatch.setattr(object_service, 'apply_fireball_ignition', ignition)
    arguments = dict(pending=pending, caster=SimpleNamespace(id='caster'),
        cast_state={'origin': {'source': 'component'}},
        session=SimpleNamespace(id='s', game_state={'enemies': []}), combat=SimpleNamespace(id='c'),
        session_id='s', caster_id='caster', enemies=[], target_ids=[],
        spell_name='火球术', spell_level=3, spell_mod=4, spell=fireball_spell(),
        resolved_saves={}, resolve_damage=roll)
    first = await area.apply_area_targets(None, **arguments)
    second = await area.apply_area_targets(None, **arguments)
    assert first.result_damage == second.result_damage == 0
    assert first.dice_detail == second.dice_detail
    assert first.dice_detail['area_center'] == {'x': 8, 'y': 5}
    assert first.dice_detail['target_results'] == []
    assert first.dice_detail['object_results'] == ([{k: v for k, v in rows[0].items()
        if k != 'public_visible'}] if objects else [])
    assert not {'base_roll', 'damage_components', 'cutting_words_choices'} & first.dice_detail.keys()
    assert 'secret' not in repr(first.dice_detail)
    assert all('damage' not in row for row in first.dice_detail['object_results'])
    roll.assert_not_called()
    shared.assert_not_called()
    assert ignition.call_count == len(objects)
    assert [call.args[2] for call in ignition.call_args_list] == objects
    assert all(call.kwargs['application_id'] == f"area:{pending['area_sequence']['event_id']}:{call.args[2]['id']}"
        for call in ignition.call_args_list)


async def test_fireball_cannot_use_a_shatter_object_damage_plan():
    from services.combat_area_spell_service import apply_area_targets
    roll = Mock(return_value=(24, {'base_roll': {'total': 24}}))
    with pytest.raises(HTTPException) as error:
        await apply_area_targets(None, pending={'area_plan': plan(version=1, kind='shatter', creature_ids=[])},
            cast_state={'origin': {'source': 'component'}}, caster=SimpleNamespace(id='caster'),
            session=SimpleNamespace(game_state={'enemies': []}), combat=SimpleNamespace(id='c'),
            enemies=[], spell=fireball_spell(), target_ids=[], resolved_saves={},
            spell_name='火球术', spell_level=3, spell_mod=4, resolve_damage=roll,
            shared_damage_hook=AsyncMock(), apply_objects_hook=AsyncMock(return_value=[]))
    assert error.value.status_code == 409
    roll.assert_not_called()


@pytest.mark.parametrize('success,expected', [(False, 19), (True, 9)])
async def test_fireball_original_dex_and_max_words_keep_saved_cover_and_fire(monkeypatch, success, expected):
    from services import combat_core_spell_service
    from services.combat_area_spell_service import refresh_area_checkpoint
    monkeypatch.setattr(combat_core_spell_service, 'resolve_target', AsyncMock(return_value={
        'id': 'victim', 'hp_current': 100}))
    sequence = {'shared_damage': {'raw': 24, 'dice': {'base_roll': {'notation': '8d6', 'total': 24}}},
        'checkpoints': {}, 'cutting_words': {'choices': [{'roll': 5}, {'roll': 2}]}}
    save = {'d20': 10, 'total': 15, 'dc': 15, 'cover_bonus': 5, 'success': success}
    checkpoint = {}
    await refresh_area_checkpoint(None, sequence, checkpoint, 'victim', {
        'enemies': [], 'spell_name': '火球术', 'spell': fireball_spell(), 'resolved_saves': {'victim': save}})
    assert sequence['shared_damage']['reduction'] == 5
    assert checkpoint['save_ability'] == 'dex' and checkpoint['save_damage']['damage'] == expected
    assert checkpoint['components'][0]['damage_type'] == 'fire'
    assert checkpoint['save_result'] == save
