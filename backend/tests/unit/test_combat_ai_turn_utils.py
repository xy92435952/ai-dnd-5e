from types import SimpleNamespace

import pytest

from api.combat.ai_turn_utils import build_reaction_prompt


@pytest.mark.parametrize('is_enemy', [False, True])
@pytest.mark.parametrize('condition', ['confused', 'paralyzed'])
def test_ai_uses_indomitable_before_removing_end_turn_condition(combat_server_dice, is_enemy, condition):
    from models import Character, Session, CombatState
    from api.combat.ai_turn_utils import tick_ai_actor_conditions
    actor = dict(id='fighter', name='Fighter', char_class='Fighter', level=9, hp_current=50,
        conditions=[condition], condition_durations={condition: {'duration': 10, 'save_dc': 15,
        'save_ability': 'wis', 'repeat_save': 'end_of_turn'}}, class_resources={'indomitable_remaining': 1},
        ability_scores={}, derived={'saving_throws': {'wis': 0}})
    character = Character(**actor) if not is_enemy else None
    session = Session(id='session', game_state={'enemies': [actor]} if is_enemy else {})
    combat = CombatState(id='battle', turn_order=[{'character_id': 'fighter'}], current_turn_index=0, turn_states={})
    combat_server_dice(d20=[2, 20])
    logs = tick_ai_actor_conditions(session_id='session', session=session, combat=combat,
        actor_name='Fighter', is_enemy=is_enemy, enemy=actor if is_enemy else None,
        character=character, enemies=[actor] if is_enemy else [])
    result = logs[0].dice_result
    assert result['save']['indomitable']['original_d20'] == 2 and result['save']['d20'] == 20
    assert result['ended']
    final = actor if is_enemy else character.__dict__
    assert final['conditions'] == [] and final['class_resources']['indomitable_remaining'] == 0
    assert not any(s.get('pending_indomitable') for s in combat.turn_states.values())


def test_build_reaction_prompt_surfaces_hp_snapshot_for_ui_preview():
    player = SimpleNamespace(
        id="char-1",
        derived={"ac": 14},
        char_class="Wizard",
        level=3,
        hp_current=0,
        death_saves={"failures": 0, "successes": 0, "stable": False},
        conditions=["unconscious"],
        known_spells=["Shield"],
        prepared_spells=[],
        spell_slots={"1st": 1},
    )
    player_ts = {
        "reaction_used": False,
        "pending_attack_reaction": {
            "trigger": "incoming_attack",
            "target_hp_before_damage": 12,
            "target_temporary_hp_before_damage": 2,
            "target_wild_shape_hp_before_damage": None,
            "target_conditions_before_damage": [],
            "events": [
                {
                    "hit": True,
                    "attack_total": 16,
                    "target_ac": 14,
                    "damage": 9,
                    "damage_type": "slashing",
                },
            ],
        },
    }

    can_react, has_prompt, prompt = build_reaction_prompt(
        player,
        player_ts,
        target_id="char-1",
        actor_name="Goblin",
        actor_id="enemy-1",
        total_damage=9,
        result_obj=SimpleNamespace(attack_roll={"attack_total": 16}),
    )

    assert can_react is True
    assert has_prompt is True
    assert prompt["target_hp_before_damage"] == 12
    assert prompt["target_temporary_hp_before_damage"] == 2
    assert prompt["incoming_damage"] == 9
    assert prompt["available_reactions"][0]["type"] == "shield"
    assert prompt["available_reactions"][0]["damage_prevented"] == 9
