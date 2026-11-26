"""Approval and defaults for authored non-damaging Recharge displacement."""
import pytest

from services.combat_ai_options import build_decision_options, select_decision
from services.combat_ai_role_decision_service import apply_tactical_role_decision
from services.game_combat_setup_service import build_enemy_from_module


def _field(ability_overrides=None):
    authored = {
        "name": "Cliff Surge",
        "recharge": "5-6",
        "area": "15-foot cone",
        "saving_throw": "Strength",
        "save_dc": 14,
        "push_distance_ft": 10,
        "description": "Targets can be pushed 10 feet.",
        **(ability_overrides or {}),
    }
    actor = build_enemy_from_module({
        "name": "Cliff Warden",
        "hp": 32,
        "recharge_abilities": [authored],
        "actions": [{"name": "Slam", "type": "melee_attack", "damage_dice": "1d6"}],
    }, authored_physical=True)
    near = {"id": "near", "name": "Near", "hp_current": 25, "hp_max": 25}
    far = {"id": "far", "name": "Far", "hp_current": 28, "hp_max": 28}
    positions = {
        actor["id"]: {"x": 1, "y": 1, "z": 20},
        near["id"]: {"x": 3, "y": 1, "z": 20},
        far["id"]: {"x": 6, "y": 1, "z": 20},
    }
    return actor, [near, far], positions


def _plans(actor, targets, positions, *, grid_data=None):
    return build_decision_options(
        actor=actor, actor_is_enemy=True, all_characters=targets, all_enemies=[actor],
        positions=positions, grid_data=grid_data,
    )


def test_authored_displacement_without_damage_is_the_native_planner_fallback():
    actor, targets, positions = _field()
    saved = actor["recharge_abilities"][0]
    assert saved["area"] == "15-foot cone"
    assert saved["saving_throw"] == "Strength"
    assert saved["push_distance_ft"] == 10
    assert "damage_dice" not in saved

    options = _plans(actor, targets, positions)
    assert [option["target_id"] for option in options if option["action_type"] == "special"] == ["near"]
    chosen = select_decision(options, fallback=True)
    assert chosen["action_name"] == "Cliff Surge"
    assert chosen["target_id"] == "near"
    assert chosen["_planned"] is True
    assert chosen["_fallback"] is True


@pytest.mark.parametrize("role", ["controller", "striker"])
def test_authored_pure_recharge_visible_to_legacy_roles(role):
    actor, targets, positions = _field()
    actor["tactical_role"] = role
    decision = apply_tactical_role_decision(
        actor=actor, decision={"action_type": "attack", "target_id": "far"},
        all_characters=targets, all_enemies=[actor], positions=positions,
    )
    assert decision["action_type"] == "special"
    assert decision["action_name"] == "Cliff Surge"
    assert decision["target_id"] == "near"


@pytest.mark.parametrize("overrides", [
    {"available": False},
    {"area": None, "description": "Push 60 feet."},
    {"push_distance_ft": 0},
    {"push_distance_ft": 4},
    {"push_distance_ft": True},
    {"push_distance_ft": 5.7},
    {"pull_distance_ft": 15},
    {"save_dc": 0},
    {"save_dc": "15.5"},
    {"saving_throw": "strong attack"},
])
def test_planner_offers_only_usable_displacement_options(overrides):
    actor, targets, positions = _field(overrides)
    options = _plans(actor, targets, positions)
    assert all(option["action_type"] != "special" for option in options)


def test_displacement_anchor_must_be_on_the_authored_line_and_visible():
    actor, targets, positions = _field({"area": "20尺直线"})
    positions["far"] = {"x": 3, "y": 2, "z": 20}  # In range, off the project line.
    assert [option["target_id"] for option in _plans(actor, targets, positions)
            if option["action_type"] == "special"] == ["near"]
    grid = {"2_1": {"terrain": "wall"}}
    assert all(option["action_type"] != "special" for option in _plans(actor, targets, positions, grid_data=grid))
    decision = apply_tactical_role_decision(
        actor=actor, decision={"action_type": "attack", "target_id": "near"},
        all_characters=targets, all_enemies=[actor], positions=positions, grid_data=grid,
    )
    assert decision["action_type"] == "attack"
