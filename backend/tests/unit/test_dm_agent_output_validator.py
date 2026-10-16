from services.graphs.dm_agent_utils import validate_dm_output_adjudication


def test_explicit_movement_corrects_known_id_and_drops_wrong_id_for_unknown_destination():
    import json
    from copy import deepcopy
    state = {"game_state": json.dumps({"location_graph_context": {
        "current": {"location_id": "mine", "name": "旧矿道"},
        "exits": [{"location_id": "camp", "name": "营地"}],
    }})}
    for destination, expected in (("营地", "camp"), ("矿工区入口", None), ("旧矿道", "mine")):
        vibe = {"location": destination, "location_id": "mine"}
        data = {"action_type": "movement", "narrative": "已抵达目的地。", "state_delta": {"scene_vibe": deepcopy(vibe)},
                "campaign_delta": {"scene_vibe": deepcopy(vibe)}}
        result, warnings = validate_dm_output_adjudication(data, state)
        assert result["campaign_delta"]["scene_vibe"].get("location_id") == expected
        assert result["state_delta"]["scene_vibe"].get("location_id") == expected
        assert result["narrative"] == "已抵达目的地。"
        assert bool(warnings) is (destination != "旧矿道")
    # A display-name update without an explicit transition is not movement.
    result, _ = validate_dm_output_adjudication({"action_type": "dialogue", "state_delta": {},
        "campaign_delta": {"scene_vibe": {"location": "矿道里", "location_id": "mine"}}}, state)
    assert result["campaign_delta"]["scene_vibe"]["location_id"] == "mine"


def test_pending_check_defers_scene_campaign_loot_and_future_effect_fields():
    data = {
        "needs_check": {"required": True, "check_type": "运动", "dc": 20},
        "state_delta": {"scene_advance": True, "new_scene_hint": "vault", "loot_discoveries": [{"id":"gem"}], "future_effect":{"open":True}},
        "campaign_delta": {"quest_updates":[{"quest":"open gate","status":"completed"}],"world_flags_set":{"gate_open":True}},
    }
    repaired, warnings = validate_dm_output_adjudication(data)
    assert warnings
    assert not any(repaired["state_delta"].values())
    assert repaired["campaign_delta"] == {}
    assert repaired["needs_check"]["required"] is True


def test_pending_campaign_effects_are_blocked_even_without_state_delta():
    repaired, _ = validate_dm_output_adjudication({
        "needs_check":{"required":True},"campaign_delta":{"world_flags_set":{"open":True}},
    })
    assert repaired["campaign_delta"] == {}


def test_validator_removes_mechanical_outcomes_while_check_is_pending():
    data = {
        "needs_check": {"required": True, "check_type": "隐匿", "dc": 14},
        "state_delta": {
            "characters": [{"id": "c1", "hp_change": -3}],
            "enemies": [{"id": "e1", "hp_change": -5}],
            "gold_changes": [{"id": "c1", "amount": 20}],
            "trap_updates": [{"id": "wire", "status": "discovered"}],
            "trap_triggers": [{"target_character_id": "c1", "trap": {"name": "Dart"}}],
            "trap_attacks": [{"target_character_id": "c1", "trap": {"name": "Blade"}}],
            "trap_disarms": [{"actor_character_id": "c1", "trap": {"name": "Wire"}}],
            "combat_trigger": True,
            "combat_end": True,
        },
        "ai_turns": [{"actor_id": "e1"}],
    }

    repaired, warnings = validate_dm_output_adjudication(data, {"combat_active": False})

    assert warnings
    assert repaired["state_delta"]["characters"] == []
    assert repaired["state_delta"]["enemies"] == []
    assert repaired["state_delta"]["gold_changes"] == []
    assert repaired["state_delta"]["trap_updates"] == []
    assert repaired["state_delta"]["trap_triggers"] == []
    assert repaired["state_delta"]["trap_attacks"] == []
    assert repaired["state_delta"]["trap_disarms"] == []
    assert repaired["state_delta"]["combat_trigger"] is False
    assert repaired["state_delta"]["combat_end"] is False
    assert repaired["ai_turns"] == []
    assert repaired["adjudication_warnings"] == warnings


def test_validator_removes_combat_trigger_when_combat_is_already_active():
    data = {
        "needs_check": {"required": False},
        "state_delta": {
            "characters": [],
            "enemies": [],
            "combat_trigger": True,
            "combat_end": False,
        },
    }

    repaired, warnings = validate_dm_output_adjudication(data, {"combat_active": True})

    assert repaired["state_delta"]["combat_trigger"] is False
    assert "already active" in warnings[0]


def test_validator_preserves_exploration_combat_trigger_with_initial_enemies():
    data = {
        "needs_check": {"required": False},
        "state_delta": {
            "characters": [],
            "enemies": [],
            "combat_trigger": True,
            "initial_enemies": [{"name": "Goblin", "hp": 7}],
            "combat_end": False,
        },
    }

    repaired, warnings = validate_dm_output_adjudication(data, {"combat_active": False})

    assert warnings == []
    assert repaired["state_delta"]["combat_trigger"] is True
    assert "adjudication_warnings" not in repaired


def test_validator_removes_enemy_delta_outside_combat_without_trigger():
    data = {
        "needs_check": {"required": False},
        "state_delta": {
            "characters": [],
            "enemies": [{"id": "e1", "hp_change": -99}],
            "combat_trigger": False,
            "combat_end": False,
        },
    }

    repaired, warnings = validate_dm_output_adjudication(data, {"combat_active": False})

    assert repaired["state_delta"]["enemies"] == []
    assert any("outside combat" in warning for warning in warnings)


def test_validator_replaces_combat_narrative_that_contradicts_backend_miss():
    data = {
        "narrative": "Your blade hits the guard cleanly and bloodies his shoulder.",
        "dice_results": [
            {
                "label": "Player attack",
                "total": 11,
                "against": "AC 15",
                "outcome": "miss",
            }
        ],
        "needs_check": {"required": False},
        "state_delta": {
            "characters": [],
            "enemies": [],
            "combat_trigger": False,
            "combat_end": False,
        },
    }

    repaired, warnings = validate_dm_output_adjudication(data, {"combat_active": True})

    assert "Player attack: miss total 11 vs AC 15" in repaired["narrative"]
    assert "hits the guard" not in repaired["narrative"]
    assert any("contradicted backend dice results" in warning for warning in warnings)
    assert repaired["adjudication_warnings"] == warnings


def test_validator_replaces_combat_narrative_that_contradicts_backend_hit():
    data = {
        "narrative": "The arrow misses and clatters against the stones.",
        "dice_results": [
            {
                "label": "Ranged attack",
                "total": 19,
                "against": "AC 14",
                "outcome": "hit",
            }
        ],
        "needs_check": {"required": False},
        "state_delta": {
            "characters": [],
            "enemies": [{"id": "g1", "hp_change": -6}],
            "combat_trigger": False,
            "combat_end": False,
        },
    }

    repaired, warnings = validate_dm_output_adjudication(data, {"combat_active": True})

    assert "Ranged attack: hit total 19 vs AC 14" in repaired["narrative"]
    assert "misses" not in repaired["narrative"]
    assert any("contradicted backend dice results" in warning for warning in warnings)


def test_validator_replaces_ai_turn_narrative_that_contradicts_backend_save():
    data = {
        "narrative": "The spell flashes across the room.",
        "dice_results": [],
        "needs_check": {"required": False},
        "state_delta": {
            "characters": [],
            "enemies": [],
            "combat_trigger": False,
            "combat_end": False,
        },
        "ai_turns": [
            {
                "actor_id": "enemy-mage",
                "narrative": "You fail the save and stagger under the curse.",
                "dice_results": [
                    {
                        "label": "Wizard wisdom save",
                        "total": 17,
                        "against": "DC 13",
                        "outcome": "success",
                    }
                ],
                "state_delta": {"characters": [], "enemies": []},
            }
        ],
    }

    repaired, warnings = validate_dm_output_adjudication(data, {"combat_active": True})

    assert "Wizard wisdom save: success total 17 vs DC 13" in repaired["ai_turns"][0]["narrative"]
    assert "fail the save" not in repaired["ai_turns"][0]["narrative"]
    assert any("AI combat narrative" in warning for warning in warnings)


def test_validator_keeps_combat_narrative_when_it_matches_backend_dice():
    data = {
        "narrative": "The spear misses as you twist behind the broken pillar.",
        "dice_results": [
            {
                "label": "Enemy attack",
                "total": 9,
                "against": "AC 16",
                "outcome": "miss",
            }
        ],
        "needs_check": {"required": False},
        "state_delta": {
            "characters": [],
            "enemies": [],
            "combat_trigger": False,
            "combat_end": False,
        },
    }

    repaired, warnings = validate_dm_output_adjudication(data, {"combat_active": True})

    assert repaired["narrative"] == "The spear misses as you twist behind the broken pillar."
    assert warnings == []
    assert "adjudication_warnings" not in repaired
