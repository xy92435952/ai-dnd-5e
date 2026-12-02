"""Keep a hazard's dice and failed save until its owner decides on Indomitable."""
from copy import deepcopy

from fastapi import HTTPException

from models import Character, GameLog
from services.combat_hazard_service import (
    apply_movement_hazard, movement_contacts_ground,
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
    continuation = value.get('continuation')
    saved = continuation if isinstance(continuation, dict) else {}
    private = (saved.get('kind') in {'hazard_save', 'concentration', 'reaction_spell_save', 'control_damage_save'}
        or saved.get('hazard_concentration') or saved.get('source') == 'ray_spell'
        or saved.get('ray_after_origin') or (saved.get('pending_hit') or {}).get('ray_after_origin'))
    return {key: public_hazard_choices(item) for key, item in value.items()
        if key not in {'ray_after_origin', 'ray_rebuke_event', 'active_rebuke_event', 'reaction_spell_origin',
                       'hazard_absorb', 'hazard_absorption_choice'}
        and not (private and key == 'continuation')}


async def movement_hazard_with_choice(db, *, session, combat, entity_id, position, owner_id, request_id=None):
    return await hazard_with_choice(db, session=session, combat=combat, entity_id=entity_id,
        position=position, continuation={'source': 'ordinary_move', 'movement_owner_id': str(owner_id),
            'movement_request_id': request_id})


async def hazard_with_choice(db, *, session, combat, entity_id, position, continuation, damage_resolver=None,
        hazard_descriptor=None):
    # Only contacts with a durable parent can open a hostile defense window.
    if hazard_descriptor is None and not movement_contacts_ground(combat, entity_id):
        return None, None
    character = await db.get(Character, entity_id)
    from services.combat_banishment_service import is_banished
    enemy = next((e for e in (session.game_state or {}).get('enemies', []) if str(e.get('id')) == str(entity_id)), None)
    if is_banished(character or enemy):
        return None, None
    if character is None:
        from services.enemy_hazard_parent_service import supports_enemy_hazard
        if enemy is not None and supports_enemy_hazard(continuation):
            from services.combat_hazard_service import resolve_described_hazard
            from services.enemy_hazard_absorb_service import begin_enemy_hazard

            hazard = (resolve_described_hazard(hazard_descriptor) if hazard_descriptor is not None
                else resolve_movement_hazard(combat.grid_data, position))
            if not hazard:
                return None, None
            if continuation['source'] in {'turn_start', 'banishment_return'}:
                hazard['trigger'] = 'banishment_return' if continuation.get('return_event_id') else 'turn_start'
            elif continuation['source'] == 'pushing':
                hazard['trigger'] = 'forced_movement'
            elif continuation['source'] == 'reaction_move':
                hazard['trigger'] = 'reaction_movement'
            return await begin_enemy_hazard(db, session=session, combat=combat, enemy=enemy,
                hazard=hazard, continuation=continuation)
        if hazard_descriptor is not None:
            from sqlalchemy.orm.attributes import flag_modified
            from services.combat_hazard_service import resolve_described_hazard, apply_hazard_damage_to_enemy
            from services.combat_enemy_damage_service import finish_enemy_injury_result
            if enemy is None:
                raise HTTPException(409, '返场危险的目标已缺失，请恢复原目标。')
            result = apply_hazard_damage_to_enemy(enemy, resolve_described_hazard(hazard_descriptor))
            session.game_state = {**session.game_state, 'enemies': list(session.game_state['enemies'])}
            flag_modified(session, 'game_state')
            await finish_enemy_injury_result(db, session, list(session.game_state['enemies']), result, combat=combat)
            return result, None
        if damage_resolver:
            return await damage_resolver(), None
        result = await apply_movement_hazard(db=db, session=session, combat_state=combat,
            entity_id=entity_id, position=position)
        if result and continuation['source'] == 'turn_start':
            result['trigger'] = 'turn_start'
        return result, None
    from services.combat_hazard_service import resolve_described_hazard
    hazard = (resolve_described_hazard(hazard_descriptor) if hazard_descriptor is not None
        else resolve_movement_hazard(combat.grid_data, position))
    if not hazard:
        return None, None
    if continuation['source'] in {'turn_start', 'banishment_return'}:
        hazard['trigger'] = 'banishment_return' if continuation.get('return_event_id') else 'turn_start'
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
    from services.combat_hazard_concentration_service import apply_hazard_with_concentration
    result, prompt = await apply_hazard_with_concentration(db, session=session, combat=combat, character=character,
        continuation={**deepcopy(continuation), 'hazard': hazard, 'position': deepcopy(position)}, save=save)
    return (None if prompt else result), prompt


async def resume_hazard_save(db, *, session, combat, character, req, continuation, save, user_id=None):
    from services.combat_hazard_absence_service import hazard_position_matches
    if req.target_id not in {None, str(character.id)} or req.pending_spell_id:
        raise HTTPException(409, '环境豁免目标不匹配，请刷新。')
    if continuation.get('source') == 'area_push_fall':
        from services.combat_area_push_fall_service import resume_area_push_fall_hazard
        return await resume_area_push_fall_hazard(db, session=session, combat=combat, character=character,
            req=req, continuation=continuation, save=save)
    if continuation.get('source') == 'area_push':
        from services.combat_area_push_continuation_service import resume_area_push_hazard
        return await resume_area_push_hazard(db, session=session, combat=combat, character=character,
            req=req, continuation=continuation, save=save)
    if continuation.get('source') == 'feather_fall_expiration':
        from services.combat_turn_start_hazard_service import resume_turn_start_feather_expiration
        return await resume_turn_start_feather_expiration(db, session=session, combat=combat, character=character,
            req=req, continuation=continuation, save=save, user_id=user_id)
    if continuation.get('source') == 'boss_fall_damage':
        from services.combat_boss_fall_service import resume_boss_fall_concentration
        return await resume_boss_fall_concentration(db, session=session, combat=combat, character=character,
            req=req, continuation=continuation, save=save, user_id=user_id)
    if continuation.get('source') == 'ai_recharge_fall':
        from services.combat_recharge_fall_service import resume_recharge_fall_concentration
        return await resume_recharge_fall_concentration(db, session=session, combat=combat, character=character,
            req=req, continuation=continuation, save=save)
    if continuation.get('source') == 'shove_fall':
        from services.combat_shove_fall_service import resume_shove_fall_hazard
        return await resume_shove_fall_hazard(db, session=session, combat=combat, character=character,
            req=req, continuation=continuation, save=save)
    if continuation.get('source') == 'linked_pushing_fall':
        from services.combat_linked_pushing_fall_service import resume_linked_pushing_concentration
        return await resume_linked_pushing_concentration(db, session=session, combat=combat, character=character,
            req=req, continuation=continuation, save=save)
    if continuation.get('source') == 'pushing':
        if continuation.get('movement_depth') is not None:
            from services.combat_movement_pushing_service import resume_reaction_push_hazard
            return await resume_reaction_push_hazard(db, session=session, combat=combat, character=character,
                req=req, continuation=continuation, save=save)
        from services.combat_pushing_hazard_service import resume_pushing_hazard
        return await resume_pushing_hazard(db, session=session, combat=combat, character=character,
            req=req, continuation=continuation, save=save)
    if continuation.get('source') == 'arcane_charge':
        from services.arcane_charge_hazard_service import resume_arcane_charge_hazard
        return await resume_arcane_charge_hazard(db, session=session, combat=combat, character=character,
            req=req, continuation=continuation, save=save)
    if continuation.get('source') == 'reaction_move_fall':
        from services.combat_reaction_move_fall_service import resume_reaction_move_fall_hazard
        return await resume_reaction_move_fall_hazard(db, session=session, combat=combat, character=character,
            req=req, continuation=continuation, save=save)
    if continuation.get('source') == 'reaction_move':
        from services.combat_reaction_hazard_service import resume_reaction_hazard
        return await resume_reaction_hazard(db, session=session, combat=combat, character=character,
            req=req, continuation=continuation, save=save)
    if continuation.get('source') == 'banishment_return':
        from services.combat_banishment_return_command_service import resume_return_command_hazard
        return await resume_return_command_hazard(db, session=session, combat=combat, character=character,
            req=req, continuation=continuation, save=save)
    if continuation.get('source') == 'turn_start':
        from services.combat_turn_start_hazard_service import resume_turn_start_hazard
        return await resume_turn_start_hazard(db, session=session, combat=combat, character=character,
            req=req, continuation=continuation, save=save)
    owner = continuation['movement_owner_id']
    frame = movement_frame(combat, owner, 0)
    if (continuation.get('source') != 'ordinary_move' or not frame or frame.get('phase') != 'hazard'
            or not hazard_position_matches(combat, character, continuation)
            or str(character.id) not in (frame.get('hazard_targets') or [])):
        raise HTTPException(409, '危险地形豁免的移动或位置已经改变，请刷新。')
    from services.combat_hazard_concentration_service import apply_hazard_with_concentration
    result, prompt = await apply_hazard_with_concentration(db, session=session, combat=combat,
        character=character, continuation=continuation, save=save, req=req)
    if not prompt:
        frame['hazard_results'] = {**frame.get('hazard_results', {}), str(character.id): deepcopy(result)}
        save_movement_frame(combat, owner, frame)
    narration = hazard_result_to_log_text(result)
    if not prompt:
        db.add(GameLog(session_id=session.id, role='system', content=narration,
            log_type='combat', dice_result={'hazard': result}))
    response = hazard_choice_response(character, req, result, save, narration, prompt=prompt,
        concentration=bool(continuation.get('completed_hazard')),
        control_damage='hazard_control_checkpoint' in continuation)
    from services.combat_hazard_concentration_service import refresh_hazard_receipts
    refresh_hazard_receipts(session, combat, continuation, response)
    return response


def hazard_wait_identity(prompt):
    """The paid spell identity survives each nested Counterspell choice."""
    return (prompt['instant_spell_id'] if (prompt.get('hazard_absorb_counterspell')
        or prompt.get('return_feather_fall_counterspell') or prompt.get('confusion_shield_counterspell')
        or prompt.get('confusion_absorb_counterspell') or prompt.get('confusion_ready_defense_counterspell')
        or prompt.get('reaction_move_feather_fall_counterspell'))
        else prompt['pending_reaction_id'])


def hazard_choice_response(character, req, result, save, narration, *, prompt=None, concentration=False, control_damage=False):
    from services.combat_temporary_hp_service import build_character_target_state
    target = {**build_character_target_state(character), 'class_resources': dict(character.class_resources or {})}
    counter = bool(prompt and prompt.get('hazard_absorb_counterspell') is True)
    absorption = counter or bool(prompt and prompt.get('trigger') == 'hazard_absorb')
    from services.combat_hazard_control_save_service import is_hazard_control_prompt
    control_wait = is_hazard_control_prompt(prompt)
    if counter:
        narration += ' 本次伤害尚未结算，等待吸收元素的反制链完成。'
    elif absorption:
        narration += ' 本次伤害尚未结算，等待吸收元素或放弃。'
    elif control_wait:
        narration += ' 本次伤害已结算，等待持续效果的受伤豁免选择。'
    elif prompt:
        narration += ' 本次伤害已结算，等待专注豁免选择。'
    response = {'action': 'saving_throw', 'reaction_type': req.reaction_type,
        'pending_reaction_id': req.pending_reaction_id, 'reaction_resolved': True,
        'pending_save': bool(prompt) and not absorption, 'pending_damage': absorption,
        'pending_defense': absorption, 'reaction_prompt': prompt, 'narration': narration,
        'target_id': str(character.id), 'target_state': target, 'actor_state': target,
        'class_resources': dict(character.class_resources or {}),
        'reaction_effect': {'save': save, 'hazard': result}, 'dice_result': {'hazard': result}}
    if control_wait or control_damage:
        response['pending_after_damage'] = control_wait
    if control_damage:
        response['reaction_effect']['type'] = 'condition_damage_save_choice'
    if counter:
        response['pending_counterspell'] = True
    if result.get('cancelled') or result.get('concentration_choice_cancelled'):
        response.update(cancelled=True, cancellation_reason='participant_absent',
            cancelled_action='concentration' if result.get('concentration_choice_cancelled') else 'hazard')
    if result.get('concentration_check'):
        response['concentration_check'] = deepcopy(result['concentration_check'])
        response['dice_result']['concentration_check'] = deepcopy(result['concentration_check'])
    if save and save.get('indomitable') and not response.get('cancelled'):
        reroll = save['indomitable']
        response['dice_roll'] = {'faces': 20, 'result': reroll['rolled_result'], 'rolls': reroll['rolls'],
            'count': len(reroll['rolls']), 'label': (
                '不屈：受伤豁免' if control_damage else '不屈：专注豁免' if concentration else '不屈：环境豁免')}
    return response
