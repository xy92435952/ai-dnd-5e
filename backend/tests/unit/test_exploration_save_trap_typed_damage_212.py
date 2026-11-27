"""A save-based trap applies resistance to the already-saved damage once."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from services.exploration_rules_service import (
    apply_trap_resolution_to_target, preview_trap_damage, resolve_trap_trigger,
)


def test_frozen_half_save_and_forecast_use_one_typed_resistance():
    target = {"id": "ward", "name": "Ward", "hp_current": 20, "derived": {}, "conditions": []}
    trap = {"id": "furnace", "save_dc": 15, "damage_type": "火焰", "damage_dice": "2d6"}
    rolled = resolve_trap_trigger(trap, target,
        d20_roller=lambda _: {"rolls": [20], "total": 20},
        damage_roller=lambda _: {"rolls": [6, 5], "total": 11})
    original = deepcopy(rolled)
    target_before = deepcopy(target)

    assert preview_trap_damage(target, rolled)["damage"] == 5
    assert preview_trap_damage(target, rolled, assume_resistance=True)["damage"] == 2
    assert target == target_before and rolled == original

    target["conditions"] = ["fire_resistance"]
    assert preview_trap_damage(target, rolled, assume_resistance=True)["damage"] == 2
    done = apply_trap_resolution_to_target(rolled, target, trap=trap)
    assert done["rolled_damage"] == 11 and done["damage_after_save"] == 5 and done["final_damage"] == 2
    assert done["save"] == rolled["save"] and done["damage_roll"] == rolled["damage_roll"]
    assert done["damage_application"]["damage"] == 2 and target["hp_current"] == 18
    assert done["resistance_applied"] and rolled == original


@pytest.mark.parametrize("derived,frozen,before,with_resistance", [
    ({"immunities": ["cold"]}, 5, 0, 0),
    ({"vulnerabilities": ["cold"]}, 5, 10, 4),
    ({"vulnerabilities": ["cold"]}, 0, 0, 0),
])
def test_trap_forecast_retains_same_defenses_and_explicit_saved_zero(
        derived, frozen, before, with_resistance):
    target = SimpleNamespace(derived=derived, conditions=[], char_class="Wizard")
    rolled = {"damage_type": "cold", "rolled_damage": 11, "final_damage": frozen}

    assert preview_trap_damage(target, rolled)["damage"] == before
    assert preview_trap_damage(target, rolled, assume_resistance=True)["damage"] == with_resistance
    assert target.conditions == [] and rolled["final_damage"] == frozen


def test_unknown_trap_origin_does_not_gain_nonmagical_resistance():
    target = {"hp_current": 20, "conditions": ["stoneskin"]}
    rolled = {"damage_type": "piercing", "rolled_damage": 6, "final_damage": 6}
    preview = preview_trap_damage(target, rolled)
    assert preview["damage"] == 6 and preview["components"][0]["unverified_origin_damage"] == 6

    result = apply_trap_resolution_to_target(rolled, target)
    assert result["damage_resolution_components"] == preview["components"]
    assert result["final_damage"] == 6 and target["hp_current"] == 14
