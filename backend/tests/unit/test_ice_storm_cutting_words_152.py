"""Both explicit CW candidates, never a production mixed-type default."""
from copy import deepcopy
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from tests.unit.test_ice_storm_cast_152 import capture, spell


def original_roll(monkeypatch, *, values, level=4):
    from services import dnd_dice
    from services.combat_ice_storm_cast_service import resolve_ice_storm_damage
    rng = Mock(side_effect=values)
    monkeypatch.setattr(dnd_dice.random, 'randint', rng)
    raw, detail = resolve_ice_storm_damage(capture(level))
    return {'raw': raw, 'dice': detail}, rng


def target_and_arguments(monkeypatch, success):
    from services import combat_core_spell_service
    target = {'id': 'victim', 'name': 'Cold-resistant victim', 'hp_current': 100,
        'derived': {'hp_max': 100}, 'resistances': ['cold']}
    monkeypatch.setattr(combat_core_spell_service, 'resolve_target', AsyncMock(return_value=target))
    saved = {'ability': 'dex', 'd20': 12 if success else 1, 'total': 17 if success else 6,
        'dc': 16, 'success': success, 'cover_bonus': 2}
    return target, {'enemies': [target], 'spell_name': '冰风暴', 'spell': spell(),
        'resolved_saves': {'victim': saved}}


@pytest.mark.parametrize('order,success,expected', [
    ('bludgeoning', False, 10), ('cold', False, 12),
    ('bludgeoning', True, 5), ('cold', True, 6),
])
async def test_saved_candidate_order_uses_greatest_bard_roll_before_save_and_resistance(
        monkeypatch, order, success, expected):
    from services.combat_area_spell_service import refresh_area_checkpoint
    from services.combat_spell_effect_service import apply_spell_damage_to_target
    from services import combat_ice_storm_rules
    shared, rng = original_roll(monkeypatch, values=[4, 4, 3, 3, 3, 3])
    original = deepcopy(shared)
    choices = [{'reactor_id': 'bard-a', 'roll': 4, 'die': 'd8', 'spent': True},
        {'reactor_id': 'bard-b', 'roll': 2, 'die': 'd8', 'spent': True}]
    sequence = {'shared_damage': shared, 'checkpoints': {},
        'cutting_words_damage_order': order, 'cutting_words': {'choices': deepcopy(choices)}}
    target, arguments = target_and_arguments(monkeypatch, success)
    checkpoint = {}
    await refresh_area_checkpoint(None, sequence, checkpoint, 'victim', arguments)
    first = deepcopy(checkpoint)
    # A later process-wide selection cannot replace the order already saved
    # with this event. Reversing the saved Bard order also cannot turn max into sum.
    monkeypatch.setattr(combat_ice_storm_rules, 'ICE_STORM_CUTTING_WORDS_ORDER',
        'cold' if order == 'bludgeoning' else 'bludgeoning')
    sequence['cutting_words']['choices'].reverse()
    await refresh_area_checkpoint(None, sequence, checkpoint, 'victim', arguments)
    assert checkpoint == first
    assert shared['reduction'] == 4 and checkpoint['raw_damage_effective'] == 16
    assert shared['raw'] == original['raw'] and shared['dice'] == original['dice']
    assert checkpoint['dice_detail'] == original['dice']
    assert sequence['cutting_words']['choices'] == list(reversed(choices))
    assert checkpoint['save_result'] == arguments['resolved_saves']['victim']
    assert checkpoint['save_damage']['damage'] == sum(row['damage'] for row in checkpoint['components'])
    applied, _ = await apply_spell_damage_to_target(None, 'session', [target], 'victim',
        checkpoint['save_damage']['damage'], save_result=checkpoint['save_result'],
        spell_name='冰风暴', spell=spell(), damage_components=checkpoint['components'])
    assert applied['damage'] == expected and target['hp_current'] == 100 - expected
    assert rng.call_count == 6


@pytest.mark.parametrize('order,expected', [('bludgeoning', 8), ('cold', 12)])
async def test_candidate_priority_includes_upcast_of_same_type_before_other_type(monkeypatch, order, expected):
    from services.combat_area_spell_service import refresh_area_checkpoint
    from services.combat_spell_effect_service import apply_spell_damage_to_target
    shared, rng = original_roll(monkeypatch, values=[4, 4, 3, 3, 3, 3, 3], level=5)
    original = deepcopy(shared)
    sequence = {'shared_damage': shared, 'checkpoints': {},
        'cutting_words_damage_order': order,
        'cutting_words': {'choices': [{'roll': 4}, {'roll': 9}]}}
    target, arguments = target_and_arguments(monkeypatch, False)
    checkpoint = {}
    await refresh_area_checkpoint(None, sequence, checkpoint, 'victim', arguments)
    assert shared['reduction'] == 9 and checkpoint['raw_damage_effective'] == 14
    applied, _ = await apply_spell_damage_to_target(None, 'session', [target], 'victim',
        checkpoint['save_damage']['damage'], save_result=checkpoint['save_result'],
        spell_name='冰风暴', spell=spell(), damage_components=checkpoint['components'])
    assert applied['damage'] == expected and target['hp_current'] == 100 - expected
    assert shared['dice'] == original['dice'] and shared['raw'] == 23 and rng.call_count == 7


async def test_unselected_order_without_reduction_keeps_odd_component_save_total_consistent(monkeypatch):
    from services.combat_area_spell_service import refresh_area_checkpoint
    from services.combat_spell_effect_service import apply_spell_damage_to_target
    shared, rng = original_roll(monkeypatch, values=[4, 5, 3, 3, 3, 4])
    sequence = {'shared_damage': shared, 'checkpoints': {}, 'cutting_words_damage_order': None}
    target, arguments = target_and_arguments(monkeypatch, True)
    checkpoint = {'incoming': {'incoming_damage': 99, 'events': [{'damage': 99}]}}
    await refresh_area_checkpoint(None, sequence, checkpoint, 'victim', arguments)
    assert shared['raw'] == 22 and shared['reduction'] == 0
    assert [(row['damage_type'], row['damage']) for row in checkpoint['components']] == [
        ('bludgeoning', 4), ('cold', 6)]
    assert checkpoint['save_damage']['damage'] == 10
    assert checkpoint['incoming']['incoming_damage'] == checkpoint['incoming']['events'][0]['damage'] == 10
    assert checkpoint['incoming']['events'][0]['damage_components'] == checkpoint['components']
    applied, _ = await apply_spell_damage_to_target(None, 'session', [target], 'victim',
        checkpoint['save_damage']['damage'], save_result=checkpoint['save_result'],
        spell_name='冰风暴', spell=spell(), damage_components=checkpoint['components'])
    assert applied['damage'] == 7 and target['hp_current'] == 93 and rng.call_count == 6


async def test_unselected_order_with_real_reduction_refuses_instead_of_picking_a_type(monkeypatch):
    from services.combat_area_spell_service import refresh_area_checkpoint
    shared, rng = original_roll(monkeypatch, values=[4, 4, 3, 3, 3, 3])
    original = deepcopy(shared['dice'])
    choices = [{'reactor_id': 'bard', 'roll': 4, 'die': 'd8', 'spent': True}]
    sequence = {'shared_damage': shared, 'checkpoints': {}, 'cutting_words_damage_order': None,
        'cutting_words': {'choices': deepcopy(choices)}}
    target, arguments = target_and_arguments(monkeypatch, False)
    checkpoint = {}
    with pytest.raises(HTTPException) as error:
        await refresh_area_checkpoint(None, sequence, checkpoint, 'victim', arguments)
    assert error.value.status_code == 409
    assert checkpoint == {} and target['hp_current'] == 100
    assert shared['dice'] == original and sequence['cutting_words']['choices'] == choices
    assert rng.call_count == 6
