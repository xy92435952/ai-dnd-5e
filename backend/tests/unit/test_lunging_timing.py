from types import SimpleNamespace

import pytest

from services.combat_attack_maneuver_service import validate_declared_maneuver
from services.combat_attack_roll_service import CombatAttackRollError
from services.combat_reaction_attack_maneuver_service import launch_options
from services.combat_ready_precision_service import ready_maneuver_choice


def state(*, own_turn=True):
    actor = SimpleNamespace(id='actor', char_class='Fighter', subclass='Battle Master', level=10,
        class_resources={'maneuvers_known': ['lunging', 'precision'], 'superiority_dice_remaining': 2},
        equipment={'weapons': [{'name': 'Longsword', 'equipped': True}]}, condition_durations={})
    combat = SimpleNamespace(id='battle', current_turn_index=0 if own_turn else 1, round_number=1,
        turn_order=[{'character_id': 'actor'}, {'character_id': 'other'}], turn_states={},
        entity_positions={'actor': {'x': 5, 'y': 5}, 'target': {'x': 7, 'y': 5}})
    return actor, combat


@pytest.mark.parametrize('own_turn,ranged', [(False, False), (True, True)])
def test_lunging_rejects_wrong_turn_or_attack_without_paying(own_turn, ranged):
    actor, combat = state(own_turn=own_turn)
    with pytest.raises(CombatAttackRollError):
        validate_declared_maneuver(actor, 'lunging', is_ranged=ranged, combat=combat)
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert 'lunging' not in [option['attack_maneuver'] for option in launch_options(actor, combat,
        reaction_type='ready_attack', target_id='target', is_ranged=ranged)]


def test_only_single_lunging_attack_can_reach_far_target():
    actor, combat = state()
    validate_declared_maneuver(actor, 'lunging', is_ranged=False, combat=combat)
    options = launch_options(actor, combat, reaction_type='ready_attack', target_id='target')
    assert [option['attack_maneuver'] for option in options] == ['lunging']
    combat.entity_positions['target']['x'] = 8
    assert launch_options(actor, combat, reaction_type='ready_attack', target_id='target') == []
    from services.combat_ammunition_service import character_melee_reach
    assert character_melee_reach(actor) == 5 and actor.class_resources['superiority_dice_remaining'] == 2


def test_ready_default_lunge_revalidates_turn_and_resources_at_release():
    actor, combat = state()
    ready = {'target_id': 'target', 'attack_maneuver': 'lunging'}
    assert ready_maneuver_choice(actor, combat, ready) == ('lunging', None)
    combat.current_turn_index = 1
    selected, reason = ready_maneuver_choice(actor, combat, ready)
    assert selected is None and '自己' in reason
    combat.current_turn_index = 0
    actor.class_resources['superiority_dice_remaining'] = 0
    assert ready_maneuver_choice(actor, combat, ready)[0] is None
