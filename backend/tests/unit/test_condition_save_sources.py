from copy import deepcopy
from types import SimpleNamespace

import pytest

from services.combat_spell_effect_service import _apply_condition_to_character, _apply_condition_to_enemy
from services.combat_repeat_save_service import resolve_repeat_save_end_of_turn_saves, apply_end_save_result
from services.combat_confusion_service import resolve_confusion_end_of_turn_save
from services.combat_concentration_effect_service import _source_map
from services.condition_save_source_service import REFERENCE_KEY, condition_save_still_current


def actor(enemy=False, condition='blinded'):
    data = dict(id='target', name='Target', hp_current=20, conditions=[], condition_durations={},
        class_resources={}, ability_scores={}, derived={'saving_throws': {'con': 0, 'wis': 0}}, concentration=None)
    return data if enemy else SimpleNamespace(**data)


def field(target, key):
    return target.get(key) if isinstance(target, dict) else getattr(target, key)


def apply(target, caster='caster', condition='blinded', *, dc=12, d20=20):
    fn = _apply_condition_to_enemy if isinstance(target, dict) else _apply_condition_to_character
    name = {'blinded': 'Blindness/Deafness', 'paralyzed': 'Hold Person', 'confused': 'Confusion',
            'slowed': 'Slow', 'frightened': 'Fear'}[condition]
    fn(target, condition, 10, caster_id=caster, spell_name=name, spell_level=2, is_concentration=condition!='blinded')
    metadata = field(target, 'condition_durations')[condition]
    metadata.update(save_dc=dc, save_ability='con' if condition=='blinded' else 'wis',
                    repeat_save='end_of_turn', end_save_d20=d20)
    if condition=='frightened': metadata['source_visible']=False


def resolve(target, condition, **kw):
    if condition=='confused': return resolve_confusion_end_of_turn_save(target, **kw)
    return resolve_repeat_save_end_of_turn_saves(target, only_condition=condition, **kw)[0]


@pytest.mark.parametrize('enemy', [False, True])
@pytest.mark.parametrize('condition', ['blinded', 'paralyzed', 'confused', 'slowed', 'frightened'])
def test_success_ends_only_the_source_that_supplied_the_save(enemy, condition):
    target=actor(enemy)
    apply(target,'older',condition,dc=19,d20=1)
    apply(target,'newer',condition,dc=12,d20=20)
    result=resolve(target,condition)
    assert result['ended'] and result['removed_conditions']==[]
    assert field(target,'conditions')==[condition]
    assert [row['caster_id'] for row in _source_map(target)[condition]]==['older']
    assert field(target,'condition_durations')[condition]['save_dc']==19
    assert REFERENCE_KEY not in result
    remaining=resolve(target,condition)
    assert not remaining['ended'] and remaining['save']['dc']==19


@pytest.mark.parametrize('condition', ['blinded','confused'])
def test_delayed_success_does_not_cure_a_same_caster_same_spell_recast(condition):
    target=actor()
    apply(target,condition=condition)
    pending=resolve(target,condition,defer_effects=True)
    apply(target,condition=condition)
    before=deepcopy(vars(target))
    if condition == 'blinded':
        new_id = _source_map(target)[condition][-1]['condition_instance_id']
        assert condition_save_still_current(target, pending)
        result = apply_end_save_result(target, pending)
        assert result['ended'] and result['removed_conditions'] == []
        assert [row['condition_instance_id'] for row in _source_map(target)[condition]] == [new_id]
        assert field(target, 'conditions') == [condition]
        assert REFERENCE_KEY not in result
        return
    assert not condition_save_still_current(target,pending)
    result=apply_end_save_result(target,pending)
    assert not result['ended'] and result['source_status']=='unavailable'
    assert vars(target)==before and REFERENCE_KEY not in result


@pytest.mark.parametrize('enemy', [False, True])
def test_same_caster_newer_blindness_success_restores_older_original_dc_and_time(enemy):
    from services.combat_condition_duration_service import tick_character_conditions, tick_enemy_conditions
    target = actor(enemy)
    apply(target, 'same', 'blinded', dc=15, d20=1)
    if enemy:
        tick_enemy_conditions(target)
        tick_enemy_conditions(target)
    else:
        tick_character_conditions(target, elapsed_rounds=2, turn_end=False)
    old_id = _source_map(target)['blinded'][0]['condition_instance_id']
    apply(target, 'same', 'blinded', dc=15, d20=20)
    assert len(_source_map(target)['blinded']) == 2
    result = resolve(target, 'blinded')
    assert result['ended'] and result['removed_conditions'] == []
    assert [row['condition_instance_id'] for row in _source_map(target)['blinded']] == [old_id]
    assert field(target, 'condition_durations')['blinded']['duration_rounds'] == 8
    assert field(target, 'condition_durations')['blinded']['save_dc'] == 15
    assert not resolve(target, 'blinded')['ended']


def test_ambiguous_legacy_instances_stay_unresolved_after_time_and_new_cast():
    from services.combat_condition_duration_service import tick_character_conditions
    from uuid import uuid4
    target = actor()
    apply(target, dc=15)
    rows = target.class_resources['condition_sources']['blinded']
    rows[0].pop('condition_projection')
    rows.append(deepcopy(rows[0]))
    rows[-1]['condition_instance_id'] = str(uuid4())
    tick_character_conditions(target, elapsed_rounds=1, turn_end=False)
    assert resolve_repeat_save_end_of_turn_saves(target) == []
    apply(target, dc=15)
    assert resolve(target, 'blinded')['ended']
    assert len(_source_map(target)['blinded']) == 2
    assert resolve_repeat_save_end_of_turn_saves(target) == []


def test_conflicting_private_projection_owners_do_not_choose_a_save():
    target = actor()
    apply(target)
    apply(target)
    for row in target.class_resources['condition_sources']['blinded']:
        row['condition_projection'] = True
    before = deepcopy(vars(target))
    assert resolve_repeat_save_end_of_turn_saves(target) == []
    assert vars(target) == before


@pytest.mark.parametrize('condition', ['blinded','confused'])
def test_old_success_does_not_end_a_later_different_source(condition):
    target=actor()
    apply(target,'first',condition)
    pending=resolve(target,condition,defer_effects=True)
    apply(target,'second',condition,dc=18)
    result=apply_end_save_result(target,pending)
    assert result['ended'] and result['removed_conditions']==[]
    assert [r['caster_id'] for r in _source_map(target)[condition]]==['second']
    assert field(target,'condition_durations')[condition]['save_dc']==18


@pytest.mark.parametrize('condition', ['blinded','confused'])
def test_nonspell_baseline_survives_success_and_metadata_is_removed_at_last_end(condition):
    target=actor();target.conditions=[condition];target.condition_durations={condition:7}
    apply(target,condition=condition)
    assert resolve(target,condition)['ended']
    assert target.conditions==[condition] and target.condition_durations=={condition:7}


def test_legacy_alias_save_still_clears_original_condition():
    target=actor();target.conditions=['目盲']
    target.condition_durations={'目盲': {'save_dc':12,'save_ability':'con','end_save_d20':20}}
    result=resolve(target,'blinded')
    assert result['ended'] and target.conditions==[] and target.condition_durations=={}


@pytest.mark.parametrize('condition', ['blinded', 'confused'])
@pytest.mark.parametrize('missing', ['mismatch', 'ambiguous', 'caster'])
def test_unidentified_tracked_source_does_not_roll_or_spend(monkeypatch,condition,missing):
    from unittest.mock import Mock
    target=actor()
    apply(target,condition=condition)
    if missing=='ambiguous':
        rows=target.class_resources['condition_sources'][condition]
        rows.append(deepcopy(rows[0]))
    elif missing=='caster':
        target.class_resources['condition_sources'][condition][0].pop('caster_id')
        target.condition_durations[condition].pop('source_id',None)
        target.condition_durations[condition].pop('caster_id',None)
    else:
        target.condition_durations[condition]['source_id']='unrelated-caster'
        target.condition_durations[condition]['caster_id']='unrelated-caster'
    before=deepcopy(vars(target))
    dice=Mock(side_effect=AssertionError('unbound source must not roll'))
    module='combat_confusion_service' if condition=='confused' else 'combat_repeat_save_service'
    monkeypatch.setattr('services.'+module+'.roll_saving_throw',dice)
    if condition=='confused':assert resolve_confusion_end_of_turn_save(target) is None
    else:assert resolve_repeat_save_end_of_turn_saves(target,use_bardic_inspiration=True)==[]
    assert vars(target)==before
    dice.assert_not_called()


@pytest.mark.parametrize('condition', ['blinded','confused'])
def test_legacy_untracked_pending_save_recovers_but_changed_snapshot_does_not(condition):
    target=actor();target.conditions=[condition]
    target.condition_durations={condition:{'duration':5,'save_dc':12,'save_ability':'wis','end_save_d20':20}}
    pending=resolve(target,condition,defer_effects=True)
    pending.pop(REFERENCE_KEY)
    original=deepcopy(pending)
    target.condition_durations[condition]['save_dc']=19
    assert not apply_end_save_result(target,pending)['ended']
    target.condition_durations[condition]['save_dc']=12
    assert apply_end_save_result(target,original)['ended']
    assert not target.conditions


def test_legacy_tracked_pending_is_adopted_once_in_the_mutation():
    target=actor();apply(target)
    pending=resolve(target,'blinded',defer_effects=True);pending.pop(REFERENCE_KEY)
    for row in target.class_resources['condition_sources']['blinded']:
        row.pop('condition_instance_id')
    assert condition_save_still_current(target,pending)
    assert condition_save_still_current(target,pending)
    assert apply_end_save_result(target,pending)['ended'] and not target.conditions


def test_public_projection_does_not_expose_source_binding_or_mutate_private_result():
    from api.combat._shared import _public_spell_save_prompt
    target=actor();apply(target)
    pending=resolve(target,'blinded',defer_effects=True)
    before=deepcopy(pending)
    assert REFERENCE_KEY not in str(_public_spell_save_prompt({'result':pending}))
    assert pending==before
