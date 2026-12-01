"""
api.combat.ai_turn_actions — AI simple action branch handlers.
"""
from api.combat._shared import _get_ts, _save_ts, _ai_move_toward, svc
from api.combat.ai_turn_utils import advance_ai_turn, resolve_ai_end_of_turn
from services.combat_ai_budget_service import action_allowed
from services.combat_ai_role_decision_service import tactical_decision_metadata
from services.combat_movement_rules_service import (
    MovementRuleError,
    apply_stand_up_from_prone,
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
    resume_dodge: dict | None = None,
    receipt_token: str | None = None,
):
    """Handle simple AI actions and return a response when handled."""
    tactical_decision = tactical_decision_metadata(decision)
    if decided_action in {'dash', 'disengage'}:
        return await _handle_ai_movement(db=db, session=session, combat=combat,
            actor=enemy if is_enemy else character, is_enemy=is_enemy, action=decided_action, target_id=decided_target_id,
            decision=decision, reason=decided_reason, user_id=user_id, resume_action=resume_action,
            turn_order=turn_order, next_index=next_index, enemies=enemies, session_id=session_id)
    wake_log, wake_target = None, None
    if decided_action == 'dismiss_disguise':
        from services.combat_ai_illusion_service import dismiss_ai_disguise
        tactical_decision = None
        if not dismiss_ai_disguise(session, combat, enemy if is_enemy else character, decision):
            decided_action, decided_reason = 'end_turn', ''
    if decided_action == 'wake':
        wake_log, wake_target = await _wake_ai_ally(db, session=session, combat=combat,
            actor=enemy if is_enemy else character, actor_name=actor_name, is_enemy=is_enemy,
            target_id=decided_target_id, enemies=enemies or [])
        if wake_log is None:
            decided_action, decided_reason = 'end_turn', '无法唤醒所选目标。'
    ready_results = []
    if decided_action == 'dodge':
        from services.combat_death_save_service import turn_token
        from services.combat_dodge_ready_service import (
            after_dodge, ai_dodge_event, ai_dodge_prompt, finish_ai_dodge_event,
        )
        actor = enemy if is_enemy else character
        if resume_dodge is not None:
            finish_ai_dodge_event(combat, actor_id, resume_dodge)
        elif actor and action_allowed(_get_ts(combat, actor_id), 'dodge', actor=actor):
            state = _get_ts(combat, actor_id)
            state.update(action_used=True, dodging=True)
            _save_ts(combat, actor_id, state)
            ready_results = await after_dodge(db, session, combat, actor, svc,
                ai={'reason': decided_reason, 'decision': tactical_decision})
            event = ai_dodge_event(combat, actor_id, turn_token(combat))
            if event:
                return {'action': 'dodge', 'actor_id': actor_id, 'actor_name': actor_name,
                    'narration': f'🛡️ {actor_name} 采取闪避动作。{decided_reason}',
                    'damage': 0, 'attack_result': {}, 'next_turn_index': combat.current_turn_index,
                    'round_number': combat.round_number, 'entity_positions': dict(combat.entity_positions or {}),
                    'player_can_react': True, 'reaction_prompt': ai_dodge_prompt(combat, event),
                    'ready_action_results': ready_results, 'tactical_decision': tactical_decision}
        else:
            decided_action, decided_reason = 'end_turn', '没有可用于闪避的动作。'
    if decided_action in {"dodge", "end_turn", "wake", "dismiss_disguise"}:
        state = _get_ts(combat, actor_id)
        if decided_action == 'end_turn' and state.get('ai_action_in_progress'):
            state['ai_action_in_progress'] = {**state['ai_action_in_progress'], 'kind': 'end_turn'}
            _save_ts(combat, actor_id, state)
        # An automatic reaction can update the enemy roster while Dodge is resolving.
        if decided_action == 'dodge' and is_enemy:
            enemies = list((session.game_state or {}).get('enemies') or [])
            enemy = next((row for row in enemies if str(row.get('id')) == actor_id), None)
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
        if wake_log:
            await db.flush()
        result = {
            "actor_name": actor_name,
            "actor_id": actor_id,
            "narration": (wake_log.content if wake_log else
                f"{actor_name} 完成闪避后的回合结算。" if resume_dodge is not None
                else f"🛡️ {actor_name} 采取闪避动作。{decided_reason}" if decided_action == "dodge"
                else f"{actor_name} 完成一个动作。" if decided_action == 'dismiss_disguise'
                else f"{actor_name} 结束回合。{decided_reason}"),
            "attack_result": {},
            "damage": 0,
            "target_id": wake_target['target_id'] if wake_target else None,
            **({'action': 'wake', 'target_state': wake_target, 'log_id': wake_log.id, 'log_role': wake_log.role}
                if wake_log else {}),
            **({'action': 'dodge', 'ready_action_results': ready_results} if decided_action == 'dodge' else {}),
            "target_new_hp": None,
            "next_turn_index": next_index,
            "round_number": combat.round_number,
            "combat_over": False,
            "outcome": None,
            "entity_positions": dict(combat.entity_positions or {}),
            "confusion_end_save": confusion_end_save,
            "condition_end_saves": condition_end_saves,
            "tactical_decision": resume_dodge['ai']['decision'] if resume_dodge is not None else tactical_decision,
            **advance_result,
        }
        if decided_action == 'dismiss_disguise' and receipt_token:
            from services.ai_counterspell_service import remember_result
            remember_result(session, combat, actor_id, receipt_token, result,
                allow_new_defense=True, complete=True)
        await commit_revisioned(db, session, session_changed=False, combat_changed=True)
        return result

    return None


async def _wake_ai_ally(db, *, session, combat, actor, actor_name, is_enemy, target_id, enemies):
    from services.character_roster import CharacterRoster
    from services.combat_ai_budget_service import action_allowed
    from services.combat_core_spell_service import field
    from services.combat_sleep_wake_service import apply_contact_wake, can_touch_sleeper, has_magical_sleep
    from services.dnd_character_rules import is_dead

    if actor is None or not target_id or not action_allowed(
            _get_ts(combat, field(actor, 'id')), 'wake', actor=actor):
        return None, None
    friends = enemies if is_enemy else await CharacterRoster(db, session).party()
    target = next((ally for ally in friends if str(field(ally, 'id')) == str(target_id)), None)
    if (not has_magical_sleep(target) or is_dead(target)
            or not can_touch_sleeper(actor, target, combat.entity_positions or {}, combat.grid_data, session=session)):
        return None, None
    return apply_contact_wake(db, session=session, combat=combat, actor=actor, target=target,
        enemies=enemies, role='enemy' if is_enemy else f'companion_{actor_name}')


async def _handle_ai_movement(*, db, session, combat, actor, is_enemy, action, target_id,
        decision, reason, user_id, resume_action, turn_order, next_index, enemies, session_id):
    from services.combat_movement_actor_service import movement_value, load_movement_actor
    from services.combat_ai_move_continuation_service import ai_move_summary, move_for_ai_action, paused_ai_move
    from services.combat_turn_state_service import record_mobile_dash_difficult_terrain_ignore, add_dash_movement
    movement = {}
    if resume_action:
        movement = (resume_action.get('movement') or {}).get('result') or {}
    else:
        state = _get_ts(combat, movement_value(actor, 'id', None))
        state['action_used'] = True
        if action == 'dash':
            add_dash_movement(state)
            state = record_mobile_dash_difficult_terrain_ignore(state, actor_derived=movement_value(actor, 'derived', {}))
        else:
            state['disengaged'] = True
        _save_ts(combat, movement_value(actor, 'id', None), state)
        positions = dict(combat.entity_positions or {})
        origin = positions.get(str(movement_value(actor, 'id', None)))
        destination = None
        if action == 'dash' and origin and positions.get(str(target_id)):
            try:
                # Preview standing only; the ordinary route pays it once.
                stand = apply_stand_up_from_prone(state, movement_value(actor, 'conditions', []) or [], movement_value(actor, 'condition_durations', {}) or {})
                proposed = _ai_move_toward(origin, positions[str(target_id)],
                    stand.turn_state['movement_max'] - stand.turn_state['movement_used'],
                    positions, movement_value(actor, 'id', None), grid_data=combat.grid_data)
                if proposed:
                    destination = {key: proposed[key] for key in ('x', 'y')}
            except MovementRuleError:
                pass
        elif action == 'disengage' and decision and decision.get('_planned'):
            destination = decision.get('_destination')
        if origin and destination and destination != origin:
            movement = await move_for_ai_action(db, session=session, combat=combat, actor=actor,
                destination=destination, user_id=user_id, continuation={'action_type': action,
                    'target_id': target_id, 'decision': decision, 'reason': reason})
            if movement.get('pending_movement') or movement.get('combat_over'):
                return paused_ai_move(combat, actor, movement)
            movement = ai_move_summary(movement)
    state = _get_ts(combat, movement_value(actor, 'id', None))
    state.pop('ai_attack_continuation', None)
    _save_ts(combat, movement_value(actor, 'id', None), state)
    if is_enemy:
        actor = await load_movement_actor(db, session, movement_value(actor, 'id'))
        enemies = list((session.game_state or {}).get('enemies') or [])
    tick_logs = await resolve_ai_end_of_turn(db, session_id=session_id, session=session, combat=combat,
        actor_name=movement_value(actor, 'name', '未知'), is_enemy=is_enemy, enemy=actor if is_enemy else None,
        character=None if is_enemy else actor, enemies=enemies)
    for log in tick_logs:
        db.add(log)
    advance_result = await advance_ai_turn(combat, session, db, turn_order, next_index) or {}
    await commit_revisioned(db, session, session_changed=False, combat_changed=True)
    label = '全力冲刺' if action == 'dash' else '脱离接战'
    return {**movement, 'actor_name': movement_value(actor, 'name', '未知'), 'actor_id': str(movement_value(actor, 'id', None)),
        'narration': f"{movement_value(actor, 'name', '未知')}{label}。{reason}", 'attack_result': {}, 'damage': 0,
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
