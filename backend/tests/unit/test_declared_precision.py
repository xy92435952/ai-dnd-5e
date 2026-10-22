from types import SimpleNamespace

import pytest

from services.combat_attack_service import resolve_melee_attack
from services.combat_ready_precision_service import ready_precision_choice


@pytest.mark.parametrize('mode', ['hit', 'miss', 'fumble', 'critical', 'forced_crit', 'advantage', 'disadvantage'])
def test_precision_changes_hit_before_damage_without_replacing_d20(combat_server_dice, mode):
    rolls = [1] if mode == 'fumble' else [20] if mode == 'critical' else [10, 11]
    combat_server_dice(d20=rolls, damage=[3])
    attack = resolve_melee_attack({'attack_bonus': 5, 'hit_die': 8, 'ability_modifiers': {'str': 3}},
        {'ac': 30 if mode == 'miss' else 20}, target_conditions=['paralyzed'] if mode == 'forced_crit' else [],
        advantage=mode == 'advantage', disadvantage=mode == 'disadvantage',
        precision_attack={'name': 'precision', 'die': '1d10', 'roll': 6, 'spent': True})
    roll = attack.attack_roll
    assert roll['attack_total'] == roll['precision_attack']['original_total'] + 6
    assert roll['d20'] == (11 if mode in {'advantage', 'forced_crit'} else rolls[0])
    assert roll['hit'] == (mode not in {'miss', 'fumble'})
    assert roll['is_crit'] == (mode in {'critical', 'forced_crit'})
    assert attack.damage == (0 if mode in {'miss', 'fumble'} else 9 if mode in {'critical', 'forced_crit'} else 6)
    if mode in {'advantage', 'disadvantage'}: assert roll['other_roll'] in {10, 11}


def test_ready_does_not_stack_precision_with_a_paid_feint():
    actor = SimpleNamespace(id='actor', char_class='Fighter', subclass='Battle Master', level=10,
        class_resources={'maneuvers_known': ['precision'], 'superiority_dice_remaining': 3},
        condition_durations={'feinting_attack': {'combat_id': 'battle', 'turn_token': '1:0:actor',
            'target_id': 'target', 'maneuver': {'name': 'feinting', 'die': '1d10'}}})
    combat = SimpleNamespace(id='battle', round_number=1, current_turn_index=0, turn_states={},
        turn_order=[{'character_id': 'actor'}])
    chosen, reason = ready_precision_choice(actor, combat, {'attack_maneuver': 'precision', 'target_id': 'target'})
    assert not chosen and '佯攻' in reason
    assert actor.class_resources['superiority_dice_remaining'] == 3
