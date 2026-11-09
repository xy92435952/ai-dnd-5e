"""Saved flat legacy hints must not override a proven current spell source."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from services.combat_repeat_save_service import (
    _repeat_save_metadata, resolve_repeat_save_end_of_turn_saves,
)
from services.combat_confusion_service import _confusion_metadata, resolve_confusion_end_of_turn_save


def actor(condition, *, enemy, tracked=True):
    name = {'blinded': 'Blindness/Deafness', 'confused': 'Confusion', 'frightened': 'Fear'}[condition]
    metadata = {'spell_name': name, 'source_id': 'strong', 'caster_id': 'strong',
                'duration_rounds': 8, 'save_dc': 19, 'save_ability': 'wis', 'repeat_save': 'end_of_turn'}
    row = {'source_type': 'spell' if condition == 'blinded' else 'concentration',
           'caster_id': 'strong', 'spell_name': name, 'condition_instance_id': 'selected-instance',
           'condition_projection': True, 'added_condition': True, 'had_previous_duration': False,
           'condition_clock': {'version': 1, 'duration': deepcopy(metadata)}}
    data = dict(id='target', name='Target', hp_current=20, conditions=[condition],
                condition_durations={condition: metadata}, class_resources={}, ability_scores={},
                derived={'saving_throws': {'wis': 0, 'str': 0}}, concentration=None)
    if tracked:
        if enemy:
            data['condition_sources'] = {condition: [row]}
        else:
            data['class_resources']['condition_sources'] = {condition: [row]}
    return data if enemy else SimpleNamespace(**data)


def fields(target):
    return target if isinstance(target, dict) else vars(target)


@pytest.mark.parametrize('enemy', [False, True])
@pytest.mark.parametrize('condition', ['blinded', 'confused'])
def test_bound_source_save_ignores_unbound_flat_dc_and_ability(enemy, condition):
    target = actor(condition, enemy=enemy)
    prefix = 'confusion' if condition == 'confused' else condition
    fields(target)['condition_durations'].update({prefix+'_save_dc': 5, prefix+'_save_ability': 'str'})
    before = deepcopy(fields(target))
    metadata = _confusion_metadata(target) if condition == 'confused' else _repeat_save_metadata(target, condition)
    assert fields(target) == before  # Reader must not migrate either legacy hints or source records.
    assert metadata['save_dc'] == 19 and metadata['save_ability'] == 'wis'

    result = (resolve_confusion_end_of_turn_save(target, d20_value=14) if condition == 'confused'
              else resolve_repeat_save_end_of_turn_saves(target, d20_value=14)[0])
    assert result['save']['dc'] == 19 and not result['save']['success']
    assert fields(target)['conditions'] == [condition]


@pytest.mark.parametrize('enemy', [False, True])
def test_bound_fear_uses_selected_caster_visibility_not_flat_legacy_hints(enemy):
    target = actor('frightened', enemy=enemy)
    fields(target)['condition_durations'].update({
        'frightened_source_id': 'weak', 'frightened_source_position': {'x': 2, 'y': 0},
        'source_visible': False, 'repeat_save_eligible': True,
    })
    combat = SimpleNamespace(grid_data={'1_0': 'wall'}, entity_positions={
        'target': {'x': 0, 'y': 0}, 'strong': {'x': 0, 'y': 2}, 'weak': {'x': 2, 'y': 0},
    })
    before = deepcopy(fields(target))
    metadata = _repeat_save_metadata(target, 'frightened')
    assert metadata['source_id'] == 'strong'
    assert not {'source_position', 'source_visible', 'repeat_save_eligible'} & metadata.keys()
    assert resolve_repeat_save_end_of_turn_saves(target, entity_id='target', combat=combat, d20_value=20) == []
    assert fields(target) == before


@pytest.mark.parametrize('enemy', [False, True])
@pytest.mark.parametrize('condition', ['blinded', 'confused'])
def test_untracked_legacy_flat_save_fields_keep_their_existing_precedence(enemy, condition):
    target = actor(condition, enemy=enemy, tracked=False)
    prefix = 'confusion' if condition == 'confused' else condition
    fields(target)['condition_durations'].update({prefix+'_save_dc': 5, prefix+'_save_ability': 'str'})
    before = deepcopy(fields(target))
    metadata = _confusion_metadata(target) if condition == 'confused' else _repeat_save_metadata(target, condition)
    assert metadata['save_dc'] == 5 and metadata['save_ability'] == 'str'
    assert fields(target) == before


@pytest.mark.parametrize('enemy', [False, True])
def test_bound_confusion_keeps_flat_turn_behavior_and_saved_die_hints(enemy):
    target = actor('confused', enemy=enemy)
    fields(target)['condition_durations'].update({
        'confusion_next_roll': 9, 'confusion_direction_index': 2,
        'confusion_target_id': 'adjacent', 'confusion_attack_d20': 11, 'confusion_end_save_d20': 14,
    })
    before = deepcopy(fields(target))
    metadata = _confusion_metadata(target)
    assert {key: metadata[key] for key in ('next_roll', 'direction_index', 'target_id', 'attack_d20', 'end_save_d20')} == {
        'next_roll': 9, 'direction_index': 2, 'target_id': 'adjacent', 'attack_d20': 11, 'end_save_d20': 14,
    }
    assert fields(target) == before


@pytest.mark.parametrize('condition', ['blinded', 'confused'])
def test_ambiguous_private_rows_are_not_treated_as_a_proven_projection(condition):
    target = actor(condition, enemy=True)
    rows = target['condition_sources'][condition]
    rows.append(deepcopy(rows[0]))
    prefix = 'confusion' if condition == 'confused' else condition
    target['condition_durations'][prefix+'_save_dc'] = 5
    before = deepcopy(target)
    metadata = _confusion_metadata(target) if condition == 'confused' else _repeat_save_metadata(target, condition)
    assert metadata['save_dc'] == 5
    result = (resolve_confusion_end_of_turn_save(target, d20_value=20) if condition == 'confused'
              else resolve_repeat_save_end_of_turn_saves(target, d20_value=20))
    assert result is None if condition == 'confused' else result == []
    assert target == before


@pytest.mark.parametrize('enemy', [False, True])
@pytest.mark.parametrize('tracked', [False, True])
def test_old_alias_before_canonical_duration_does_not_hide_a_proven_current_source(enemy, tracked):
    target = actor('blinded', enemy=enemy, tracked=tracked)
    old = {'spell_name': 'Blindness/Deafness', 'source_id': 'legacy-caster',
           'save_dc': 5, 'save_ability': 'str', 'repeat_save': 'end_of_turn', 'duration_rounds': 3}
    fields(target)['condition_durations'] = {'目盲': old, **fields(target)['condition_durations']}
    fields(target)['conditions'] = ['目盲', 'blinded']
    before = deepcopy(fields(target))

    metadata = _repeat_save_metadata(target, 'blinded')

    assert metadata['save_dc'] == (19 if tracked else 5)
    assert metadata['source_id'] == ('strong' if tracked else 'legacy-caster')
    assert fields(target) == before
    if tracked:
        results = resolve_repeat_save_end_of_turn_saves(target, d20_value=14)
        assert len(results) == 1 and results[0]['save']['dc'] == 19 and not results[0]['ended']
        assert fields(target)['condition_durations']['目盲'] == old
