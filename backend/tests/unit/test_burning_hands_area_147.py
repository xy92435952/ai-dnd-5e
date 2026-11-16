"""Burning Hands area facts; explicit plans are not geometry acceptance."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException


def burning_spell():
    return {'name': '灼热之手', 'name_en': 'Burning Hands', 'level': 1,
        'type': 'damage', 'aoe': True, 'save': 'dex', 'half_on_save': True,
        'damage_type': 'fire', 'damage_dice': '3d6', 'upcast_dice': '1d6'}


def plan(**changes):
    result = {'version': 2, 'kind': 'burning_hands', 'center': {'x': 3, 'y': 4},
        'direction': {'x': 1, 'y': 0}, 'include_origin': False,
        'creature_ids': [], 'inorganic_ids': [], 'objects': [], **changes}
    result.setdefault('save_cover', {key: None for key in result['creature_ids']})
    return result


def test_original_burning_hands_cast_rolls_typed_fire_and_upcast_without_live_facts(monkeypatch):
    from services import combat_area_cast_service as service, dnd_rules
    from services.combat_spell_resolution_service import build_spell_resolution_context
    original = burning_spell()
    derived = {'spell_save_dc': 15, 'spell_attack_bonus': 7, 'spell_mod': 4}
    snapshot = {'version': 1, 'spell': deepcopy(original), 'spell_level': 3,
        'derived': derived, 'spell_context': build_spell_resolution_context(derived)}
    saved = service.require_area_cast(snapshot)
    original.update(damage_dice='99d20', damage_type='cold')
    def roll(notation):
        return {'notation': notation, 'total': 9 if notation == '3d6' else 4, 'rolls': [3, 3, 3] if notation == '3d6' else [4]}
    mocked = Mock(side_effect=roll)
    monkeypatch.setattr(dnd_rules, 'roll_dice', mocked)
    raw, dice = service.resolve_area_damage(saved)
    assert raw == 17
    assert [call.args[0] for call in mocked.call_args_list] == ['3d6', '1d6', '1d6']
    assert dice['damage_components'] == [{'damage': 17, 'damage_type': 'fire', 'magical': True}]
    assert service.is_burning_hands(saved['spell']) and service.is_supported_area_spell(saved['spell'])
    assert service.is_supported_area_spell({'name_en': 'Shatter'})
    assert not service.is_supported_area_spell({'name_en': 'Fireball'})


@pytest.mark.parametrize('change', [
    {'direction': {'x': 0, 'y': 0, 'z': 1}}, {'direction': {'x': 2, 'y': 0}},
    {'include_origin': None}, {'inorganic_ids': ['victim']}, {'version': 1}, {'save_cover': {}},
])
def test_paid_burning_plan_requires_original_direction_and_qualifiers(change):
    from services.combat_area_spell_service import require_area_plan
    original = plan(creature_ids=['victim'])
    assert require_area_plan({'area_plan': original}) == original
    with pytest.raises(HTTPException) as error:
        require_area_plan({'area_plan': {**original, **change}})
    assert error.value.status_code == 409


async def test_burning_object_only_ignites_once_without_damage_roll_or_cutting_words(monkeypatch):
    from services import combat_area_spell_service as area, combat_area_cutting_words_service as words
    pending = {'id': 'cast', 'spell_name': '灼热之手', 'area_plan': plan(objects=[{'id': 'crate'}])}
    shared = AsyncMock(side_effect=AssertionError('No damage event exists for ignition-only objects'))
    monkeypatch.setattr(words, 'advance_area_shared_damage', shared)
    roll = Mock(side_effect=AssertionError('Ignition has no damage roll'))
    objects = AsyncMock(return_value=[{'id': 'crate', 'effect': 'ignition', 'public_visible': True,
        'burning': True, 'ignited': True, 'hp_before': 18, 'hp_current': 18, 'hp_max': 18}])
    args = dict(pending=pending, caster=SimpleNamespace(id='caster'),
        cast_state={'origin': {'source': 'test'}},
        session=SimpleNamespace(id='session', game_state={'enemies': []}), combat=SimpleNamespace(id='combat'),
        session_id='session', caster_id='caster', enemies=[], target_ids=[],
        spell_name='灼热之手', spell_level=1, spell_mod=4, spell=burning_spell(),
        resolved_saves={}, resolve_damage=roll, apply_objects_hook=objects)
    first = await area.apply_area_targets(None, **args)
    second = await area.apply_area_targets(None, **args)
    assert first.result_damage == second.result_damage == 0
    assert first.dice_detail['object_results'] == second.dice_detail['object_results']
    assert first.dice_detail['object_results'][0]['hp_current'] == 18
    assert 'damage' not in first.dice_detail['object_results'][0]
    assert 'base_roll' not in first.dice_detail and 'cutting_words_choices' not in first.dice_detail
    assert first.dice_detail['mechanical_summary'] == '区域点燃已结算。'
    roll.assert_not_called()
    shared.assert_not_called()
    objects.assert_awaited_once_with(0)


@pytest.mark.parametrize('saved', [False, True])
async def test_burning_save_phase_freezes_plan_cover_and_never_backfills_old_phase(monkeypatch, saved):
    from services import combat_spell_save_phase_service as service
    spell = burning_spell()
    seen = []
    async def roll(*_, **kwargs):
        seen.append(kwargs['save_cover_bonus'])
        return {'success': True, 'd20': 10, 'total': 10 + kwargs['save_cover_bonus'], 'ability': 'dex'}
    monkeypatch.setattr(service, 'roll_spell_save', roll)
    origin = {'source': 'spell_confirm'}
    signature = {'caster_id': 'caster', 'spell_name': '灼热之手', 'save_ability': 'dex',
        'save_dc': 15, 'targets': ['a', 'b'], 'origin': origin}
    legacy = {'signature': signature, 'remaining': ['a', 'b'], 'results': {}, 'bardic_spent': False}
    cover = {'a': {'bonus': 2}, 'b': {'bonus': 5}}
    phase, prompt = await service.advance_spell_save_phase(AsyncMock(),
        session=SimpleNamespace(id='s', game_state={}),
        combat=SimpleNamespace(grid_data={'changed': 'wall'}, entity_positions={}),
        caster_id='caster', spell_name='灼热之手', spell=spell, target_ids=['a', 'b'],
        spell_save_dc=15, origin=origin, phase=legacy if saved else None,
        enemies=[{'id': 'a'}, {'id': 'b'}], area_save_cover=cover)
    assert prompt is None and seen == ([0, 0] if saved else [2, 5])
    cover['a']['bonus'] = 99
    assert ('save_cover' not in phase) if saved else phase['save_cover']['a']['bonus'] == 2


@pytest.mark.parametrize('change', [{'spell': []}, {'spell_level': 0},
    {'spell': {**burning_spell(), 'damage_type': 'thunder'}}])
def test_burning_cast_rejects_incomplete_or_mismatched_original_facts(change):
    from services.combat_area_cast_service import require_area_cast
    from services.combat_spell_resolution_service import build_spell_resolution_context
    derived = {'spell_save_dc': 15}
    snapshot = {'version': 1, 'spell': burning_spell(), 'spell_level': 1, 'derived': derived,
        'spell_context': build_spell_resolution_context(derived), **change}
    with pytest.raises(HTTPException) as error:
        require_area_cast(snapshot)
    assert error.value.status_code == 409
