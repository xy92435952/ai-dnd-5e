from types import SimpleNamespace

from services.combat_condition_duration_service import (
    expire_turn_start_conditions,
    tick_character_conditions,
    tick_enemy_conditions,
)


def test_tick_character_conditions_removes_expired_condition():
    char = SimpleNamespace(
        conditions=["poisoned", "blinded"],
        condition_durations={"poisoned": 1, "blinded": 2},
        class_resources={
            "condition_sources": {
                "poisoned": [{"caster_id": "caster-1"}],
                "blinded": [{"caster_id": "caster-2"}],
            },
        },
    )

    removed = tick_character_conditions(char)

    assert removed == ["poisoned"]
    assert char.conditions == ["blinded"]
    assert char.condition_durations == {"blinded": 1}
    assert char.class_resources["condition_sources"] == {
        "blinded": [{"caster_id": "caster-2"}],
    }


def test_tick_enemy_conditions_updates_enemy_dict():
    enemy = {
        "conditions": ["restrained", "frightened"],
        "condition_durations": {"restrained": 1, "frightened": 3},
        "condition_sources": {
            "restrained": [{"caster_id": "caster-1"}],
            "frightened": [{"caster_id": "caster-2"}],
        },
    }

    removed = tick_enemy_conditions(enemy)

    assert removed == ["restrained"]
    assert enemy["conditions"] == ["frightened"]
    assert enemy["condition_durations"] == {"frightened": 2}
    assert enemy["condition_sources"] == {
        "frightened": [{"caster_id": "caster-2"}],
    }


def test_shield_cast_on_own_turn_survives_end_until_next_start():
    char = SimpleNamespace(conditions=["shield_spell", "poisoned"], class_resources={},
        condition_durations={"shield_spell": {"rounds": 1, "expires_on": "turn_start",
            "applied_turn_token": "1:0:hero"}, "poisoned": 1})
    # A restored save may not have a recorded turn start. Do not erase a
    # reaction cast in that very turn when the start is initialized lazily.
    assert expire_turn_start_conditions(char, turn_token="1:0:hero") == []
    assert tick_character_conditions(char) == ["poisoned"]
    assert char.conditions == ["shield_spell"]
    assert expire_turn_start_conditions(char, turn_token="2:0:hero") == ["shield_spell"]
    assert not char.conditions and not char.condition_durations
    assert expire_turn_start_conditions(char, turn_token="2:0:hero") == []


def test_legacy_shield_uses_start_boundary_and_rest_removes_new_duration():
    legacy = SimpleNamespace(conditions=["shield_spell"], condition_durations={"shield_spell": 1}, class_resources={})
    assert tick_character_conditions(legacy) == []
    assert expire_turn_start_conditions(legacy, turn_token="2:0:hero") == ["shield_spell"]
    rested = SimpleNamespace(conditions=["shield_spell"], class_resources={},
        condition_durations={"shield_spell": {"rounds": 1, "expires_on": "turn_start"}})
    assert tick_character_conditions(rested, elapsed_rounds=600) == ["shield_spell"]


def test_shield_adds_once_to_direct_and_shared_attack_ac():
    from services.dnd_rules import roll_attack
    from services.combat_service import CombatService
    attacker = {"attack_bonus": 5}
    defender = {"ac": 14}
    for _ in range(2):
        direct = roll_attack({"derived": attacker}, {"derived": defender, "conditions": ["shield_spell"]},
            d20_roller=lambda _: {"total": 12, "rolls": [12]})
        assert direct["target_ac"] == 19 and direct["hit"] is False
        shared = CombatService.resolve_melee_attack(attacker, defender, target_conditions=["shield_spell"])
        assert shared.attack_roll["target_ac"] == 19
    assert defender == {"ac": 14}
