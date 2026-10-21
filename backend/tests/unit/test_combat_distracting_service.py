import json

from models import CombatState
from services.combat_distracting_service import apply_distracting, consume_target_distracting, eligible_sources, EFFECT
from services.combat_source_maneuver_service import apply_goading, tick_source_maneuvers, GOADING
from services.combat_condition_duration_service import tick_enemy_conditions


def battle():
    return CombatState(id='battle', current_turn_index=0,
        turn_order=[{'character_id': 'a'}, {'character_id': 'b'}], turn_states={})


def test_openings_consume_on_same_event_with_no_banked_advantage_and_keep_own_source():
    combat = battle()
    target = {'id': 'target', 'conditions': ['poisoned'], 'condition_durations': {'poisoned': 5}}
    for source in ('b', 'a', 'c'):
        apply_distracting(target, source_id=source, combat=combat)
    target = json.loads(json.dumps(target, sort_keys=True))
    assert set(eligible_sources(target, 'a', combat=combat)) == {'b', 'c'}
    assert consume_target_distracting(target, 'a', combat=combat)
    assert set(target['condition_durations'][EFFECT]['sources']) == {'a'}
    assert not consume_target_distracting(target, 'a', combat=combat)
    assert consume_target_distracting(target, 'enemy', combat=combat)
    assert not consume_target_distracting(target, 'another', combat=combat)
    assert target == {'id': 'target', 'conditions': ['poisoned'], 'condition_durations': {'poisoned': 5}}


def test_expiry_uses_source_start_and_never_target_end_or_global_round():
    combat = battle()
    target = {'id': 'target', 'conditions': [], 'condition_durations': {}}
    apply_distracting(target, source_id='a', combat=combat)
    apply_goading(target, source_id='a', combat=combat)
    tick_enemy_conditions(target)
    tick_source_maneuvers(target, combat_id='battle', source_id='a')
    assert target['condition_durations'][EFFECT]['sources']['a']['turn_starts'] == 1
    assert target['condition_durations'][GOADING]['sources']['a']['turn_ends'] == 1
    assert not tick_source_maneuvers(target, combat_id='battle', source_id='b', phase='start')
    assert not tick_source_maneuvers(target, combat_id='other', source_id='a', phase='start')
    assert tick_source_maneuvers(target, combat_id='battle', source_id='a', phase='start')
    assert 'distracted' not in target['conditions'] and 'goaded' in target['conditions']
    assert not tick_source_maneuvers(target, combat_id='battle', source_id='a', phase='start')
    tick_source_maneuvers(target, combat_id='battle', clear=True)
    assert not target['conditions'] and not target['condition_durations']


def test_out_of_turn_application_expires_at_next_source_start_and_old_combat_does_not_apply():
    combat = battle()
    target = {'id': 'target'}
    apply_distracting(target, source_id='b', combat=combat)
    different = battle()
    different.id = 'different'
    assert not consume_target_distracting(target, 'a', combat=different)
    assert not consume_target_distracting(target, None, combat=combat)
    assert eligible_sources(target, 'a', combat=combat) == ['b']
    tick_source_maneuvers(target, combat_id='battle', source_id='b', phase='start')
    assert not eligible_sources(target, 'a', combat=combat)
