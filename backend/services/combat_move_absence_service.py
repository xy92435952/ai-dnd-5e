"""Close a saved ordinary move after removal, retaining only traversed costs."""
from copy import deepcopy

from sqlalchemy.orm.attributes import flag_modified

from services.combat_movement_actor_service import movement_value
from services.combat_turn_state_service import get_turn_state


def cancel_absent_move(combat, req, actor, frame, *, session=None):
    from api.combat.movement import _build_movement_payload
    from services.combat_evasive_service import stop_evasive
    from services.combat_movement_rules_service import StandUpResult
    from services.combat_move_continuation_service import public_move_state

    state = get_turn_state(combat, req.entity_id)
    # x/y describe the last occupied square for the existing move contract;
    # entity_positions is authoritative and must not restore a removed token.
    last = frame['origin']
    stop = {'reason': 'banished', 'to': None}
    positions = dict(combat.entity_positions or {})
    positions.pop(req.entity_id, None)
    from services.mending_contact_events_service import forget_displaced_contacts
    forget_displaced_contacts(session, combat.entity_positions, positions)
    combat.entity_positions = positions
    flag_modified(combat, 'entity_positions')
    stop_evasive(req.entity_id)
    conditions = list(movement_value(actor, 'conditions', []) or [])
    if frame.get('terminal_move_response'):
        # A landing hazard already has its own saved HP/save checkpoint.
        # Finish that checkpoint without reconstructing a nonexistent leg.
        from services.combat_jump_hazard_service import resume_landing_response
        result = resume_landing_response(actor, frame)
        result.update(entity_positions=positions, movement_stop=stop)
        result['movement']['movement_stop'] = stop
        return result
    entered = frame['phase'] in {'ready', 'hazard'}
    cost = frame['movement_cost'] if entered else 0
    detail = deepcopy(frame['movement_cost_breakdown']) if entered else {}
    stand = StandUpResult(turn_state=state, conditions=conditions,
        stood_up=frame['stand']['stood_up'], movement_cost=frame['stand']['movement_cost'])
    movement = _build_movement_payload(entity_id=req.entity_id, entity_name=movement_value(actor, 'name', '未知'),
        start=frame['movement_start'], destination=last, moved_distance=frame['moved_distance'] if entered else 0,
        movement_cost=cost, movement_cost_breakdown=detail, movement_stop=stop, stand_result=stand,
        turn_state=state, grapple_drag=frame.get('grapple_drag') if entered else None)
    if frame.get('evasive'):
        movement['evasive_footwork'] = {**frame['evasive'], 'ended': True}
    hazards = [value for value in (frame.get('hazard_results') or {}).values() if value]
    return {'entity_id': req.entity_id, **last, 'entity_positions': positions,
        'pending_movement': False, 'pending_save': False, 'reaction_prompt': None,
        'movement': movement, 'dice_result': deepcopy(movement), 'special_action': deepcopy(movement),
        'movement_stop': stop, 'movement_cost': cost, 'movement_steps': movement['steps'],
        'movement_path': movement['movement_path'], 'turn_state': public_move_state(state),
        'movement_used': state.get('movement_used', 0), 'movement_max': state.get('movement_max', 0),
        'conditions': conditions, 'stood_up': stand.stood_up, 'stand_up_cost': stand.movement_cost,
        'opportunity_attacks': [{'attacker': item['attacker'], 'target': item['target'], **deepcopy(item['result'])}
            for item in frame.get('opportunities', [])],
        'ready_action_results': deepcopy(frame.get('ready_actions') or []),
        'hazard_results': hazards, 'hazard_result': hazards[-1] if hazards else None,
        'grapple_drag': deepcopy(movement.get('grapple_drag')), 'combat_over': False, 'outcome': None}
