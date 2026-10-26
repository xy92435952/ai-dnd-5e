"""A hazard child resumes one participant of a paid reaction-movement step."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_hazard_decision_service import hazard_with_choice, hazard_choice_response
from services.combat_hazard_service import hazard_result_to_log_text
from services.combat_movement_frame_service import movement_frame, save_movement_frame
from services.combat_pushing_service import _hazard_damage


async def reaction_hazard_with_choice(db, *, session, combat, entity_id, position, owner_id, depth, participant):
    async def apply_damage(**resolved):
        return await _hazard_damage(db, session, combat,
            list((session.game_state or {}).get('enemies') or []), entity_id, position, **resolved)
    return await hazard_with_choice(db, session=session, combat=combat, entity_id=entity_id, position=position,
        continuation={'source': 'reaction_move', 'movement_owner_id': str(owner_id),
            'movement_depth': depth, 'participant_index': participant}, damage_resolver=apply_damage)


async def resume_reaction_hazard(db, *, session, combat, character, req, continuation, save):
    from services.combat_hazard_absence_service import hazard_position_matches
    owner = continuation['movement_owner_id']
    frame = movement_frame(combat, owner, continuation['movement_depth'])
    participant = continuation['participant_index']
    triggers = ((frame or {}).get('step') or {}).get('triggers') or []
    if (not frame or frame.get('kind') != 'reaction' or frame.get('phase') != 'hazard'
            or frame.get('ready_trigger_index') != participant or not 0 <= participant < len(triggers)
            or triggers[participant]['target_id'] != str(character.id)
            or triggers[participant]['to'] != continuation['position']
            or not hazard_position_matches(combat, character, continuation)):
        raise HTTPException(409, '反应移动的危险豁免或受害者位置已经改变，请刷新。')
    from services.combat_hazard_concentration_service import apply_hazard_with_concentration
    result, prompt = await apply_hazard_with_concentration(db, session=session, combat=combat,
        character=character, continuation=continuation, save=save, req=req)
    result['trigger'] = 'reaction_movement'
    if not prompt:
        frame['result']['hazards'].append(deepcopy(result))
        save_movement_frame(combat, owner, frame)
    # The existing movement parent persists the completed route and all receipts;
    # Ready's finisher writes its hazard logs once after the chain finishes.
    response = hazard_choice_response(character, req, result, save, hazard_result_to_log_text(result), prompt=prompt,
        concentration=bool(continuation.get('completed_hazard')))
    from services.combat_hazard_concentration_service import refresh_hazard_receipts
    refresh_hazard_receipts(session, combat, continuation, response)
    return response
