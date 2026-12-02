"""Resume an interrupted jump's fall or landing save without traversing another leg."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import save_movement_frame
from services.combat_turn_state_service import get_turn_state


def sync_authored_jump_position(combat, identity, response):
    positions = deepcopy(combat.entity_positions)
    point = positions[identity]
    response.update(x=point['x'], y=point['y'], positions=positions, entity_positions=positions)
    response['movement'].update(to=deepcopy(point), position=deepcopy(point))


async def pause_landing_response(db, session, combat, req, route, response, merged, prompt):
    from api.combat._shared import _build_combat_snapshot
    from services.combat_fall_move_service import TRIGGER as FALL_TRIGGER
    from services.combat_hazard_control_save_service import is_hazard_control_prompt
    from services.combat_move_continuation_service import public_move_state
    # This terminal frame owns no further route legs. The movement wrapper still
    # owns the transaction and refreshes the root and every earlier child receipt.
    saved = {key: deepcopy(value) for key, value in response.items()
        if key not in {'combat', 'turn_state', 'reaction_prompt'}}
    frame = {'request': req.model_dump(), 'turn_token': turn_token(combat),
        'origin': deepcopy(combat.entity_positions[req.entity_id]), 'phase': 'hazard',
        'hazard_targets': [req.entity_id], 'hazard_results': {},
        'route': deepcopy(route), 'terminal_move_response': saved,
        'opportunities': [], 'ready_actions': []}
    waiting_for_fall = prompt.get('trigger') == FALL_TRIGGER
    if waiting_for_fall:
        frame['fall_wait'] = prompt['pending_reaction_id']
    save_movement_frame(combat, req.entity_id, frame)
    waiting_for_damage = prompt.get('trigger') == 'hazard_absorb'
    narration = (' 等待羽落术选择。' if waiting_for_fall else ' 等待处理落地环境元素伤害。'
                 if waiting_for_damage else ' 等待落地危险的豁免选择。')
    merged.update(pending_movement=True, pending_save=not (waiting_for_fall or waiting_for_damage),
        reaction_prompt=prompt, narration=merged['narration'] + narration,
        **({'pending_damage': True} if waiting_for_fall else {}),
        **({'pending_after_damage': True} if is_hazard_control_prompt(prompt) else {}),
        turn_state=public_move_state(get_turn_state(combat, req.entity_id)),
        combat=await _build_combat_snapshot(db, session, combat, viewer_character_id=req.entity_id))
    return merged


async def resume_landing_response(db, session, combat, actor, frame):
    from services.combat_jump_service import finish_interrupted_jump_impact, settle_unconscious_landing
    result = deepcopy(frame['terminal_move_response'])
    hazard = deepcopy((frame.get('hazard_results') or {}).get(str(actor.id)))
    if not hazard:
        raise HTTPException(409, '落地危险仍未结算，请先完成豁免选择。')
    jump = result['movement']['jump']
    if jump.get('landing_model') == 'authored_drop':
        await finish_interrupted_jump_impact(db, session, combat, actor, jump, hazard)
        sync_authored_jump_position(combat, str(actor.id), result)
    elif settle_unconscious_landing(actor, jump):
        hazard['conditions'] = list(actor.conditions or [])
    result.update(pending_movement=False, pending_save=False, reaction_prompt=None,
        hazard_result=hazard, hazard_results=[*(result.get('hazard_results') or []), hazard],
        hp_current=actor.hp_current, conditions=list(actor.conditions or []))
    result['movement']['conditions'] = list(actor.conditions or [])
    return result
