"""An AI approach uses ordinary movement and resumes its saved attack decision."""
from copy import deepcopy
from uuid import uuid4
from fastapi import HTTPException

from services.combat_death_save_service import turn_token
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
    movement.update(completed=not result.get('pending_movement'), result=deepcopy({key: result.get(key)
        for key in ('movement', 'movement_stop', 'ready_action_results', 'opportunity_attacks', 'entity_positions')}))
    parent['movement'] = movement
    save_turn_state(combat, actor_id, {**state, 'ai_attack_continuation': parent})


async def move_before_ai_attack(db, *, session, combat, actor, destination, user_id,
        target_id, decision, reason, attacks_completed, total_attacks):
    from api.combat.movement import _execute_combat_move
    from api.combat.schemas import MoveRequest
    request = MoveRequest(entity_id=str(actor.id), to_x=destination['x'], to_y=destination['y'],
        combat_id=str(combat.id), expected_turn_token=turn_token(combat), request_id=str(uuid4()))
    # The old AI destination picker is less strict than the shared movement
    # rules. Reject its proposal before staging any trigger, without stranding
    # an autonomous turn on an inadmissible route (fear, corners, dragging).
    from services.combat_move_route_service import _plan
    try:
        await _plan(db, session, combat, request, actor)
    except HTTPException as exc:
        if exc.status_code != 400:
            raise
        return {'entity_positions': deepcopy(combat.entity_positions),
            'movement_stop': {'reason': 'route_unavailable'},
            'narration': f'{actor.name}无法沿计划路线接近目标：{exc.detail}'}
    state = get_turn_state(combat, actor.id)
    state['ai_attack_continuation'] = {'target_id': target_id, 'decision': deepcopy(decision), 'reason': reason,
        'attacks_completed': attacks_completed, 'total_attacks': total_attacks,
        'movement': {'request_id': request.request_id, 'completed': False}}
    save_turn_state(combat, actor.id, state)
    moved = await _execute_combat_move(str(session.id), request, db, user_id, ai_controlled=True)
    if not moved.get('combat_over'):
        record_ai_move_result(combat, actor.id, request, moved)
    return moved


def paused_ai_move(combat, actor, moved):
    return {**moved, 'actor_id': str(actor.id), 'actor_name': actor.name, 'damage': 0,
        'next_turn_index': combat.current_turn_index, 'round_number': combat.round_number,
        'player_targeted': True, 'player_can_react': bool(moved.get('reaction_prompt')),
        'narration': moved.get('narration') or f'{actor.name}等待移动中的反应结算。'}
