"""Lightning Bolt saved area mechanics; explicit plans do not prove line geometry."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException


def lightning_spell():
    return {'name': '闪电箭', 'name_en': 'Lightning Bolt', 'level': 3,
        'type': 'damage', 'aoe': True, 'save': 'dex', 'half_on_save': True,
        'damage_type': 'lightning', 'damage_dice': '8d6', 'upcast_dice': '1d6'}


def plan(**changes):
    value = {'version': 5, 'kind': 'lightning_bolt', 'center': {'x': 3, 'y': 4},
        'direction': {'x': 1, 'y': 0}, 'include_origin': False,
        'creature_ids': [], 'inorganic_ids': [], 'objects': [], **changes}
    value.setdefault('save_cover', {key: None for key in value['creature_ids']})
    return value


def snapshot(**changes):
    from services.combat_spell_resolution_service import build_spell_resolution_context
    derived = {'spell_save_dc': 15, 'spell_attack_bonus': 7, 'spell_mod': 4}
    return {'version': 1, 'spell': lightning_spell(), 'spell_level': 5, 'derived': derived,
        'spell_context': build_spell_resolution_context(derived), **changes}


def test_lightning_saved_upcast_preserves_dex_dc_and_typed_shared_roll(monkeypatch):
    from services import combat_area_cast_service as service, dnd_rules
    original = snapshot()
    saved = service.require_area_cast(original)
    original['spell'].update(damage_dice='99d20', damage_type='fire')
    original['derived']['spell_save_dc'] = 99
    mocked = Mock(side_effect=lambda notation: {'notation': notation,
        'total': 24 if notation == '8d6' else 4, 'rolls': [3]*8 if notation == '8d6' else [4]})
    monkeypatch.setattr(dnd_rules, 'roll_dice', mocked)
    raw, dice = service.resolve_area_damage(saved)
    assert raw == 32 and saved['spell_context']['spell_save_dc'] == 15
    assert [call.args[0] for call in mocked.call_args_list] == ['8d6', '1d6', '1d6']
    assert dice['damage_components'] == [{'damage': 32, 'damage_type': 'lightning', 'magical': True}]
    assert service.is_lightning_bolt(saved['spell'])


@pytest.mark.parametrize('change', [
    {'spell_level': 2}, {'spell': {**lightning_spell(), 'damage_type': 'thunder'}},
    {'spell': {**lightning_spell(), 'save': 'con'}},
    {'spell': {**lightning_spell(), 'damage_dice': '3d6'}},
])
def test_lightning_cast_rejects_mismatched_original_facts(change):
    from services.combat_area_cast_service import require_area_cast
    require_area_cast(snapshot())
    with pytest.raises(HTTPException) as error:
        require_area_cast(snapshot(**change))
    assert error.value.status_code == 409


@pytest.mark.parametrize('change', [
    {'direction': {'x': 0, 'y': 0}}, {'include_origin': 1}, {'inorganic_ids': ['victim']},
    {'version': 1}, {'save_cover': {}}, {'center': {'x': 20, 'y': 4}},
])
def test_lightning_plan_requires_saved_direction_origin_and_all_cover(change):
    from services.combat_area_spell_service import require_area_plan
    original = plan(creature_ids=['victim'])
    assert require_area_plan({'area_plan': original}) == original
    with pytest.raises(HTTPException) as error:
        require_area_plan({'area_plan': {**original, **change}})
    assert error.value.status_code == 409


@pytest.mark.parametrize('objects', [[], [{'id': 'crate'}]])
async def test_lightning_empty_or_ignition_only_never_rolls_damage_words_or_sound(monkeypatch, objects):
    from services import combat_area_spell_service as area, combat_area_cutting_words_service as words
    pending = {'id': 'cast', 'spell_name': '闪电箭', 'area_plan': plan(objects=objects)}
    shared = AsyncMock(side_effect=AssertionError('Ignition is not a damage event'))
    monkeypatch.setattr(words, 'advance_area_shared_damage', shared)
    roll = Mock(side_effect=AssertionError('No creature damage roll'))
    effect = [{'id': 'crate', 'effect': 'ignition', 'public_visible': True,
        'burning': True, 'ignited': True, 'hp_before': 18, 'hp_current': 18, 'hp_max': 18}] if objects else []
    ignition = AsyncMock(return_value=effect)
    arguments = dict(pending=pending, caster=SimpleNamespace(id='caster'),
        cast_state={'origin': {'source': 'component'}},
        session=SimpleNamespace(id='s', game_state={'enemies': []}), combat=SimpleNamespace(id='c'),
        session_id='s', caster_id='caster', enemies=[], target_ids=[],
        spell_name='闪电箭', spell_level=3, spell_mod=4, spell=lightning_spell(),
        resolved_saves={}, resolve_damage=roll, apply_objects_hook=ignition)
    first = await area.apply_area_targets(None, **arguments)
    second = await area.apply_area_targets(None, **arguments)
    assert first.result_damage == second.result_damage == 0
    assert first.dice_detail['object_results'] == second.dice_detail['object_results']
    assert all('damage' not in row for row in first.dice_detail['object_results'])
    assert not {'base_roll', 'cutting_words_choices', 'sound_effect'}.intersection(first.dice_detail)
    roll.assert_not_called()
    shared.assert_not_called()
    ignition.assert_awaited_once_with(0)


@pytest.mark.parametrize('success,expected', [(False, 19), (True, 9)])
async def test_lightning_saved_dex_and_max_words_keep_typed_components(monkeypatch, success, expected):
    from services import combat_core_spell_service
    from services.combat_area_spell_service import refresh_area_checkpoint
    monkeypatch.setattr(combat_core_spell_service, 'resolve_target', AsyncMock(return_value={'id': 'victim', 'hp_current': 100}))
    sequence = {'shared_damage': {'raw': 24, 'dice': {'base_roll': {'total': 24}}},
        'checkpoints': {}, 'cutting_words': {'choices': [{'roll': 5}, {'roll': 2}]}}
    save = {'d20': 10, 'total': 15, 'dc': 15, 'success': success, 'cover_bonus': 5}
    checkpoint = {}
    await refresh_area_checkpoint(None, sequence, checkpoint, 'victim', {
        'enemies': [], 'spell_name': '闪电箭', 'spell': lightning_spell(), 'resolved_saves': {'victim': save}})
    assert sequence['shared_damage']['reduction'] == 5
    assert checkpoint['save_ability'] == 'dex' and checkpoint['save_damage']['damage'] == expected
    assert checkpoint['components'][0]['damage_type'] == 'lightning'
    assert checkpoint['save_result'] == save


async def test_lightning_cannot_use_legacy_shatter_plan():
    from services.combat_area_spell_service import apply_area_targets
    legacy = {'version': 1, 'center': {'x': 3, 'y': 4}, 'creature_ids': [],
        'inorganic_ids': [], 'objects': []}
    with pytest.raises(HTTPException) as error:
        await apply_area_targets(None, pending={'area_plan': legacy}, cast_state={'origin': {}}, caster=None,
            session=None, combat=None, enemies=[], target_ids=[], spell=lightning_spell())
    assert error.value.status_code == 409
