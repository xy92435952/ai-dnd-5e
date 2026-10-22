"""
api.combat.ai_turn_actions — AI simple action branch handlers.
"""
from api.combat._shared import _get_ts, _save_ts, _ai_move_toward
from api.combat.ai_turn_utils import advance_ai_turn, resolve_ai_end_of_turn
from services.combat_ai_role_decision_service import tactical_decision_metadata
from services.combat_movement_rules_service import (
    MovementRuleError,
    apply_stand_up_from_prone,
    validate_displacement_allowed,
    validate_frightened_movement,
)
from services.state_revision_service import commit_revisioned


async def handle_ai_simple_action(
    combat,
    session,
    db,
    turn_order,
    next_index: int,
    actor_id: str,
    actor_name: str,
    decided_action: str,
    decided_target_id: str | None,
    decided_reason: str,
    positions: dict,
    is_enemy: bool,
    enemy=None,
    character=None,
    enemies: list | None = None,
    session_id: str | None = None,
    decision: dict | None = None,
    user_id: str | None = None,
    resume_action: dict | None = None,
):
    """Handle dodge / dash / disengage actions and return a response dict when handled."""
    tactical_decision = tactical_decision_metadata(decision)
    if character is not None and not is_enemy and decided_action in {'dash', 'disengage'}:
        return await _handle_companion_movement(db=db, session=session, combat=combat,
            character=character, action=decided_action, target_id=decided_target_id,
            decision=decision, reason=decided_reason, user_id=user_id, resume_action=resume_action,
            turn_order=turn_order, next_index=next_index, enemies=enemies, session_id=session_id)
    if decided_action == "dodge":
        ts_dodge = _get_ts(combat, actor_id)
        ts_dodge["action_used"] = True
        ts_dodge["dodging"] = True
        _save_ts(combat, actor_id, ts_dodge)
        tick_logs = await resolve_ai_end_of_turn(db,
            session_id=session_id,
            session=session,
            combat=combat,
            actor_name=actor_name,
            is_enemy=is_enemy,
            enemy=enemy,
            character=character,
            enemies=enemies,
        )
        confusion_end_save = _first_tick_log_result(tick_logs, "confusion_end_save")
        condition_end_saves = _tick_log_results(tick_logs, "condition_end_save")
        for log in tick_logs:
            db.add(log)
        advance_result = await advance_ai_turn(combat, session, db, turn_order, next_index) or {}
        await commit_revisioned(db, session, session_changed=False, combat_changed=True)
        return {
            "actor_name": actor_name,
            "actor_id": actor_id,
            "narration": f"🛡️ {actor_name} 采取闪避动作。{decided_reason}",
            "attack_result": {},
            "damage": 0,
            "target_id": None,
            "target_new_hp": None,
            "next_turn_index": next_index,
            "round_number": combat.round_number,
            "combat_over": False,
            "outcome": None,
            "entity_positions": dict(combat.entity_positions or {}),
            "confusion_end_save": confusion_end_save,
            "condition_end_saves": condition_end_saves,
            "tactical_decision": tactical_decision,
            **advance_result,
        }

    if decided_action == "dash":
        dash_ts = _get_ts(combat, actor_id)
        dash_ts["action_used"] = True
        if decided_target_id:
            dash_tgt_pos = positions.get(str(decided_target_id))
            actor_conditions = (
                enemy.get("conditions", [])
                if is_enemy and enemy
                else getattr(character, "conditions", None) or []
            )
            try:
                stand_result = apply_stand_up_from_prone(
                    dash_ts,
                    actor_conditions,
                )
            except MovementRuleError:
                stand_result = None
            if stand_result:
                dash_ts = stand_result.turn_state
                if stand_result.stood_up:
                    if is_enemy and enemy:
                        enemy["conditions"] = stand_result.conditions
                    elif character:
                        character.conditions = stand_result.conditions
            dash_budget = (
                (dash_ts["movement_max"] - dash_ts["movement_used"]) + dash_ts["movement_max"]
                if stand_result is not None
                else 0
            )
            movement_conditions = stand_result.conditions if stand_result else actor_conditions
            actor_pos = positions.get(str(actor_id))
            desired_distance = (
                max(
                    abs(actor_pos["x"] - dash_tgt_pos["x"]),
                    abs(actor_pos["y"] - dash_tgt_pos["y"]),
                )
                if actor_pos and dash_tgt_pos
                else 0
            )
            try:
                validate_displacement_allowed(movement_conditions, desired_distance)
                dash_result = _ai_move_toward(actor_pos, dash_tgt_pos, dash_budget, positions, actor_id, grid_data=getattr(combat, 'grid_data', None))
            except MovementRuleError:
                dash_result = None
            if dash_result:
                actor_condition_durations = (
                    dict(enemy.get("condition_durations", {}) or {})
                    if is_enemy and enemy
                    else dict(getattr(character, "condition_durations", None) or {})
                )
                try:
                    validate_frightened_movement(
                        movement_conditions,
                        actor_condition_durations,
                        actor_pos,
                        {"x": dash_result["x"], "y": dash_result["y"]},
                        positions,
                    )
                except MovementRuleError:
                    dash_result = None
            if dash_result:
                positions[str(actor_id)] = {"x": dash_result["x"], "y": dash_result["y"]}
                combat.entity_positions = positions
                dash_ts["movement_used"] += dash_result["steps"]
        _save_ts(combat, actor_id, dash_ts)
        tick_logs = await resolve_ai_end_of_turn(db,
            session_id=session_id,
            session=session,
            combat=combat,
            actor_name=actor_name,
            is_enemy=is_enemy,
            enemy=enemy,
            character=character,
            enemies=enemies,
        )
        confusion_end_save = _first_tick_log_result(tick_logs, "confusion_end_save")
        condition_end_saves = _tick_log_results(tick_logs, "condition_end_save")
        for log in tick_logs:
            db.add(log)
        advance_result = await advance_ai_turn(combat, session, db, turn_order, next_index) or {}
        await commit_revisioned(db, session, session_changed=False, combat_changed=True)
        return {
            "actor_name": actor_name,
            "actor_id": actor_id,
            "narration": f"🏃 {actor_name} 全力冲刺！{decided_reason}",
            "attack_result": {},
            "damage": 0,
            "target_id": None,
            "target_new_hp": None,
            "next_turn_index": next_index,
            "round_number": combat.round_number,
            "combat_over": False,
            "outcome": None,
            "entity_positions": dict(combat.entity_positions or {}),
            "confusion_end_save": confusion_end_save,
            "condition_end_saves": condition_end_saves,
            "tactical_decision": tactical_decision,
            **advance_result,
        }

    if decided_action == "disengage":
        ts_dis = _get_ts(combat, actor_id)
        ts_dis["action_used"] = True
        ts_dis["disengaged"] = True
        _save_ts(combat, actor_id, ts_dis)
        from services.combat_ai_planned_movement import move_after_disengage
        movement = await move_after_disengage(db=db, session=session, combat=combat,
            actor_id=actor_id, enemy=enemy if is_enemy else None, character=character, decision=decision)
        tick_logs = await resolve_ai_end_of_turn(db,
            session_id=session_id,
            session=session,
            combat=combat,
            actor_name=actor_name,
            is_enemy=is_enemy,
            enemy=enemy,
            character=character,
            enemies=enemies,
        )
        confusion_end_save = _first_tick_log_result(tick_logs, "confusion_end_save")
        condition_end_saves = _tick_log_results(tick_logs, "condition_end_save")
        for log in tick_logs:
            db.add(log)
        advance_result = await advance_ai_turn(combat, session, db, turn_order, next_index) or {}
        await commit_revisioned(db, session, session_changed=False, combat_changed=True)
        return {
            "actor_name": actor_name,
            "actor_id": actor_id,
            "narration": f"🚪 {actor_name} 脱离接战{'并调整位置' if movement.get('moved') else ''}。{decided_reason}",
            "attack_result": {},
            "damage": 0,
            "target_id": None,
            "target_new_hp": None,
            "next_turn_index": next_index,
            "round_number": combat.round_number,
            "combat_over": False,
            "outcome": None,
            "entity_positions": dict(combat.entity_positions or {}),
            "confusion_end_save": confusion_end_save,
            "condition_end_saves": condition_end_saves,
            "tactical_decision": tactical_decision,
            "ready_action_results": movement.get('ready_action_results') or [],
            **advance_result,
        }

    return None


async def _handle_companion_movement(*, db, session, combat, character, action, target_id,
        decision, reason, user_id, resume_action, turn_order, next_index, enemies, session_id):
    from services.combat_ai_move_continuation_service import ai_move_summary, move_for_ai_action, paused_ai_move
    from services.combat_turn_state_service import record_mobile_dash_difficult_terrain_ignore
    movement = {}
    if resume_action:
        movement = (resume_action.get('movement') or {}).get('result') or {}
    else:
        state = _get_ts(combat, character.id)
        state['action_used'] = True
        if action == 'dash':
            state['movement_max'] += state.get('base_movement_max', state['movement_max'])
            state = record_mobile_dash_difficult_terrain_ignore(state, actor_derived=character.derived)
        else:
            state['disengaged'] = True
        _save_ts(combat, character.id, state)
        positions = dict(combat.entity_positions or {})
        origin = positions.get(str(character.id))
        destination = None
        if action == 'dash' and origin and positions.get(str(target_id)):
            try:
                # Preview standing only; the ordinary route pays it once.
                stand = apply_stand_up_from_prone(state, character.conditions or [], character.condition_durations or {})
                proposed = _ai_move_toward(origin, positions[str(target_id)],
                    stand.turn_state['movement_max'] - stand.turn_state['movement_used'],
                    positions, character.id, grid_data=combat.grid_data)
                if proposed:
                    destination = {key: proposed[key] for key in ('x', 'y')}
            except MovementRuleError:
                pass
        elif action == 'disengage' and decision and decision.get('_planned'):
            destination = decision.get('_destination')
        if origin and destination and destination != origin:
            movement = await move_for_ai_action(db, session=session, combat=combat, actor=character,
                destination=destination, user_id=user_id, continuation={'action_type': action,
                    'target_id': target_id, 'decision': decision, 'reason': reason})
            if movement.get('pending_movement') or movement.get('combat_over'):
                return paused_ai_move(combat, character, movement)
            movement = ai_move_summary(movement)
    state = _get_ts(combat, character.id)
    state.pop('ai_attack_continuation', None)
    _save_ts(combat, character.id, state)
    tick_logs = await resolve_ai_end_of_turn(db, session_id=session_id, session=session, combat=combat,
        actor_name=character.name, is_enemy=False, enemy=None, character=character, enemies=enemies)
    for log in tick_logs:
        db.add(log)
    advance_result = await advance_ai_turn(combat, session, db, turn_order, next_index) or {}
    await commit_revisioned(db, session, session_changed=False, combat_changed=True)
    label = '全力冲刺' if action == 'dash' else '脱离接战'
    return {**movement, 'actor_name': character.name, 'actor_id': str(character.id),
        'narration': f'{character.name}{label}。{reason}', 'attack_result': {}, 'damage': 0,
        'target_id': None, 'target_new_hp': None, 'next_turn_index': next_index,
        'round_number': combat.round_number, 'combat_over': False, 'outcome': None,
        'entity_positions': dict(combat.entity_positions or {}),
        'confusion_end_save': _first_tick_log_result(tick_logs, 'confusion_end_save'),
        'condition_end_saves': _tick_log_results(tick_logs, 'condition_end_save'),
        'tactical_decision': tactical_decision_metadata(decision), **advance_result}


def _tick_log_results(tick_logs, result_type: str) -> list[dict]:
    return [
        log.dice_result for log in tick_logs
        if isinstance(getattr(log, "dice_result", None), dict)
        and log.dice_result.get("type") == result_type
    ]


def _first_tick_log_result(tick_logs, result_type: str) -> dict | None:
    return next(iter(_tick_log_results(tick_logs, result_type)), None)
