"""Independent fear lifetimes must survive spell expiry in either order."""
from copy import deepcopy

import pytest

from models import CombatState
from services.combat_source_maneuver_service import apply_menacing, tick_source_maneuvers, MENACING
from services.combat_condition_duration_service import tick_enemy_conditions
from services.combat_concentration_effect_service import (
    clear_concentration_sources_from_target, track_concentration_condition,
)


def combat():
    return CombatState(id='battle', current_turn_index=0, turn_states={},
        turn_order=[{'character_id': 'fighter'}, {'character_id': 'wizard'}])


def cast_fear(target):
    old = deepcopy(target.get('condition_durations', {}))
    existing = 'frightened' in target.get('conditions', [])
    target['conditions'] = list(dict.fromkeys([*target.get('conditions', []), 'frightened']))
    target['condition_durations'] = {**old, 'frightened': {'duration': 10, 'source_id': 'wizard'}}
    track_concentration_condition(target, 'frightened', caster_id='wizard', spell_name='Fear',
        condition_preexisting=existing, had_previous_duration='frightened' in old,
        previous_duration=old.get('frightened'))


def end_menacing(target):
    tick_source_maneuvers(target, combat_id='battle', clear=True)


@pytest.mark.parametrize('spell_first', [True, False])
@pytest.mark.parametrize('end_spell_first', [True, False])
def test_spell_and_maneuver_fear_have_independent_ownership(spell_first, end_spell_first):
    target = {'id': 'target', 'conditions': ['poisoned'], 'condition_durations': {'poisoned': 9}}
    if spell_first: cast_fear(target)
    apply_menacing(target, source_id='fighter', combat=combat())
    if not spell_first: cast_fear(target)
    clear_spell = lambda: clear_concentration_sources_from_target(target, caster_id='wizard')
    if end_spell_first:
        clear_spell()
        assert 'frightened' in target['conditions']
        assert MENACING in target['condition_durations']
        assert 'frightened' not in target['condition_durations']
        end_menacing(target)
    else:
        end_menacing(target)
        assert 'frightened' in target['conditions']
        assert target['condition_durations']['frightened']['duration'] == 10
        clear_spell()
    assert target['conditions'] == ['poisoned']
    assert target['condition_durations'] == {'poisoned': 9}
    assert not target.get('condition_sources')


@pytest.mark.parametrize('legacy_first', [True, False])
def test_ordinary_fear_timer_does_not_expire_maneuver(legacy_first):
    target = {'id': 'target', 'conditions': [], 'condition_durations': {}}
    if legacy_first:
        target.update(conditions=['frightened'], condition_durations={'frightened': 1})
    apply_menacing(target, source_id='fighter', combat=combat())
    if not legacy_first:
        target['condition_durations']['frightened'] = 1
    assert tick_enemy_conditions(target) == []
    assert target['conditions'] == ['frightened']
    assert 'frightened' not in target['condition_durations']
    end_menacing(target)
    assert target['conditions'] == [] and target['condition_durations'] == {}


@pytest.mark.parametrize('legacy_first', [True, False])
def test_maneuver_expiry_preserves_separately_timed_fear(legacy_first):
    target = {'id': 'target', 'conditions': [], 'condition_durations': {}}
    if legacy_first:
        target.update(conditions=['frightened'], condition_durations={'frightened': 3})
    apply_menacing(target, source_id='fighter', combat=combat())
    if not legacy_first:
        target['condition_durations']['frightened'] = 3
    end_menacing(target)
    assert target['conditions'] == ['frightened'] and target['condition_durations'] == {'frightened': 3}


def test_refresh_and_multiple_maneuver_sources_do_not_make_fear_permanent():
    target = {'id': 'target', 'conditions': [], 'condition_durations': {}}
    battle = combat()
    apply_menacing(target, source_id='fighter', combat=battle)
    apply_menacing(target, source_id='fighter', combat=battle)
    apply_menacing(target, source_id='wizard', combat=battle)
    # Losing concentration cannot clear the same actor's nonmagical maneuver.
    assert clear_concentration_sources_from_target(target, caster_id='fighter') == []
    tick_source_maneuvers(target, combat_id='battle', source_id='wizard')
    assert target['conditions'] == ['frightened']
    tick_source_maneuvers(target, combat_id='battle', source_id='fighter')
    assert target['conditions'] == ['frightened']
    tick_source_maneuvers(target, combat_id='battle', source_id='fighter')
    assert target['conditions'] == []
    assert not target['condition_durations'] and not target.get('condition_sources')


def test_successful_spell_repeat_save_preserves_maneuver_and_reports_no_condition_removed():
    from services.combat_repeat_save_service import (
        apply_end_save_result, build_condition_end_save_log,
        build_repeat_save_condition_metadata, resolve_repeat_save_end_of_turn_saves,
    )
    from services.combat_concentration_effect_service import _source_map
    from services.condition_save_source_service import REFERENCE_KEY
    target = {'id': 'target', 'conditions': [], 'condition_durations': {}}
    cast_fear(target)
    target['condition_durations']['frightened'].update(build_repeat_save_condition_metadata(
        'frightened', save_ability='wis', spell_save_dc=15, caster_id='wizard', spell_name='Fear'))
    target['condition_durations']['frightened']['source_visible'] = False
    apply_menacing(target, source_id='fighter', combat=combat())
    pending = resolve_repeat_save_end_of_turn_saves(target, entity_id='target', d20_value=19, defer_effects=True)
    assert len(pending) == 1 and pending[0]['save']['success']
    spell_source = next(row for row in _source_map(target)['frightened'] if row['source_type'] == 'concentration')
    assert pending[0][REFERENCE_KEY]['instance_id'] == spell_source['condition_instance_id']
    result = apply_end_save_result(target, pending[0])
    assert result['ended'] and result['removed_conditions'] == []
    assert target['conditions'] == ['frightened']
    assert [row['source_type'] for row in _source_map(target)['frightened']] == ['maneuver']
    assert 'another source' in build_condition_end_save_log('Target', result)
    end_menacing(target)
    assert target['conditions'] == []
    assert not _source_map(target)
