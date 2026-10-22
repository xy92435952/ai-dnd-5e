"""Keep a hazard's dice and failed save until its owner decides on Indomitable."""
from copy import deepcopy

from fastapi import HTTPException

from models import Character, GameLog
from services.combat_hazard_service import (
    apply_movement_hazard, apply_hazard_damage_to_character, movement_contacts_ground,
    resolve_movement_hazard, resolve_hazard_entity_save, hazard_result_to_log_text,
)
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame, save_movement_frame
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.indomitable_service import PENDING_INDOMITABLE, can_reroll_save, build_indomitable_prompt


def public_hazard_choices(value):
    """Saved hazard payloads are server continuation data, even for their owner."""
    if isinstance(value, list):
        return [public_hazard_choices(item) for item in value]
    if not isinstance(value, dict):
        return value
    private = (value.get('continuation') or {}).get('kind') == 'hazard_save'
    return {key: public_hazard_choices(item) for key, item in value.items()
        if not (private and key == 'continuation')}


async def movement_hazard_with_choice(db, *, session, combat, entity_id, position, owner_id):
    return await hazard_with_choice(db, session=session, combat=combat, entity_id=entity_id,
        position=position, continuation={'source': 'ordinary_move', 'movement_owner_id': str(owner_id)})


async def hazard_with_choice(db, *, session, combat, entity_id, position, continuation, damage_resolver=None):
    # Movement families can preserve their own damage/concentration handler.
    # A resolver receives the already rolled hazard and completed save together.
    if not movement_contacts_ground(combat, entity_id):
        return None, None
    character = await db.get(Character, entity_id)
    if character is None:
        if damage_resolver:
            return await damage_resolver(), None
        result = await apply_movement_hazard(db=db, session=session, combat_state=combat,
            entity_id=entity_id, position=position)
        if result and continuation['source'] == 'turn_start':
            result['trigger'] = 'turn_start'
        return result, None
    hazard = resolve_movement_hazard(combat.grid_data, position)
    if not hazard:
        return None, None
    if continuation['source'] == 'turn_start':
        hazard['trigger'] = 'turn_start'
    save = resolve_hazard_entity_save(character, hazard, session=session)
    if save and can_reroll_save(character, save):
        prompt = build_indomitable_prompt(character, combat, save,
            context=f"{hazard['label']}的{save['ability'].upper()}豁免",
            continuation={**deepcopy(continuation), 'kind': 'hazard_save', 'turn_token': turn_token(combat),
                'hazard': deepcopy(hazard), 'position': deepcopy(position)})
        state = get_turn_state(combat, entity_id)
        state[PENDING_INDOMITABLE] = prompt
        save_turn_state(combat, entity_id, state)
        return None, public_hazard_choices(prompt)
    if damage_resolver:
        return await damage_resolver(hazard=hazard, saving_throw=save), None
    return apply_hazard_damage_to_character(character, hazard, saving_throw=save), None


async def resume_hazard_save(db, *, session, combat, character, req, continuation, save):
    if continuation.get('source') == 'pushing':
        from services.combat_pushing_hazard_service import resume_pushing_hazard
        return await resume_pushing_hazard(db, session=session, combat=combat, character=character,
            req=req, continuation=continuation, save=save)
    if continuation.get('source') == 'arcane_charge':
        from services.arcane_charge_hazard_service import resume_arcane_charge_hazard
        return await resume_arcane_charge_hazard(db, session=session, combat=combat, character=character,
            req=req, continuation=continuation, save=save)
    if continuation.get('source') == 'reaction_move':
        from services.combat_reaction_hazard_service import resume_reaction_hazard
        return await resume_reaction_hazard(db, session=session, combat=combat, character=character,
            req=req, continuation=continuation, save=save)
    if continuation.get('source') == 'turn_start':
        from services.combat_turn_start_hazard_service import resume_turn_start_hazard
        return await resume_turn_start_hazard(db, session=session, combat=combat, character=character,
            req=req, continuation=continuation, save=save)
    owner = continuation['movement_owner_id']
    frame = movement_frame(combat, owner, 0)
    if (continuation.get('source') != 'ordinary_move' or not frame or frame.get('phase') != 'hazard'
            or (combat.entity_positions or {}).get(str(character.id)) != continuation['position']
            or str(character.id) not in (frame.get('hazard_targets') or [])):
        raise HTTPException(409, '危险地形豁免的移动或位置已经改变，请刷新。')
    result = apply_hazard_damage_to_character(character, continuation['hazard'], saving_throw=save)
    frame['hazard_results'] = {**frame.get('hazard_results', {}), str(character.id): deepcopy(result)}
    save_movement_frame(combat, owner, frame)
    narration = hazard_result_to_log_text(result)
    db.add(GameLog(session_id=session.id, role='system', content=narration,
        log_type='combat', dice_result={'hazard': result}))
    return hazard_choice_response(character, req, result, save, narration)


def hazard_choice_response(character, req, result, save, narration):
    from services.combat_temporary_hp_service import build_character_target_state
    target = {**build_character_target_state(character), 'class_resources': dict(character.class_resources or {})}
    response = {'action': 'saving_throw', 'reaction_type': req.reaction_type,
        'pending_reaction_id': req.pending_reaction_id, 'reaction_resolved': True,
        'pending_save': False, 'reaction_prompt': None, 'narration': narration,
        'target_id': str(character.id), 'target_state': target, 'actor_state': target,
        'class_resources': dict(character.class_resources or {}),
        'reaction_effect': {'save': save, 'hazard': result}, 'dice_result': {'hazard': result}}
    if save.get('indomitable'):
        reroll = save['indomitable']
        response['dice_roll'] = {'faces': 20, 'result': reroll['rolled_result'], 'rolls': reroll['rolls'],
            'count': 1, 'label': '不屈：环境豁免'}
    return response
