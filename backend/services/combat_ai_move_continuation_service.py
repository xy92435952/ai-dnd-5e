"""AI movement uses ordinary routes and resumes its saved action decision."""
from copy import deepcopy
from uuid import uuid4
from fastapi import HTTPException

from services.combat_death_save_service import turn_token
from services.combat_movement_actor_service import movement_value
from services.combat_turn_state_service import get_turn_state, save_turn_state


def record_ai_move_result(combat, actor_id, req, result, *, continue_attack=True):
    state = get_turn_state(combat, actor_id)
    parent = deepcopy(state.get('ai_attack_continuation') or {})
    movement = parent.get('movement') or {}
    if not movement.get('request_id') or movement['request_id'] != req.request_id:
        return
    if not result.get('pending_movement') and not continue_attack:
        state.pop('ai_attack_continuation', None)
        save_turn_state(combat, actor_id, state)
        return
    movement.update(completed=not result.get('pending_movement'), result=ai_move_summary(result))
    parent['movement'] = movement
    save_turn_state(combat, actor_id, {**state, 'ai_attack_continuation': parent})


def ai_move_summary(result):
    return deepcopy({key: result.get(key) for key in ('movement', 'movement_stop',
        'ready_action_results', 'opportunity_attacks', 'entity_positions', 'hazard_result', 'grapple_drag')})


async def move_before_ai_attack(db, *, session, combat, actor, destination, user_id,
        target_id, decision, reason, attacks_completed, total_attacks):
    return await move_for_ai_action(db, session=session, combat=combat, actor=actor,
        destination=destination, user_id=user_id, continuation={
            'target_id': target_id, 'decision': decision, 'reason': reason,
            'attacks_completed': attacks_completed, 'total_attacks': total_attacks})


async def move_for_ai_action(db, *, session, combat, actor, destination, user_id, continuation):
    from api.combat.movement import _execute_combat_move
    from api.combat.schemas import MoveRequest
    request = MoveRequest(entity_id=str(movement_value(actor, "id")), to_x=destination['x'], to_y=destination['y'],
        combat_id=str(combat.id), expected_turn_token=turn_token(combat), request_id=str(uuid4()))
    # The old AI destination picker is less strict than the shared movement
    # rules. Reject its proposal before staging any trigger, without stranding
    # an autonomous turn on an inadmissible route (fear, corners, dragging).
    from services.combat_move_route_service import _plan
    try:
        route = await _plan(db, session, combat, request, actor)
    except HTTPException as exc:
        if exc.status_code != 400:
            raise
        return {'entity_positions': deepcopy(combat.entity_positions),
            'movement_stop': {'reason': 'route_unavailable'},
            'narration': f'{movement_value(actor, "name")}无法沿计划路线移动：{exc.detail}'}
    from services.combat_ai_reaction_policy_service import use_evasive_for_ai_route
    if use_evasive_for_ai_route(session, combat, actor, route):
        request.evasive_footwork = True
    state = get_turn_state(combat, movement_value(actor, "id"))
    # Keep the existing private storage key for saved games. action_type
    # distinguishes a paid simple action from an attack still to execute.
    state['ai_attack_continuation'] = {**deepcopy(continuation),
        'movement': {'request_id': request.request_id, 'completed': False}}
    save_turn_state(combat, movement_value(actor, "id"), state)
    moved = await _execute_combat_move(str(session.id), request, db, user_id, ai_controlled=True)
    if not moved.get('combat_over'):
        record_ai_move_result(combat, movement_value(actor, "id"), request, moved)
    return moved


def paused_ai_move(combat, actor, moved):
    return {**moved, 'actor_id': str(movement_value(actor, "id")), 'actor_name': movement_value(actor, "name"), 'damage': 0,
        'next_turn_index': combat.current_turn_index, 'round_number': combat.round_number,
        'player_targeted': True, 'player_can_react': bool(moved.get('reaction_prompt')),
        'narration': moved.get('narration') or f'{movement_value(actor, "name")}等待移动中的反应结算。'}
