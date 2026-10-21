import json

from models import CombatState
from services.combat_source_maneuver_service import apply_goading, goading_disadvantage, tick_source_maneuvers, GOADING
from services.combat_condition_duration_service import tick_enemy_conditions


def test_latest_goading_source_is_stable_after_json_key_reordering_and_expires_by_source():
    combat = CombatState(id='battle', current_turn_index=0,
        turn_order=[{'character_id': 'z-last'}, {'character_id': 'a-first'}], turn_states={})
    target = {'id': 'victim', 'conditions': ['poisoned'], 'condition_durations': {'poisoned': 5}}
    apply_goading(target, source_id='a-first', combat=combat)
    apply_goading(target, source_id='z-last', combat=combat)
    target = json.loads(json.dumps(target, sort_keys=True))
    assert not goading_disadvantage(target, 'z-last')
    assert goading_disadvantage(target, 'a-first')
    assert not tick_source_maneuvers(target, combat_id='other-battle', source_id='z-last')
    tick_enemy_conditions(target)
    assert target['condition_durations'][GOADING]['sources']['z-last']['turn_ends'] == 2
    tick_source_maneuvers(target, combat_id='battle', source_id='z-last')
    assert not goading_disadvantage(target, 'z-last')
    tick_source_maneuvers(target, combat_id='battle', source_id='z-last')
    assert goading_disadvantage(target, 'z-last')
    assert not goading_disadvantage(target, 'a-first')
    tick_source_maneuvers(target, combat_id='battle', source_id='a-first')
    assert not goading_disadvantage(target, 'unrelated')
    assert target['conditions'] == ['poisoned']


def test_explicit_cleanup_clears_only_this_effect():
    combat = CombatState(id='battle', current_turn_index=0, turn_order=[{'character_id': 'source'}], turn_states={})
    target = {'id': 'target', 'conditions': ['prone'], 'condition_durations': {'unrelated': 8}}
    apply_goading(target, source_id='source', combat=combat)
    tick_source_maneuvers(target, combat_id='battle', clear=True)
    assert target == {'id': 'target', 'conditions': ['prone'], 'condition_durations': {'unrelated': 8}}
