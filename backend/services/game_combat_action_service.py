from typing import Any

from models import CombatState, GameLog, Session
from services.game_combat_action_context import (
    build_combat_parser_state,
    build_player_parser_data,
)
from services.game_combat_action_executor import (
    _apply_creative_damage,
    _execute_attack_action,
    _execute_creative_action,
    _execute_move_action,
    _find_closest_alive_enemy_id,
    choose_narration_action_type as _choose_narration_action_type,
)
from services.state_revision_service import commit_revisioned


async def execute_natural_language_combat_action(
    *, db, session: Session, combat_state: CombatState, player,
    characters: list, action_text: str, user_id: str, before_commit=None,
) -> dict[str, Any]:
    """Interpret text as intents, composing the same commands used by the UI.

    The caller owns the session lock and idempotency lease. Commands flush but
    do not commit or broadcast until the complete declaration and its receipt
    are saved together. Parser-proposed DCs, damage and effects are never applied.
    """
    from uuid import uuid4
    from fastapi import HTTPException
    from api.combat._shared import _get_ts, _ai_move_toward, _build_combat_snapshot, _broadcast_combat
    from api.combat.attacks import combat_action
    from api.combat.attack_rolls import attack_roll, damage_roll
    from api.combat.movement import combat_move
    from api.combat.schemas import AttackRollRequest, DamageRollRequest, CombatActionRequest, MoveRequest
    from services.action_parser import parse_combat_action
    from services.combat_death_save_service import turn_token
    from services.combat_command_service import assert_no_pending_smite, assert_no_pending_spell
    from services.combat_reaction_command_service import assert_no_pending_reaction
    from services.state_revision_service import atomic_combat_batch
    from schemas.ws_events import CombatUpdate

    session_id, player_id = str(session.id), str(player.id)
    combat_id, token = str(combat_state.id), turn_token(combat_state)
    ts = _get_ts(combat_state, player_id)
    enemies = list((session.game_state or {}).get("enemies", []))
    parsed = await parse_combat_action(
        player_input=action_text,
        game_state=build_combat_parser_state(characters=characters, enemies=enemies),
        player_id=player_id, player_data=build_player_parser_data(player=player),
        positions=dict(combat_state.entity_positions or {}),
        move_remaining=max(0, ts["movement_max"] - ts["movement_used"]),
    )
    actions = parsed.get("actions") or []
    if len(actions) > 12 or not all(isinstance(action, dict) for action in actions):
        raise HTTPException(400, "行动过于复杂，请分步声明")
    supported = {"move", "attack", "dodge", "dash", "disengage", "help"}
    unsupported = any(action.get("type") not in supported for action in actions)
    messages, dice_display, hazards = [], [], []
    errors, awaiting_resolution = [], False
    combat_over, outcome = False, None
    if unsupported:
        # An LLM-generated damage expression is not an authored game mechanic.
        # Leave resources intact and make the missing adjudication explicit.
        errors.append("该声明包含需要额外裁定的行动，尚未执行。施法、擒抱或推撞请使用对应操作；其他创意行动需由 DM 明确效果。")
    with atomic_combat_batch(db):
        for action in ([] if unsupported else actions):
            action_type = action["type"]
            ts = _get_ts(combat_state, player_id)
            if ((action_type == "attack" and not action.get("is_offhand") and ts.get("action_used"))
                    or (action_type in {"dodge", "dash", "disengage", "help"}
                        and (ts.get("action_used") or int(ts.get("attacks_made") or 0) > 0))):
                errors.append("本回合行动已用尽，请使用「结束回合」")
                break
            envelope = {"request_id": str(uuid4()), "combat_id": combat_id,
                        "expected_turn_token": token, "entity_id": player_id}
            if action_type == "move":
                positions = dict(combat_state.entity_positions or {})
                current = positions.get(player_id)
                target_id = action.get("target_id")
                destination = positions.get(str(target_id)) if target_id else action.get("target_pos")
                if not current or not isinstance(destination, dict):
                    raise HTTPException(400, "无法确定移动目的地")
                if target_id:
                    movement = _ai_move_toward(current, destination,
                        max(0, ts["movement_max"] - ts["movement_used"]), positions, player_id,
                        grid_data=combat_state.grid_data)
                    if not movement:
                        continue
                    destination = movement
                x, y = destination.get("x"), destination.get("y")
                if not isinstance(x, int) or not isinstance(y, int):
                    raise HTTPException(400, "移动目的地需要有效的格子坐标")
                result = await combat_move(session_id, MoveRequest(entity_id=player_id,
                    to_x=x, to_y=y, expected_turn_token=token), db, user_id)
            elif action_type == "attack":
                target_id = action.get("target_id")
                if not target_id:
                    positions = dict(combat_state.entity_positions or {})
                    here = positions.get(player_id, {})
                    living = [enemy for enemy in (session.game_state or {}).get("enemies", []) if enemy.get("hp_current", 0) > 0]
                    def distance(enemy):
                        there = positions.get(str(enemy.get("id")), {})
                        return max(abs(there.get("x", 0)-here.get("x", 0)), abs(there.get("y", 0)-here.get("y", 0)))
                    target_id = min(living, key=distance).get("id") if living else None
                if not target_id:
                    raise HTTPException(400, "没有可攻击的目标")
                attack = await attack_roll(session_id, AttackRollRequest(**envelope,
                    target_id=str(target_id), action_type="ranged" if action.get("is_ranged") else "melee",
                    is_offhand=bool(action.get("is_offhand")), weapon_name=action.get("weapon_name")), db, user_id)
                dice_display.append({"label": "攻击", "dice_face": 20, "raw": attack["d20"],
                    "total": attack["attack_total"], "against": f"AC {attack['target_ac']}",
                    "outcome": "命中" if attack["hit"] else "未命中", "rolls": attack.get("d20_rolls")})
                result = attack
                if attack["hit"] and not attack.get('pending_maneuver') and not attack.get('pending_save'):
                    result = await damage_roll(session_id, DamageRollRequest(pending_attack_id=attack["pending_attack_id"]), db, user_id)
                    dice_display.append({"label": "伤害", "raw": result["total_damage"],
                        "total": result["total_damage"], "rolls": result.get("damage_rolls", []),
                        "critical_rolls": result.get("critical_damage_rolls", [])})
            else:
                result = await combat_action(session_id, CombatActionRequest(**envelope,
                    action_text=action_type, target_id=action.get("target_id")), db, user_id)
            messages.append(result.get("narration") or action_type)
            if result.get("hazard_result"):
                hazards.append(result["hazard_result"])
            combat_over = bool(result.get("combat_over"))
            outcome = result.get("outcome")
            if combat_over:
                break
            if result.get('pending_maneuver') or result.get('pending_save'):
                awaiting_resolution = True
                break
            try:
                assert_no_pending_smite(combat_state)
                assert_no_pending_spell(combat_state)
                await assert_no_pending_reaction(db, combat_state)
            except HTTPException as exc:
                messages.append(str(exc.detail))
                awaiting_resolution = True
                break
            if player.hp_current <= 0:
                messages.append("角色已倒下，停止后续行动")
                break
        narrative = " | ".join([*messages, *errors]) or "未执行有效行动"
        snapshot = None if combat_over else await _build_combat_snapshot(db, session, combat_state, viewer_character_id=player_id)
        response = {"type": "combat_action", "actor_character_id": player_id, "narrative": narrative, "companion_reactions": "",
            "dice_display": dice_display, "player_choices": [], "needs_check": {"required": False},
            "combat_triggered": False, "combat_ended": combat_over, "combat_end_result": outcome,
            "combat_update": snapshot, "action_results": messages, "errors": errors,
            "hazard_results": hazards, "awaiting_resolution": awaiting_resolution}
        db.add(GameLog(session_id=session_id, role="dm", content=narrative, log_type="combat"))
        if before_commit:
            await before_commit(response)
    await commit_revisioned(db, session, session_changed=True, combat_changed=bool(messages))
    # Notification failure cannot invalidate an already committed receipt.
    try:
        await _broadcast_combat(session, None if combat_over else combat_state,
            CombatUpdate(actor_id=player_id, actor_name=player.name, action="natural_language",
                         narration=narrative, combat_over=combat_over, outcome=outcome), db=db)
    except Exception:
        pass
    return response


__all__ = [
    "execute_natural_language_combat_action",
    "_apply_creative_damage",
    "_choose_narration_action_type",
    "_execute_attack_action",
    "_execute_creative_action",
    "_execute_move_action",
    "_find_closest_alive_enemy_id",
]
