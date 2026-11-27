"""Character Ready movement uses an independent full-speed reaction allowance."""
from copy import deepcopy

from fastapi import HTTPException

from models import GameLog
from services.combat_movement_cost_service import build_movement_path_cells
from services.combat_reaction_movement_service import plan_reaction_movement, execute_reaction_movement
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.combat_movement_actor_service import movement_value


async def plan_character_ready_move(db, *, session, combat, actor, destination, evasive_footwork=False):
    if not isinstance(destination, dict) or any(type(destination.get(key)) is not int for key in ('x', 'y')):
        raise HTTPException(400, '准备移动需要有效目的地。')
    origin = (combat.entity_positions or {}).get(str(movement_value(actor, 'id')))
    if not origin or origin == destination:
        raise HTTPException(400, '准备移动需要离开当前格。')
    from services.combat_grapple_drag_service import _grid_dimensions
    width, height = _grid_dimensions(combat.grid_data or {})
    if not (0 <= destination['x'] < width and 0 <= destination['y'] < height):
        raise HTTPException(400, '准备移动目的地超出棋盘。')
    path = [{key: cell[key] for key in ('x', 'y')} for cell in build_movement_path_cells(origin, destination)]
    return await plan_reaction_movement(db, session=session, combat=combat, actor=actor,
        path=path, stand_up=True, speed_fraction=1, evasive_footwork=evasive_footwork)


async def resolve_character_ready_move(db, *, session, combat, actor, moving_id, ready,
        old_pos=None, allow_incoming_reactions=False):
    from services.combat_ready_trigger_service import (
        FRAME, ReadyTriggerPending, clear_ready_trigger, ready_action_before_release,
    )
    state = get_turn_state(combat, movement_value(actor, 'id'))
    summary = {'type': 'ready_action', 'action_type': 'move', 'actor_id': str(movement_value(actor, 'id')),
        'actor_name': movement_value(actor, 'name'), 'target_id': moving_id, 'target_name': ready.get('target_name') or moving_id,
        'trigger': ready.get('trigger', 'target_moves'), 'trigger_match': ready.get('trigger_match', 'any_movement'),
        'condition_text': ready.get('condition_text'),
        **({'actor_is_enemy': True} if isinstance(actor, dict) else {})}
    try:
        plan = await plan_character_ready_move(db, session=session, combat=combat, actor=actor,
            destination=ready.get('move_to'), evasive_footwork=bool(ready.get('evasive_footwork')))
    except HTTPException as exc:
        clear_ready_trigger(combat, movement_value(actor, 'id'))
        state = get_turn_state(combat, movement_value(actor, 'id'))
        state.pop('ready_action', None)
        state['ready_action_failed'] = {'reason': exc.detail, 'triggered_by': moving_id}
        save_turn_state(combat, movement_value(actor, 'id'), state)
        result = {**summary, 'applied': False, 'reason': exc.detail}
        db.add(GameLog(session_id=str(session.id), role='system', log_type='combat',
            content=f"{movement_value(actor, 'name')}准备移动未执行：{exc.detail}", dice_result=result))
        return result

    if allow_incoming_reactions and not isinstance(actor, dict):
        try:
            await ready_action_before_release(db, session, combat, actor, moving_id, ready, old_pos)
        except ReadyTriggerPending as waiting:
            return waiting.result
    trigger = get_turn_state(combat, movement_value(actor, 'id')).get(FRAME) or {}
    ready_move_origin = trigger.get('ready_move_origin') if trigger.get('decision') == 'ready_move' else None
    clear_ready_trigger(combat, movement_value(actor, 'id'))
    state = get_turn_state(combat, movement_value(actor, 'id'))
    # Remove the declaration before nested movement triggers inspect this actor.
    state.pop('ready_action', None)
    save_turn_state(combat, movement_value(actor, 'id'), state)
    source = {'kind': 'ready', 'summary': deepcopy(summary), 'plan': deepcopy(plan),
        'parent_owner_id': ready.get('_movement_owner_id', moving_id),
        'parent_depth': ready.get('_movement_depth', 0), 'depth': ready.get('_movement_depth', 0) + 1}
    if ready_move_origin:
        source['ready_move_origin'] = deepcopy(ready_move_origin)
    movement = await execute_reaction_movement(db, session=session, combat=combat, actor=actor,
        path=plan['path'], stand_up=plan['stand_up'], protected_target_id=None, speed_fraction=1,
        evasive_footwork=bool(ready.get('evasive_footwork')), source=source if allow_incoming_reactions else None)
    return finish_character_ready_move(db, session=session, combat=combat, actor=actor, source=source, movement=movement)


def finish_character_ready_move(db, *, session, combat, actor, source, movement):
    from services.combat_ready_action_service import _flatten_opportunity_results
    from services.combat_move_continuation_service import public_move_state
    summary, plan = source['summary'], source['plan']
    moving_id = summary['target_id']
    pending = bool(movement.get('pending_movement'))
    movement = deepcopy(movement)
    opportunities = _flatten_opportunity_results(movement['opportunity_results'])
    for attack in opportunities:
        attack.update(ready_action=True, ready_actor_id=str(movement_value(actor, 'id')), ready_target_id=moving_id)
    from services.combat_hazard_service import hazard_result_to_log_text
    for hazard in movement['hazards']:
        if hazard.get('trigger') != 'fall_damage':
            hazard['trigger'] = 'movement_hazard'
        hazard.update(ready_action=True, ready_actor_id=str(movement_value(actor, 'id')), ready_target_id=moving_id)
        text = hazard_result_to_log_text(hazard)
        if text and not pending:
            db.add(GameLog(session_id=str(session.id), role='system', log_type='combat', content=text, dice_result={'hazard': hazard}))
    result = {**summary, 'applied': True, 'from': movement['from'], 'to': movement['to'],
        'steps': len(movement['path']), 'distance_ft': movement['distance_ft'],
        'cost_ft': movement['cost_ft'], 'budget_ft': movement['budget_ft'],
        'path': movement['path'], 'actor_state': movement['actor_state'], 'reaction_used': True,
        'opportunity_attacks': opportunities, 'hazards': movement['hazards'],
        'ready_action_results': movement['ready_action_results'], 'target_results': movement['target_results'],
        'pending_movement': pending, 'reaction_prompt': movement.get('reaction_prompt')}
    if movement['hazards']:
        result['hazard_result'] = movement['hazards'][-1]
    if movement['stop_reason']:
        result.update(attempted_to=plan['to'], movement_stop={'reason': movement['stop_reason'], 'to': movement['to']})
    if movement.get('evasive_footwork'):
        result['evasive_footwork'] = movement['evasive_footwork']
    state = get_turn_state(combat, movement_value(actor, 'id'))
    state['ready_action_resolved'] = deepcopy(result)
    save_turn_state(combat, movement_value(actor, 'id'), state)
    narration = f"准备动作触发：{movement_value(actor, 'name')}移动{movement['distance_ft']:g}尺，消耗本次反应移动额度{movement['cost_ft']:g}尺。"
    if pending:
        narration += '等待途中效果结算。'
    elif movement.get('evasive_footwork'):
        narration += f"闪避步法AC+{movement['evasive_footwork']['ac_bonus']}已随停步结束。"
    if not pending:
        db.add(GameLog(session_id=str(session.id), role='system' if isinstance(actor, dict) else 'player', log_type='combat', content=narration, dice_result=result))
    return {**result, 'entity_positions': deepcopy(combat.entity_positions), 'turn_state': public_move_state(state), 'narration': narration}
