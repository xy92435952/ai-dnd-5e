from types import SimpleNamespace

import pytest

from services.combat_resistance_service import resolve_incoming_damage


@pytest.mark.parametrize("reaction,prevention,expected", [
    (None, 0, 13), ("cutting_words_damage", 3, 12), ("uncanny_dodge", 6, 6),
])
def test_typed_weapon_and_rider_damage_resist_after_reaction(reaction, prevention, expected):
    actor = SimpleNamespace(char_class="Barbarian", conditions=[], class_resources={"raging": True},
        derived={"vulnerabilities": ["fire"]})
    pending = {"damage_basis": "raw_v1", "events": [{"damage": 15, "damage_type": "slashing",
        "damage_components": [{"damage": 11, "damage_type": "slashing"}, {"damage": 4, "damage_type": "fire"}]}]}
    # Rage reduces physical damage, while the fire rider retains its own type.
    assert resolve_incoming_damage(actor, pending, reaction_type=reaction, damage_prevented=prevention) == expected


def test_rage_and_vulnerability_apply_in_order_without_stacking_resistance():
    actor = SimpleNamespace(char_class="Barbarian", conditions=["slashing_resistance"],
        class_resources={"raging": True}, derived={"vulnerabilities": ["slashing"]})
    pending = {"damage_basis": "raw_v1", "events": [{"damage": 11, "damage_type": "slashing"}]}
    assert resolve_incoming_damage(actor, pending) == 10
