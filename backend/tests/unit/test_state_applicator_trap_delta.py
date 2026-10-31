import json

import pytest

from models.character import Character
from models.session import CombatState, Session
from services.state_applicator import StateApplicator


class FakeDb:
    def __init__(self):
        self.added = []

    def add(self, item):
        self.added.append(item)


@pytest.mark.asyncio
async def test_state_applicator_records_scene_trap_update():
    session = Session(
        id="session-1",
        module_id="module-1",
        current_scene="Crypt Hall",
        game_state={},
    )
    applicator = StateApplicator(FakeDb())
    result = {
        "action_type": "investigation",
        "narrative": "You spot a tripwire near the third flagstone.",
        "state_delta": {
            "trap_updates": [
                {
                    "id": "tripwire-1",
                    "name": "Tripwire",
                    "status": "discovered",
                    "armed": True,
                    "notes": "Third flagstone in Crypt Hall",
                    "source": "passive_perception",
                }
            ]
        },
    }

    await applicator.apply(
        session,
        json.dumps(result),
        characters=[],
    )

    assert session.game_state["trap_states"]["tripwire-1"] == {
        "id": "tripwire-1",
        "name": "Tripwire",
        "scene_id": "Crypt Hall",
        "armed": True,
        "status": "discovered",
        "hidden": False,
        "discovered": True,
        "notes": "Third flagstone in Crypt Hall",
        "source": "passive_perception",
    }


@pytest.mark.asyncio
async def test_state_applicator_trap_update_resets_and_removes_existing_state():
    session = Session(
        id="session-1",
        module_id="module-1",
        current_scene="Crypt Hall",
        game_state={
            "trap_states": {
                "tripwire-1": {
                    "id": "tripwire-1",
                    "name": "Tripwire",
                    "scene_id": "Crypt Hall",
                    "triggered": True,
                    "disarmed": True,
                    "last_target_id": "char-1",
                }
            }
        },
    )
    applicator = StateApplicator(FakeDb())

    await applicator.apply(
        session,
        json.dumps({
            "narrative": "The mechanism resets.",
            "state_delta": {
                "trap_updates": [{"id": "tripwire-1", "status": "reset"}]
            },
        }),
        characters=[],
    )

    trap_state = session.game_state["trap_states"]["tripwire-1"]
    assert trap_state["armed"] is True
    assert trap_state["disarmed"] is False
    assert trap_state["triggered"] is False
    assert trap_state["disabled"] is False
    assert trap_state["last_target_id"] == "char-1"

    await applicator.apply(
        session,
        json.dumps({
            "narrative": "The wire is gone.",
            "state_delta": {
                "trap_updates": [{"id": "tripwire-1", "status": "removed"}]
            },
        }),
        characters=[],
    )

    assert "tripwire-1" not in session.game_state["trap_states"]


@pytest.mark.asyncio
async def test_state_applicator_applies_trap_trigger_delta(monkeypatch):
    session = Session(
        id="session-1",
        module_id="module-1",
        game_state={},
    )
    character = Character(
        id="char-1",
        name="Scout",
        race="Human",
        char_class="Rogue",
        level=1,
        background="Urchin",
        ability_scores={"str": 8, "dex": 16, "con": 12, "int": 14, "wis": 10, "cha": 10},
        derived={
            "hp_max": 9,
            "ability_modifiers": {"dex": 3},
            "saving_throws": {"dex": 3},
            "proficiency_bonus": 2,
        },
        hp_current=9,
        conditions=[],
    )

    def fake_apply_trap_trigger_to_target(resolution, target, *, trap):
        target.hp_current = 4
        target.conditions = ["prone"]
        return {
            "trap_id": trap["id"],
            "name": trap["name"],
            "target_id": target.id,
            "target_name": target.name,
            "save_ability": "dex",
            "save_dc": 14,
            "save": {"d20": 7, "modifier": 3, "total": 10, "success": False},
            "saved": False,
            "damage_dice": "2d6",
            "damage_type": "piercing",
            "damage_roll": {"rolls": [2, 3], "total": 5},
            "rolled_damage": 5,
            "half_on_save": True,
            "final_damage": 5,
            "conditions_applied": ["prone"],
            "conditions_added": ["prone"],
            "mutates_hp": True,
            "hp_before": 9,
            "hp_after": 4,
        }

    monkeypatch.setattr(
        "services.state_applicator.apply_trap_resolution_to_target",
        fake_apply_trap_trigger_to_target,
    )
    applicator = StateApplicator(FakeDb())
    result = {
        "action_type": "investigation",
        "narrative": "A hidden dart snaps from the wall.",
        "state_delta": {
            "trap_triggers": [
                {
                    "target_character_id": "char-1",
                    "trap": {
                        "id": "dart-wall",
                        "name": "Dart Wall",
                        "save_ability": "dex",
                        "save_dc": 14,
                        "damage_dice": "2d6",
                        "damage_type": "piercing",
                        "conditions_on_fail": ["prone"],
                    },
                }
            ]
        },
    }

    applied = await applicator.apply(
        session,
        json.dumps(result),
        characters=[character],
    )

    assert character.hp_current == 4
    assert character.conditions == ["prone"]
    assert session.game_state["trap_states"]["dart-wall"]["triggered"] is True
    assert session.game_state["trap_states"]["dart-wall"]["last_trigger"] == {
        "save_ability": "dex",
        "save_dc": 14,
        "saved": False,
        "damage": 5,
        "damage_type": "piercing",
        "conditions_added": ["prone"],
    }
    assert applied.dice_display == [
        {
            "label": "Dart Wall saving throw",
            "kind": "saving_throw",
            "ability": "dex",
            "dc": 14,
            "raw": 7,
            "modifier": 3,
            "total": 10,
            "success": False,
            "target_id": "char-1",
        },
        {
            "label": "Dart Wall damage",
            "kind": "damage",
            "damage_type": "piercing",
            "formula": "2d6",
            "rolls": [2, 3],
            "raw": 5,
            "total": 5,
            "halved": False,
            "target_id": "char-1",
        },
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("in_combat", [True, False])
async def test_state_applicator_trap_trigger_can_apply_feather_fall(in_combat):
    session = Session(
        id="session-1",
        module_id="module-1",
        combat_active=in_combat,
        game_state={},
    )
    session.combat_state = CombatState(
        session_id="session-1",
        turn_states={"bard-1": {}},
    )
    target = Character(
        id="char-1",
        name="Scout",
        race="Human",
        char_class="Rogue",
        level=1,
        background="Urchin",
        ability_scores={"str": 8, "dex": 16, "con": 12, "int": 14, "wis": 10, "cha": 10},
        derived={
            "hp_max": 9,
            "ability_modifiers": {"dex": 3},
            "saving_throws": {"dex": 3},
            "proficiency_bonus": 2,
        },
        hp_current=9,
        conditions=[],
        condition_durations={},
        death_saves=None,
        class_resources={},
    )
    caster = Character(
        id="bard-1",
        name="Lyra",
        race="Human",
        char_class="Bard",
        level=5,
        background="Entertainer",
        ability_scores={"str": 8, "dex": 14, "con": 12, "int": 10, "wis": 10, "cha": 18},
        derived={"hp_max": 24, "ability_modifiers": {"dex": 2}},
        hp_current=24,
        conditions=[],
        condition_durations={},
        death_saves=None,
        class_resources={},
        known_spells=["Feather Fall"],
        equipment={'gear': ['Small Feather']},
        prepared_spells=[],
        spell_slots={"1st": 1},
    )

    applicator = StateApplicator(FakeDb())
    result = {
        "action_type": "exploration",
        "narrative": "The floor gives way, but Lyra snaps out a spell.",
        "state_delta": {
            "trap_triggers": [
                {
                    "target_character_id": "char-1",
                    "feather_fall_caster_id": "bard-1",
                    "trap": {
                        "id": "pit",
                        "name": "Hidden Pit",
                        "save_ability": "dex",
                        "save_dc": 20,
                        "damage_dice": "2d6",
                        "damage_type": "fall",
                        "fall_distance_ft": 30,
                    },
                }
            ]
        },
    }

    applied = await applicator.apply(
        session,
        json.dumps(result),
        characters=[target, caster],
    )

    assert target.hp_current == 9
    if not in_combat:
        assert caster.spell_slots["1st"] == 1
        assert applied.exploration_reaction_prompt["reactor_character_id"] == caster.id
        assert not session.combat_state.turn_states["bard-1"].get("reaction_used")
        return
    assert caster.spell_slots["1st"] == 0
    assert session.combat_state.turn_states["bard-1"]["reaction_used"] is True
    trap_state = session.game_state["trap_states"]["pit"]
    assert trap_state["triggered"] is True
    assert trap_state["last_trigger"]["damage"] == 0
    assert trap_state["last_trigger"]["feather_fall"]["caster_id"] == "bard-1"
    assert trap_state["last_trigger"]["feather_fall"]["damage_prevented"] > 0
    assert "spell_slots" not in trap_state["last_trigger"]["feather_fall"]
    assert [item["kind"] for item in applied.dice_display] == [
        "saving_throw",
        "damage",
        "reaction",
    ]
    assert applied.dice_display[-1]["reaction_type"] == "feather_fall"


@pytest.mark.asyncio
async def test_state_applicator_fall_trap_creates_feather_fall_prompt_without_damage():
    session = Session(
        id="session-1",
        user_id="user-1",
        module_id="module-1",
        game_state={},
    )
    target = Character(
        id="char-1",
        name="Scout",
        race="Human",
        char_class="Rogue",
        level=1,
        background="Urchin",
        ability_scores={"str": 8, "dex": 8, "con": 12, "int": 14, "wis": 10, "cha": 10},
        derived={
            "hp_max": 9,
            "ability_modifiers": {"dex": -1},
            "saving_throws": {"dex": -1},
            "proficiency_bonus": 2,
        },
        hp_current=9,
        conditions=[],
        condition_durations={},
        death_saves=None,
        class_resources={},
    )
    caster = Character(
        id="bard-1",
        name="Lyra",
        race="Human",
        char_class="Bard",
        level=5,
        background="Entertainer",
        ability_scores={"str": 8, "dex": 14, "con": 12, "int": 10, "wis": 10, "cha": 18},
        derived={"hp_max": 24, "ability_modifiers": {"dex": 2}},
        hp_current=24,
        conditions=[],
        condition_durations={},
        death_saves=None,
        class_resources={},
        known_spells=["Feather Fall"],
        equipment={'gear': ['Small Feather']},
        prepared_spells=[],
        spell_slots={"1st": 1},
    )

    applicator = StateApplicator(FakeDb())
    result = {
        "action_type": "exploration",
        "narrative": "The floor gives way.",
        "state_delta": {
            "trap_triggers": [
                {
                    "target_character_id": "char-1",
                    "trap": {
                        "id": "pit",
                        "name": "Hidden Pit",
                        "save_ability": "dex",
                        "save_dc": 99,
                        "damage_dice": "2d6",
                        "damage_type": "fall",
                        "fall_distance_ft": 30,
                    },
                }
            ]
        },
        "player_choices": [{"text": "Keep moving"}],
    }

    applied = await applicator.apply(
        session,
        json.dumps(result),
        characters=[target, caster],
        actor_user_id="user-1",
    )

    pending = session.game_state["pending_exploration_reaction"]
    assert target.hp_current == 9
    assert caster.spell_slots["1st"] == 1
    assert "trap_states" not in session.game_state
    assert applied.dice_display == []
    assert applied.player_choices == []
    assert applied.needs_check == {"required": False}
    assert applied.exploration_reaction_prompt["reactor_character_id"] == "bard-1"
    assert pending["reactor_character_id"] == "bard-1"
    assert pending["reactor_user_id"] == "user-1"
    assert pending["target_character_id"] == "char-1"
    assert pending["trigger_actor_user_id"] == "user-1"
    assert pending["trap_resolution"]["final_damage"] > 0
    assert pending["available_reactions"][0]["type"] == "feather_fall"


@pytest.mark.asyncio
async def test_state_applicator_invalid_feather_fall_falls_back_to_trap_damage():
    session = Session(
        id="session-1",
        module_id="module-1",
        game_state={},
    )
    target = Character(
        id="char-1",
        name="Scout",
        race="Human",
        char_class="Rogue",
        level=1,
        background="Urchin",
        ability_scores={"str": 8, "dex": 8, "con": 12, "int": 14, "wis": 10, "cha": 10},
        derived={
            "hp_max": 9,
            "ability_modifiers": {"dex": -1},
            "saving_throws": {"dex": -1},
            "proficiency_bonus": 2,
        },
        hp_current=9,
        conditions=[],
        condition_durations={},
        death_saves=None,
        class_resources={},
    )
    invalid_caster = Character(
        id="rogue-1",
        name="Not A Caster",
        race="Human",
        char_class="Rogue",
        level=5,
        background="Urchin",
        ability_scores={"str": 8, "dex": 16, "con": 12, "int": 10, "wis": 10, "cha": 10},
        derived={"hp_max": 24, "ability_modifiers": {"dex": 3}},
        hp_current=24,
        conditions=[],
        condition_durations={},
        death_saves=None,
        class_resources={},
        known_spells=[],
        prepared_spells=[],
        spell_slots={},
    )

    applicator = StateApplicator(FakeDb())
    result = {
        "action_type": "exploration",
        "narrative": "The floor gives way.",
        "state_delta": {
            "trap_triggers": [
                {
                    "target_character_id": "char-1",
                    "feather_fall_caster_id": "rogue-1",
                    "trap": {
                        "id": "pit",
                        "name": "Hidden Pit",
                        "save_ability": "dex",
                        "save_dc": 99,
                        "damage_dice": "2d6",
                        "damage_type": "fall",
                        "fall_distance_ft": 30,
                    },
                }
            ]
        },
    }

    applied = await applicator.apply(
        session,
        json.dumps(result),
        characters=[target, invalid_caster],
    )

    assert target.hp_current < 9
    assert invalid_caster.spell_slots == {}
    trap_state = session.game_state["trap_states"]["pit"]
    assert trap_state["last_trigger"]["damage"] > 0
    assert "feather_fall" not in trap_state["last_trigger"]
    assert [item["kind"] for item in applied.dice_display] == ["saving_throw", "damage"]


@pytest.mark.asyncio
async def test_state_applicator_skips_disarmed_trap_trigger(monkeypatch):
    session = Session(
        id="session-1",
        module_id="module-1",
        game_state={"trap_states": {"dart-wall": {"disarmed": True}}},
    )
    character = Character(
        id="char-1",
        name="Scout",
        race="Human",
        char_class="Rogue",
        level=1,
        background="Urchin",
        ability_scores={"dex": 16},
        derived={"hp_max": 9},
        hp_current=9,
        conditions=[],
    )

    monkeypatch.setattr(
        "services.state_applicator.apply_trap_resolution_to_target",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("should not trigger")),
    )
    applicator = StateApplicator(FakeDb())
    result = {
        "action_type": "investigation",
        "narrative": "The disabled dart trap stays still.",
        "state_delta": {
            "trap_triggers": [
                {
                    "target_character_id": "char-1",
                    "trap": {"id": "dart-wall", "name": "Dart Wall"},
                }
            ]
        },
    }

    applied = await applicator.apply(
        session,
        json.dumps(result),
        characters=[character],
    )

    assert character.hp_current == 9
    assert character.conditions == []
    assert applied.dice_display == []
    assert session.game_state["trap_states"]["dart-wall"] == {"disarmed": True}


@pytest.mark.asyncio
async def test_state_applicator_applies_trap_attack_delta(monkeypatch):
    session = Session(
        id="session-1",
        module_id="module-1",
        game_state={},
    )
    character = Character(
        id="char-1",
        name="Scout",
        race="Human",
        char_class="Rogue",
        level=1,
        background="Urchin",
        ability_scores={"dex": 16},
        derived={"ac": 15, "hp_max": 9},
        hp_current=9,
        conditions=[],
    )

    def fake_apply_trap_attack_to_target(trap, target):
        target.hp_current = 5
        target.conditions = ["poisoned"]
        return {
            "trap_id": trap["id"],
            "name": trap["name"],
            "target_id": target.id,
            "target_name": target.name,
            "attack_bonus": 5,
            "attack": {
                "d20": 13,
                "attack_bonus": 5,
                "attack_total": 18,
                "target_ac": 15,
                "hit": True,
                "is_crit": False,
                "is_fumble": False,
            },
            "hit": True,
            "damage_dice": "1d8",
            "damage_type": "poison",
            "damage_roll": {"rolls": [4], "total": 4},
            "rolled_damage": 4,
            "final_damage": 4,
            "conditions_applied": ["poisoned"],
            "conditions_added": ["poisoned"],
            "mutates_hp": True,
            "hp_before": 9,
            "hp_after": 5,
        }

    monkeypatch.setattr(
        "services.state_applicator.apply_trap_attack_to_target",
        fake_apply_trap_attack_to_target,
    )
    applicator = StateApplicator(FakeDb())
    result = {
        "action_type": "investigation",
        "narrative": "A needle springs from the lock.",
        "state_delta": {
            "trap_attacks": [
                {
                    "target_character_id": "char-1",
                    "trap": {
                        "id": "needle",
                        "name": "Poison Needle",
                        "attack_bonus": 5,
                        "damage_dice": "1d8",
                        "damage_type": "poison",
                    },
                }
            ]
        },
    }

    applied = await applicator.apply(
        session,
        json.dumps(result),
        characters=[character],
    )

    assert character.hp_current == 5
    assert character.conditions == ["poisoned"]
    assert session.game_state["trap_states"]["needle"]["triggered"] is True
    assert session.game_state["trap_states"]["needle"]["last_attack"] == {
        "target_ac": 15,
        "total": 18,
        "hit": True,
        "damage": 4,
    }
    assert [item["kind"] for item in applied.dice_display] == ["attack_roll", "damage"]


@pytest.mark.asyncio
async def test_state_applicator_skips_disarmed_trap_attack(monkeypatch):
    session = Session(
        id="session-1",
        module_id="module-1",
        game_state={"trap_states": {"needle": {"disarmed": True}}},
    )
    character = Character(
        id="char-1",
        name="Scout",
        race="Human",
        char_class="Rogue",
        level=1,
        background="Urchin",
        ability_scores={"dex": 16},
        derived={"ac": 15, "hp_max": 9},
        hp_current=9,
        conditions=[],
    )

    monkeypatch.setattr(
        "services.state_applicator.apply_trap_attack_to_target",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("should not attack")),
    )
    applicator = StateApplicator(FakeDb())
    result = {
        "action_type": "investigation",
        "narrative": "The disabled needle stays still.",
        "state_delta": {
            "trap_attacks": [
                {
                    "target_character_id": "char-1",
                    "trap": {"id": "needle", "name": "Poison Needle", "attack_bonus": 5},
                }
            ]
        },
    }

    applied = await applicator.apply(
        session,
        json.dumps(result),
        characters=[character],
    )

    assert character.hp_current == 9
    assert character.conditions == []
    assert applied.dice_display == []
    assert session.game_state["trap_states"]["needle"] == {"disarmed": True}


@pytest.mark.asyncio
async def test_state_applicator_records_successful_trap_disarm(monkeypatch):
    session = Session(
        id="session-1",
        module_id="module-1",
        game_state={},
    )
    character = Character(
        id="char-1",
        name="Scout",
        race="Human",
        char_class="Rogue",
        level=1,
        background="Urchin",
        ability_scores={"dex": 16},
        derived={"ability_modifiers": {"dex": 3}, "proficiency_bonus": 2},
        hp_current=9,
        conditions=[],
    )

    def fake_resolve_trap_disarm(trap, actor):
        return {
            "trap_id": trap["id"],
            "name": trap["name"],
            "actor_id": actor.id,
            "actor_name": actor.name,
            "ability": "dex",
            "tool": "thieves' tools",
            "tool_proficient": True,
            "dc": 14,
            "d20": 12,
            "modifier": 5,
            "total": 17,
            "success": True,
            "triggered": False,
        }

    monkeypatch.setattr(
        "services.state_applicator.resolve_trap_disarm",
        fake_resolve_trap_disarm,
    )
    applicator = StateApplicator(FakeDb())
    result = {
        "action_type": "investigation",
        "narrative": "The wire slackens.",
        "state_delta": {
            "trap_disarms": [
                {
                    "actor_character_id": "char-1",
                    "trap": {"id": "wire", "name": "Tripwire", "disarm_dc": 14},
                }
            ]
        },
    }

    applied = await applicator.apply(
        session,
        json.dumps(result),
        characters=[character],
    )

    assert session.game_state["trap_states"]["wire"]["disarmed"] is True
    assert session.game_state["trap_states"]["wire"]["triggered"] is False
    assert session.game_state["trap_states"]["wire"]["last_check"] == {
        "ability": "dex",
        "tool": "thieves' tools",
        "dc": 14,
        "total": 17,
        "success": True,
    }
    assert applied.dice_display == [
        {
            "label": "Tripwire disarm check",
            "kind": "ability_check",
            "ability": "dex",
            "tool": "thieves' tools",
            "tool_proficient": True,
            "dc": 14,
            "raw": 12,
            "modifier": 5,
            "total": 17,
            "success": True,
            "triggered": False,
            "actor_id": "char-1",
            "trap_id": "wire",
        },
    ]


@pytest.mark.asyncio
async def test_state_applicator_failed_trap_disarm_triggers_trap(monkeypatch):
    session = Session(
        id="session-1",
        module_id="module-1",
        game_state={},
    )
    character = Character(
        id="char-1",
        name="Scout",
        race="Human",
        char_class="Rogue",
        level=1,
        background="Urchin",
        ability_scores={"dex": 16},
        derived={"ability_modifiers": {"dex": 3}, "proficiency_bonus": 2},
        hp_current=9,
        conditions=[],
    )

    def fake_resolve_trap_disarm(trap, actor):
        return {
            "trap_id": trap["id"],
            "name": trap["name"],
            "actor_id": actor.id,
            "actor_name": actor.name,
            "ability": "dex",
            "tool": "thieves' tools",
            "tool_proficient": True,
            "dc": 15,
            "d20": 4,
            "modifier": 5,
            "total": 9,
            "success": False,
            "triggered": True,
        }

    def fake_apply_trap_trigger_to_target(resolution, target, *, trap):
        target.hp_current = 6
        target.conditions = ["poisoned"]
        return {
            "trap_id": trap["id"],
            "name": trap["name"],
            "target_id": target.id,
            "target_name": target.name,
            "save_ability": "dex",
            "save_dc": 15,
            "save": {"d20": 6, "modifier": 3, "total": 9, "success": False},
            "saved": False,
            "damage_dice": "1d6",
            "damage_type": "poison",
            "damage_roll": {"rolls": [3], "total": 3},
            "rolled_damage": 3,
            "half_on_save": True,
            "final_damage": 3,
            "conditions_applied": ["poisoned"],
            "conditions_added": ["poisoned"],
            "mutates_hp": True,
            "hp_before": 9,
            "hp_after": 6,
        }

    monkeypatch.setattr(
        "services.state_applicator.resolve_trap_disarm",
        fake_resolve_trap_disarm,
    )
    monkeypatch.setattr(
        "services.state_applicator.apply_trap_resolution_to_target",
        fake_apply_trap_trigger_to_target,
    )
    applicator = StateApplicator(FakeDb())
    result = {
        "action_type": "investigation",
        "narrative": "The needle fires.",
        "state_delta": {
            "trap_disarms": [
                {
                    "actor_character_id": "char-1",
                    "trap": {
                        "id": "needle",
                        "name": "Poison Needle",
                        "disarm_dc": 15,
                        "save_dc": 15,
                        "damage_dice": "1d6",
                        "damage_type": "poison",
                    },
                }
            ]
        },
    }

    applied = await applicator.apply(
        session,
        json.dumps(result),
        characters=[character],
    )

    assert character.hp_current == 6
    assert character.conditions == ["poisoned"]
    assert session.game_state["trap_states"]["needle"]["disarmed"] is False
    assert session.game_state["trap_states"]["needle"]["triggered"] is True
    assert [item["kind"] for item in applied.dice_display] == [
        "ability_check",
        "saving_throw",
        "damage",
    ]
