from typing import Any

from sqlalchemy.orm.attributes import flag_modified

from services.feat_effect_service import has_feat_effect


DEFAULT_TURN_STATE: dict[str, Any] = {
    "action_used": False,
    "bonus_action_used": False,
    "reaction_used": False,
    "movement_used": 0,
    "movement_max": 6,
    "base_movement_max": 6,
    "speed_allowances": 1,
    "disengaged": False,
    "being_helped": False,
    "dodging": False,
    "attacks_made": 0,
    "attacks_max": 1,
    "additional_actions_remaining": 0,
    "attacks_previous_actions": 0,
}


def get_turn_state(combat, entity_id: str) -> dict[str, Any]:
    states = combat.turn_states or {}
    return dict(states.get(str(entity_id), DEFAULT_TURN_STATE))


def save_turn_state(combat, entity_id: str, turn_state: dict[str, Any]) -> None:
    promote_additional_action(turn_state)
    states = dict(combat.turn_states or {})
    states[str(entity_id)] = dict(turn_state)
    combat.turn_states = states
    flag_modified(combat, "turn_states")


def attacks_this_turn(turn_state: dict[str, Any]) -> int:
    """Attack history survives Action Surge; attacks_made is per action."""
    return int(turn_state.get("attacks_previous_actions", 0)) + max(0,
        int(turn_state.get("attacks_made", 0)) - int(turn_state.get('attacks_forgone', 0)))


def record_other_turn_attack(combat, entity_id):
    from services.combat_reaction_spell_timing_service import is_own_turn
    if is_own_turn(combat, entity_id):
        state = get_turn_state(combat, entity_id)
        if not state.get('other_attack_made'):
            state['other_attack_made'] = True
            save_turn_state(combat, entity_id, state)


def add_dash_movement(turn_state: dict[str, Any]) -> None:
    turn_state['movement_max'] += turn_state.get('base_movement_max', turn_state['movement_max'])
    # Do not retrofit an unknown pre-upgrade Dash history from a numeric ratio.
    if type(turn_state.get('speed_allowances')) is int:
        turn_state['speed_allowances'] += 1


def promote_additional_action(turn_state: dict[str, Any]) -> None:
    """Expose the queued action only after the current action fully settles.

    Attack rolls spend the action before damage/smite choices are complete.
    Retain their counters until those choices finish, including across reloads.
    """
    if not turn_state.get("action_used") or not turn_state.get("additional_actions_remaining", 0):
        return
    if turn_state.get("ai_action_in_progress") or turn_state.get("ai_attack_continuation"):
        return
    if turn_state.get("pending_attack") or turn_state.get("pending_spell") or turn_state.get('pending_active_miss'):
        return
    smite = turn_state.get("pending_smite") or {}
    if smite and not smite.get("used"):
        return
    turn_state["additional_actions_remaining"] -= 1
    turn_state["actions_completed"] = int(turn_state.get("actions_completed", 0)) + 1
    turn_state["attacks_previous_actions"] = attacks_this_turn(turn_state)
    turn_state["attacks_made"] = 0
    turn_state['attacks_forgone'] = 0
    turn_state["action_used"] = False


def record_mobile_opportunity_safe_target(
    turn_state: dict[str, Any],
    target_id: Any,
    *,
    attacker_derived: dict[str, Any] | None,
    is_ranged: bool,
) -> dict[str, Any]:
    if is_ranged or target_id is None:
        return turn_state
    if not has_feat_effect(attacker_derived, "Mobile", "mobile"):
        return turn_state

    target_key = str(target_id)
    safe_targets = [
        str(existing)
        for existing in (turn_state.get("mobile_opportunity_safe_targets") or [])
        if existing is not None
    ]
    if target_key not in safe_targets:
        safe_targets.append(target_key)
    turn_state["mobile_opportunity_safe_targets"] = safe_targets
    return turn_state


def mobile_blocks_opportunity_from(turn_state: dict[str, Any], attacker_id: Any) -> bool:
    if attacker_id is None:
        return False
    return str(attacker_id) in {
        str(existing)
        for existing in (turn_state.get("mobile_opportunity_safe_targets") or [])
        if existing is not None
    }


def record_mobile_dash_difficult_terrain_ignore(
    turn_state: dict[str, Any],
    *,
    actor_derived: dict[str, Any] | None,
) -> dict[str, Any]:
    if has_feat_effect(actor_derived, "Mobile", "mobile"):
        turn_state["mobile_ignores_difficult_terrain"] = True
    return turn_state


def reset_turn_state(
    combat,
    entity_id: str,
    *,
    attacks_max: int = 1,
    movement_max: int = 6,
) -> None:
    previous = get_turn_state(combat, entity_id)
    turn_state = dict(DEFAULT_TURN_STATE)
    for key in ("turn_start_token", "turn_start_hp", "turn_start_life_state", "death_save_resolved_token", "wild_shape_form"):
        if key in previous:
            turn_state[key] = previous[key]
    from services.combat_slow_spell_delay_service import DELAYED_SPELL
    if previous.get(DELAYED_SPELL):
        turn_state[DELAYED_SPELL] = [{**frame, 'ready': True} for frame in previous[DELAYED_SPELL]]
    turn_state["attacks_max"] = attacks_max
    turn_state["movement_max"] = movement_max
    turn_state["base_movement_max"] = movement_max
    save_turn_state(combat, entity_id, turn_state)
