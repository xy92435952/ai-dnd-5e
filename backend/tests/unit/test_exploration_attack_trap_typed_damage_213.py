"""Keep an attack trap's frozen attack and damage through typed settlement."""

from copy import deepcopy

import pytest

from services.exploration_rules_service import (
    apply_trap_attack_to_target,
    apply_trap_resolution_to_target,
    preview_trap_damage,
    resolve_trap_attack,
)


def test_attack_trap_preview_does_not_change_its_critical_hit_and_conditions():
    target = {'id': 'ward', 'name': 'Ward', 'hp_current': 20, 'derived': {'ac': 15},
              'conditions': ['fire_resistance']}
    trap = {'id': 'furnace-lance', 'attack_bonus': 4, 'damage_dice': '1d8',
            'damage_type': 'fire', 'conditions_on_hit': ['prone']}
    calls = []

    def damage(notation):
        calls.append(notation)
        return {'notation': notation, 'rolls': [7], 'total': 7}

    snapshot = deepcopy(target)
    resolution = resolve_trap_attack(
        trap, target, d20_roller=lambda _: {'rolls': [20], 'total': 20}, damage_roller=damage,
    )
    original = deepcopy(resolution)
    assert resolution['attack']['target_ac'] == 15 and resolution['attack']['is_crit']
    assert resolution['final_damage'] == 7 and calls == ['1d8']
    assert preview_trap_damage(target, resolution)['damage'] == 3
    assert preview_trap_damage(target, resolution, assume_resistance=True)['damage'] == 3
    assert target == snapshot and resolution == original

    result = apply_trap_resolution_to_target(resolution, target, trap=trap)

    assert result['attack'] == original['attack'] and result['damage_roll'] == original['damage_roll']
    assert result['hit'] is True and result['damage_before_resistance'] == 7
    assert result['final_damage'] == 3 and result['resistance_applied']
    assert result['hp_before'] == 20 and result['hp_after'] == target['hp_current'] == 17
    assert result['conditions_added'] == ['prone'] and target['conditions'] == ['fire_resistance', 'prone']
    assert 'damage_after_save' not in result and 'feather_fall' not in result
    assert resolution == original and calls == ['1d8']


@pytest.mark.parametrize('origin, expected, known', [
    ({}, 5, False),
    ({'magical': 'false'}, 5, False),
    ({'magical': False}, 2, True),
    ({'magical': True}, 5, True),
])
def test_attack_trap_wrapper_keeps_magical_origin_unknown_unless_authored(origin, expected, known):
    target = {'id': 'ward', 'hp_current': 20, 'derived': {'ac': 15}, 'conditions': ['stoneskin']}
    trap = {'id': 'lance', 'attack_bonus': 4, 'damage_dice': '1d6', 'damage_type': 'piercing', **origin}

    result = apply_trap_attack_to_target(trap, target,
        d20_roller=lambda _: {'rolls': [12], 'total': 12},
        damage_roller=lambda _: {'rolls': [5], 'total': 5})

    assert result['attack']['attack_total'] == 16 and result['rolled_damage'] == 5
    assert result['final_damage'] == expected and target['hp_current'] == 20 - expected
    assert ('magical' in result) == known
    if not known:
        assert result['damage_resolution_components'][0]['unverified_origin_damage'] == 5
