from dataclasses import dataclass
from typing import Any

from models import Session
from services.combat_action_rules_service import validate_can_take_action
from services.combat_turn_state_service import record_mobile_dash_difficult_terrain_ignore
from services.game_combat_action_steps import (
    execute_attack_action as _execute_attack_action,
    execute_move_action as _execute_move_action,
    find_closest_alive_enemy_id as _find_closest_alive_enemy_id,
)
from services.game_combat_creative_service import (
    apply_creative_damage as _apply_creative_damage,
    execute_creative_action as _execute_creative_action,
)


@dataclass
class ParsedCombatExecutionResult:
    action_results: list[str]
    dice_display: list[dict[str, Any]]
    total_damage: int
    executed_action_types: list[str]
    errors: list[str]
    hazard_results: list[dict[str, Any]]


ACTION_ALREADY_USED_MESSAGE = "本回合行动已用尽，请使用「结束回合」"


def _record_spent_action(
    *,
    action_results: list[str],
    errors: list[str],
    executed_action_types: list[str],
) -> None:
    if not errors:
        errors.append(ACTION_ALREADY_USED_MESSAGE)
    action_results.append(ACTION_ALREADY_USED_MESSAGE)
    executed_action_types.append("action_blocked")


def execute_parsed_combat_actions(
    *,
    parsed_actions: list[dict[str, Any]],
    session: Session,
    combat_state,
    positions: dict[str, Any],
    state: dict[str, Any],
    enemies: list[dict[str, Any]],
    player,
    player_id: str,
    player_derived: dict[str, Any],
    turn_state: dict[str, Any],
    move_remaining: int,
    combat_service,
    move_toward,
    save_turn_state,
    check_attack_range,
    distance,
) -> ParsedCombatExecutionResult:
    action_results: list[str] = []
    dice_display: list[dict[str, Any]] = []
    total_damage = 0
    standard_action_used = bool(turn_state.get("action_used"))
    executed_action_types: list[str] = []
    errors: list[str] = []
    hazard_results: list[dict[str, Any]] = []

    for action in parsed_actions:
        action_type = action.get("type", "")

        if action_type == "move":
            move_remaining = _execute_move_action(
                combat_state=combat_state,
                positions=positions,
                player_id=player_id,
                turn_state=turn_state,
                move_remaining=move_remaining,
                action=action,
                actor_conditions=list(getattr(player, "conditions", None) or []),
                action_results=action_results,
                executed_action_types=executed_action_types,
                move_toward=move_toward,
                save_turn_state=save_turn_state,
                session=session,
                actor=player,
                combat_service=combat_service,
                dice_display=dice_display,
                hazard_results=hazard_results,
            )

        elif action_type == "attack":
            if standard_action_used:
                _record_spent_action(
                    action_results=action_results,
                    errors=errors,
                    executed_action_types=executed_action_types,
                )
                continue
            validate_can_take_action(player)
            standard_action_used = True
            damage_done = _execute_attack_action(
                session=session,
                combat_state=combat_state,
                positions=positions,
                state=state,
                enemies=enemies,
                player=player,
                player_id=player_id,
                player_derived=player_derived,
                player_conditions=list(getattr(player, "conditions", None) or []),
                player_concentration=getattr(player, "concentration", None),
                action=action,
                action_results=action_results,
                dice_display=dice_display,
                executed_action_types=executed_action_types,
                combat_service=combat_service,
                check_attack_range=check_attack_range,
                distance=distance,
            )
            total_damage += damage_done

        elif action_type == "creative":
            if standard_action_used:
                _record_spent_action(
                    action_results=action_results,
                    errors=errors,
                    executed_action_types=executed_action_types,
                )
                continue
            validate_can_take_action(player)
            standard_action_used = True
            damage_done = _execute_creative_action(
                session=session,
                state=state,
                enemies=enemies,
                player=player,
                player_derived=player_derived,
                action=action,
                action_results=action_results,
                dice_display=dice_display,
                executed_action_types=executed_action_types,
                combat_service=combat_service,
            )
            total_damage += damage_done

        elif action_type == "dodge":
            if standard_action_used:
                _record_spent_action(
                    action_results=action_results,
                    errors=errors,
                    executed_action_types=executed_action_types,
                )
                continue
            validate_can_take_action(player)
            turn_state["dodging"] = True
            save_turn_state(combat_state, player_id, turn_state)
            action_results.append("采取闪避动作，攻击你的敌人获得劣势")
            executed_action_types.append("dodge")
            standard_action_used = True

        elif action_type == "dash":
            if standard_action_used:
                _record_spent_action(
                    action_results=action_results,
                    errors=errors,
                    executed_action_types=executed_action_types,
                )
                continue
            validate_can_take_action(player)
            turn_state["movement_max"] = (
                turn_state["movement_max"]
                + turn_state.get("base_movement_max", turn_state["movement_max"])
            )
            turn_state = record_mobile_dash_difficult_terrain_ignore(
                turn_state,
                actor_derived=player_derived,
            )
            save_turn_state(combat_state, player_id, turn_state)
            action_results.append("冲刺！移动力翻倍")
            executed_action_types.append("dash")
            standard_action_used = True

        elif action_type == "disengage":
            if standard_action_used:
                _record_spent_action(
                    action_results=action_results,
                    errors=errors,
                    executed_action_types=executed_action_types,
                )
                continue
            validate_can_take_action(player)
            turn_state["disengaged"] = True
            save_turn_state(combat_state, player_id, turn_state)
            action_results.append("脱离接战，移动不触发借机攻击")
            executed_action_types.append("disengage")
            standard_action_used = True

    if standard_action_used and not turn_state.get("action_used"):
        turn_state["action_used"] = True
        save_turn_state(combat_state, player_id, turn_state)

    return ParsedCombatExecutionResult(
        action_results=action_results,
        dice_display=dice_display,
        total_damage=total_damage,
        executed_action_types=executed_action_types,
        errors=errors,
        hazard_results=hazard_results,
    )


async def execute_tactical_intent(session_id, action, envelope, db, user_id):
    """Forward a locally recognized intent through the same guarded UI command."""
    from fastapi import HTTPException
    from api.combat.schemas import CombatParleyRequest, CombatPropRequest
    from api.combat.tactical_actions import combat_parley, prop_interact

    if action['type'] == 'parley':
        req = CombatParleyRequest(**envelope, approach=action['approach'],
            target_id=action.get('target_id'), argument=action.get('argument', ''))
        return await combat_parley(session_id, req, db, user_id)
    if not action.get('prop_id'):
        raise HTTPException(404, '战场上没有与声明匹配的环境物件。')
    req = CombatPropRequest(**envelope, prop_id=action['prop_id'], interaction=action['interaction'],
        direction=action.get('direction'), is_ranged=action.get('is_ranged', False))
    return await prop_interact(session_id, req, db, user_id)


def choose_narration_action_type(
    *,
    executed_action_types: list[str],
    parsed_actions: list[dict[str, Any]],
) -> str:
    if "creative" in executed_action_types:
        return "creative"
    if "attack" in executed_action_types:
        return "attack"
    if "out_of_range" in executed_action_types:
        return "out_of_range"
    if executed_action_types:
        return executed_action_types[-1]
    if any(action.get("type") == "creative" for action in parsed_actions):
        return "creative"
    return "move"
