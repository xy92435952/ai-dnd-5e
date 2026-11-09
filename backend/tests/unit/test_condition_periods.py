from copy import deepcopy
import pytest

from tests.unit.test_condition_source_clocks import target, apply, field
from services.combat_condition_duration_service import tick_character_conditions, tick_enemy_conditions
from services.combat_concentration_effect_service import clear_concentration_sources_from_target, _source_map
from services.condition_time_service import advance_ordinary_condition_time


def turn(entity, period='combat:battle:1'):
    if isinstance(entity, dict): tick_enemy_conditions(entity, period=period)
    else: tick_character_conditions(entity, period=period)


def boundary(entity, period='combat:battle:1', **options):
    return advance_ordinary_condition_time(entity, elapsed_rounds=1, period=period, combat_boundary=True, **options)


@pytest.mark.parametrize('enemy', [False,True])
def test_target_turn_and_world_boundary_age_each_source_once(enemy):
    entity=target(enemy);apply(entity,'older',6);apply(entity,'newer',2)
    turn(entity);before=deepcopy(entity if enemy else vars(entity))
    boundary(entity)
    assert (entity if enemy else vars(entity))==before
    boundary(entity,'combat:battle:2')
    assert field(entity,'condition_durations')['blinded']['duration_rounds']==4
    assert [r['caster_id'] for r in _source_map(entity)['blinded']]==['older']


@pytest.mark.parametrize('enemy', [False,True])
@pytest.mark.parametrize('same_caster', [False,True])
def test_cast_after_target_turn_is_not_mistaken_for_already_ticked_source(enemy,same_caster):
    entity=target(enemy);apply(entity,'older',6);turn(entity)
    caster='older' if same_caster else 'newer'
    apply(entity,caster,4)
    newest=_source_map(entity)['blinded'][-1]['condition_instance_id']
    boundary(entity)
    assert field(entity,'condition_durations')['blinded']['duration_rounds']==3
    clear_concentration_sources_from_target(entity,caster_id=caster,source_type='spell',condition_instance_id=newest)
    assert field(entity,'condition_durations')['blinded']['duration_rounds']==5


@pytest.mark.parametrize('enemy', [False,True])
@pytest.mark.parametrize('clear_first', [False,True])
def test_covered_baseline_keeps_its_period_through_removal_and_reapplication(enemy,clear_first):
    entity=target(enemy)
    if enemy:entity.update(conditions=['blinded'],condition_durations={'blinded':8})
    else:entity.conditions=['blinded'];entity.condition_durations={'blinded':8}
    apply(entity,'older',5);turn(entity)
    if clear_first:clear_concentration_sources_from_target(entity,caster_id='older',source_type='spell')
    apply(entity,'newer',2)
    if not clear_first:clear_concentration_sources_from_target(entity,caster_id='older',source_type='spell')
    boundary(entity)
    clear_concentration_sources_from_target(entity,caster_id='newer',source_type='spell')
    assert field(entity,'condition_durations')['blinded']==7
    turn(entity,'combat:battle:2')
    assert field(entity,'condition_durations')['blinded']==6


@pytest.mark.parametrize('enemy', [False,True])
def test_old_active_round_is_adopted_once_without_inventing_past_turns(enemy):
    entity=target(enemy);apply(entity,'older',6)
    for row in _source_map(entity)['blinded']:assert row['condition_clock']['period_tracking']==1
    rows=entity['condition_sources'] if enemy else entity.class_resources['condition_sources']
    rows['blinded'][0]['condition_clock'].pop('period_tracking')
    boundary(entity,legacy=True)
    assert field(entity,'condition_durations')['blinded']['duration_rounds']==6
    boundary(entity,'combat:battle:2',legacy=True)
    assert field(entity,'condition_durations')['blinded']['duration_rounds']==5


@pytest.mark.parametrize('enemy', [False,True])
def test_new_cast_in_legacy_round_still_ages(enemy):
    entity=target(enemy);apply(entity,'new',6);boundary(entity,legacy=True)
    assert field(entity,'condition_durations')['blinded']['duration_rounds']==5


@pytest.mark.parametrize('enemy', [False,True])
def test_zero_hp_sleep_preserves_unconscious_after_source_expires(enemy):
    entity=target(enemy)
    if enemy:entity['hp_current']=0
    else:entity.hp_current=0
    apply(entity,'caster',1,condition='unconscious',name='Sleep')
    field(entity,'condition_durations')['magical_sleep']=True
    boundary(entity)
    assert field(entity,'conditions')==['unconscious']
    assert not field(entity,'condition_durations') and not _source_map(entity)


def test_turn_start_owned_timer_does_not_expire_at_round_boundary():
    entity=target(False);apply(entity,'caster',1,condition='shield_spell',name='Shield')
    boundary(entity)
    assert entity.condition_durations['shield_spell']['duration_rounds']==1


def test_source_metadata_refresh_does_not_forget_completed_period():
    entity=target(False);apply(entity,'caster',6);turn(entity)
    entity.condition_durations['blinded']['save_dc']=19
    boundary(entity)
    assert entity.condition_durations['blinded']['duration_rounds']==5
    assert entity.condition_durations['blinded']['save_dc']==19


@pytest.mark.parametrize('enemy', [False, True])
def test_stronger_projection_keeps_period_when_weaker_cast_arrives_after_turn(enemy):
    entity = target(enemy)
    apply(entity, 'strong', 6, metadata={'save_dc': 20})
    turn(entity)
    apply(entity, 'weak', 4, metadata={'save_dc': 12})
    assert field(entity, 'condition_durations')['blinded']['source_id'] == 'strong'
    boundary(entity)
    rows = _source_map(entity)['blinded']
    assert [row['condition_clock']['duration']['duration_rounds'] for row in rows] == [5, 3]
    clear_concentration_sources_from_target(entity, caster_id='strong', source_type='spell')
    assert field(entity, 'condition_durations')['blinded']['duration_rounds'] == 3
    before = deepcopy(entity if enemy else vars(entity))
    boundary(entity)
    assert (entity if enemy else vars(entity)) == before
