"""Resume a saved failed-save decision through the existing combat command queue."""
from services.combat_reaction_command_service import reaction_command_payload
from fastapi import HTTPException

from services.indomitable_service import PENDING_INDOMITABLE, reroll_failed_save
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.combat_death_save_service import turn_token, finish_turn_death_save
from services.combat_command_service import remember_combat_response
from services.state_revision_service import commit_revisioned


async def resolve_indomitable_decision(db, *, session, combat, character, req, user_id=None):
    state = get_turn_state(combat, character.id)
    pending = state.get(PENDING_INDOMITABLE)
    if (not pending or pending['pending_reaction_id'] != req.pending_reaction_id
            or str(combat.id) != req.combat_id or req.reaction_type not in {'indomitable', 'decline'}):
        raise HTTPException(409, '豁免选择已经改变，请刷新战斗状态。')
    continuation = pending['continuation']
    if continuation['kind'] not in {'death_save', 'end_turn', 'spell_save', 'concentration', 'maneuver_save', 'reaction_spell_save', 'hazard_save'} or continuation['turn_token'] != turn_token(combat):
        raise HTTPException(409, '豁免所属回合已经改变，请刷新。')
    save = pending['save_result']
    if continuation['kind'] == 'spell_save' and (continuation.get('origin') or {}).get('single_rider'):
        from services.combat_single_spell_service import require_single_rider
        require_single_rider(combat, character, req, continuation)
    if continuation['kind'] == 'concentration' and continuation.get('source') == 'single_spell_damage':
        from services.combat_single_spell_service import require_single_concentration
        require_single_concentration(combat, character, req, continuation)
    if continuation['kind'] == 'concentration' and continuation.get('source') == 'missile_spell_damage':
        from services.combat_magic_missile_continuation_service import require_missile_concentration
        require_missile_concentration(combat, character, req, continuation)
    if continuation['kind'] == 'concentration' and continuation.get('source') == 'area_spell_damage':
        from services.combat_area_spell_continuation_service import require_area_concentration
        require_area_concentration(combat, character, req, continuation)
    if continuation['kind'] == 'concentration' and continuation.get('source') == 'acid_spell_damage':
        from services.combat_acid_splash_service import require_acid_concentration
        require_acid_concentration(combat, character, req, continuation)
    if continuation['kind'] == 'concentration' and continuation.get('source') == 'ready_spell_contact':
        from services.combat_ready_contact_service import require_ready_contact
        require_ready_contact(combat, character, req, continuation)
    if continuation['kind'] == 'concentration' and continuation.get('source') == 'ready_spell_damage':
        from services.combat_ready_spell_damage_service import require_ready_damage
        require_ready_damage(combat, character, req, continuation)
    if continuation['kind'] == 'concentration' and continuation.get('source') == 'ai_spell_damage':
        from services.combat_ai_spell_concentration_service import require_ai_spell_concentration
        require_ai_spell_concentration(combat, character, req, continuation)
    if continuation['kind'] == 'concentration' and continuation.get('source') == 'boss_save_damage':
        from services.combat_recharge_sequence_service import require_boss_concentration
        require_boss_concentration(combat, character, req, continuation)
    if continuation.get('hazard_concentration') and continuation.get('source') == 'area_push_fall':
        from services.combat_area_push_fall_service import require_area_push_fall_hazard
        if req.target_id not in {None, str(character.id)} or req.pending_spell_id:
            raise HTTPException(409, '推离坠落专注豁免的目标已经改变，请刷新。')
        require_area_push_fall_hazard(combat, continuation)
    if continuation.get('hazard_concentration') and continuation.get('source') == 'linked_pushing_fall':
        from services.combat_linked_pushing_fall_service import require_linked_pushing_concentration
        if req.target_id not in {None, str(character.id)} or req.pending_spell_id:
            raise HTTPException(409, '推离坠落专注豁免的目标已经改变，请刷新。')
        require_linked_pushing_concentration(combat, continuation)
    if continuation.get('hazard_concentration') and continuation.get('source') == 'reaction_move_fall':
        from services.combat_reaction_move_fall_service import require_reaction_move_fall_hazard
        if req.target_id not in {None, str(character.id)} or req.pending_spell_id:
            raise HTTPException(409, '坠落专注豁免的目标已经改变，请刷新。')
        require_reaction_move_fall_hazard(combat, continuation)
    if continuation.get('hazard_concentration') and continuation.get('source') == 'boss_fall_damage':
        from services.combat_boss_fall_service import require_boss_fall_concentration
        require_boss_fall_concentration(combat, character, req, continuation)
    if continuation.get('hazard_concentration') and continuation.get('source') == 'ai_recharge_fall':
        from services.combat_recharge_fall_service import require_recharge_fall_concentration
        require_recharge_fall_concentration(combat, character, req, continuation)
    expiration = continuation['kind'] == 'concentration' and continuation.get('source') == 'feather_fall_expiration'
    if expiration:
        from services.combat_turn_start_hazard_service import require_turn_start_feather_expiration
        require_turn_start_feather_expiration(session, combat, character, req, continuation)
    if continuation.get('hazard_concentration') and continuation.get('source') == 'shove_fall':
        from services.combat_shove_fall_service import require_shove_hazard
        require_shove_hazard(session, combat, character, req, continuation)
    if continuation['kind'] == 'concentration' and continuation.get('source') == 'ai_recharge_damage':
        from services.combat_recharge_sequence_service import require_recharge_concentration
        require_recharge_concentration(combat, character, req, continuation)
    if continuation['kind'] == 'concentration' and continuation.get('source') == 'ray_spell':
        from services.combat_ray_concentration_service import require_ray_concentration_frame
        require_ray_concentration_frame(combat, character, req, continuation)
    if continuation['kind'] == 'reaction_spell_save':
        from services.combat_rebuke_absence_service import cancel_absent_rebuke_save
        cancelled = await cancel_absent_rebuke_save(db, session=session, combat=combat,
            character=character, req=req, pending=pending, key=PENDING_INDOMITABLE)
        if cancelled is not None:
            from api.combat._shared import _project_ai_control_prompts_for_user
            return await _project_ai_control_prompts_for_user(db, session, user_id, cancelled)
    if not expiration and (continuation['kind'] == 'hazard_save' or continuation.get('hazard_concentration')):
        from services.combat_hazard_absence_service import cancel_absent_hazard_choice
        cancelled = await cancel_absent_hazard_choice(db, session=session, combat=combat,
            character=character, req=req, pending=pending)
        if cancelled is not None:
            if continuation.get('source') in {'ai_recharge_fall', 'boss_fall_damage'}:
                return cancelled
            from api.combat._shared import _project_ai_control_prompts_for_user
            return await _project_ai_control_prompts_for_user(db, session, user_id, cancelled)
    if continuation['kind'] == 'maneuver_save':
        from services.combat_maneuver_save_service import cancel_absent_movement_save
        cancelled = await cancel_absent_movement_save(db, session=session, combat=combat,
            character=character, req=req, prompt=pending)
        if cancelled is not None:
            return cancelled
    if req.reaction_type == 'indomitable':
        from services.combat_concentration_absence_service import cancelled_damage_concentration
        from services.condition_save_source_service import condition_save_still_current
        ended_source = continuation['kind'] == 'end_turn' and not condition_save_still_current(character, continuation['result'])
        if cancelled_damage_concentration(character, continuation) or ended_source:
            from services.indomitable_service import validate_reroll_die
            validate_reroll_die(save, req.indomitable_die)
        else:
            save = reroll_failed_save(character, save, death_save=continuation['kind'] == 'death_save', reroll_die=req.indomitable_die)
    state.pop(PENDING_INDOMITABLE, None)
    save_turn_state(combat, character.id, state)
    if expiration:
        from services.combat_turn_start_hazard_service import resume_turn_start_feather_expiration
        return await resume_turn_start_feather_expiration(db, session=session, combat=combat,
            character=character, req=req, continuation=continuation, save=save, user_id=user_id)
    if continuation['kind'] == 'hazard_save':
        from services.combat_hazard_decision_service import resume_hazard_save
        from api.combat._shared import _project_ai_control_prompts_for_user
        response = await resume_hazard_save(db, session=session, combat=combat, character=character,
            req=req, continuation=continuation, save=save)
        return await _project_ai_control_prompts_for_user(db, session, user_id, response)
    if continuation['kind'] == 'reaction_spell_save':
        from services.combat_reaction_spell_save_service import resume_reaction_spell_save
        from api.combat._shared import _project_ai_control_prompts_for_user
        response = await resume_reaction_spell_save(db, session=session, combat=combat, character=character,
            req=req, continuation=continuation, save=save)
        return await _project_ai_control_prompts_for_user(db, session, user_id, response)
    if continuation['kind'] == 'maneuver_save':
        from services.combat_maneuver_save_service import resume_maneuver_save
        return await resume_maneuver_save(db, session=session, combat=combat, character=character,
            req=req, continuation=continuation, save=save)
    if continuation['kind'] == 'concentration':
        if continuation.get('source') == 'boss_save_damage':
            from services.combat_recharge_sequence_service import resume_boss_concentration
            return await resume_boss_concentration(db, session=session, combat=combat, character=character,
                req=req, continuation=continuation, save=save, user_id=user_id)
        if continuation.get('source') == 'ai_recharge_damage':
            from services.combat_recharge_sequence_service import resume_recharge_concentration
            return await resume_recharge_concentration(db, session=session, combat=combat, character=character,
                req=req, continuation=continuation, save=save, user_id=user_id)
        if continuation.get('source') == 'single_spell_damage':
            from services.combat_single_spell_service import resume_single_concentration
            return await resume_single_concentration(db, session=session, combat=combat, character=character,
                req=req, continuation=continuation, save=save, user_id=user_id)
        if continuation.get('source') == 'missile_spell_damage':
            from services.combat_magic_missile_continuation_service import resume_missile_concentration
            return await resume_missile_concentration(db, session=session, combat=combat, character=character,
                req=req, continuation=continuation, save=save, user_id=user_id)
        if continuation.get('source') == 'area_spell_damage':
            from services.combat_area_spell_continuation_service import resume_area_concentration
            return await resume_area_concentration(db, session=session, combat=combat, character=character,
                req=req, continuation=continuation, save=save, user_id=user_id)
        if continuation.get('source') == 'acid_spell_damage':
            from services.combat_acid_splash_service import resume_acid_concentration
            return await resume_acid_concentration(db, session=session, combat=combat, character=character,
                req=req, continuation=continuation, save=save, user_id=user_id)
        if continuation.get('source') == 'ready_spell_contact':
            from services.combat_ready_contact_service import resume_ready_contact
            return await resume_ready_contact(db, session=session, combat=combat, character=character,
                req=req, continuation=continuation, save=save, user_id=user_id)
        if continuation.get('source') == 'ready_spell_damage':
            from services.combat_ready_spell_damage_service import resume_ready_damage
            return await resume_ready_damage(db, session=session, combat=combat, character=character,
                req=req, continuation=continuation, save=save, user_id=user_id)
        if continuation.get('source') == 'ai_spell_damage':
            from services.combat_ai_spell_concentration_service import resume_ai_spell_concentration
            return await resume_ai_spell_concentration(db, session=session, combat=combat, character=character,
                req=req, continuation=continuation, save=save, user_id=user_id)
        if continuation.get('source') == 'ray_spell':
            from services.combat_ray_concentration_service import resume_ray_concentration
            return await resume_ray_concentration(db, session=session, combat=combat, character=character,
                req=req, continuation=continuation, save=save, user_id=user_id)
        if continuation.get('hazard_concentration'):
            from services.combat_hazard_concentration_service import resume_hazard_concentration
            from api.combat._shared import _project_ai_control_prompts_for_user
            response = await resume_hazard_concentration(db, session=session, combat=combat, character=character,
                req=req, continuation=continuation, save=save)
            if continuation.get('source') in {'ai_recharge_fall', 'boss_fall_damage'}:
                return response
            return await _project_ai_control_prompts_for_user(db, session, user_id, response)
        if continuation.get('source') == 'active_attack':
            from services.combat_active_aftermath_service import resume_active_concentration
            return await resume_active_concentration(db, session=session, combat=combat, character=character,
                req=req, continuation=continuation, save=save, user_id=user_id)
        from services.combat_concentration_decision_service import resume_concentration_decision
        return await resume_concentration_decision(db, session=session, combat=combat, character=character,
            req=req, continuation=continuation, save=save, user_id=user_id)
    if continuation['kind'] == 'end_turn':
        return await _resume_end_turn(db, session, combat, character, req, continuation, save, user_id)
    if continuation['kind'] == 'spell_save':
        if continuation['origin'].get('single_rider'):
            from services.combat_single_spell_service import resume_single_rider
            return await resume_single_rider(db, session=session, combat=combat, character=character,
                req=req, continuation=continuation, save=save, user_id=user_id)
        if continuation['origin'].get('source') == 'ready_spell':
            from services.combat_ready_spell_save_service import resume_ready_spell_save
            return await resume_ready_spell_save(db, session=session, combat=combat, character=character,
                req=req, continuation=continuation, save=save)
        if continuation['origin'].get('source') == 'ai_spell':
            from services.combat_ai_spell_save_decision_service import resume_ai_spell_save
            response = await resume_ai_spell_save(db, session=session, combat=combat, character=character,
                req=req, continuation=continuation, save=save, user_id=user_id)
            from api.combat._shared import _project_combat_event_for_user
            return await _project_combat_event_for_user(db, session, user_id, response)
        from services.combat_spell_save_decision_service import resume_confirmed_spell_save
        response = await resume_confirmed_spell_save(db, session=session, combat=combat, character=character,
            req=req, continuation=continuation, save=save)
        from api.combat._shared import _project_combat_event_for_user
        return await _project_combat_event_for_user(db, session, user_id, response)
    result = finish_turn_death_save(db, session, combat, character, save,
        use_bardic_inspiration=continuation.get('use_bardic_inspiration', False))
    original_token = continuation['turn_token']
    from services.encounter_objectives import automatic_objective
    if automatic_objective(combat):
        from services.combat_outcome_service import check_and_cleanup_combat_outcome
        from services.combat_service import CombatService
        over, outcome = await check_and_cleanup_combat_outcome(db, session=session, session_id=session.id,
            enemies=list((session.game_state or {}).get('enemies', [])), check_combat_over=CombatService().check_combat_over)
        result = {**result, 'combat_over': over, **({'outcome': outcome} if over else {})}
    result = {**result, 'reaction_type': req.reaction_type, 'pending_reaction_id': req.pending_reaction_id,
        'reaction_resolved': True, 'reaction_prompt': None}
    if save.get('indomitable'):
        result['dice_roll'] = {'faces': 20, 'result': save['indomitable'].get('rolled_result', save['d20']), 'rolls': save['indomitable']['rolls'],
            'count': len(save['indomitable']['rolls']), 'label': '不屈：死亡豁免'}
    remember_combat_response(session, key=f'death-save:{combat.id}:{original_token}:{character.id}',
        combat_id=str(combat.id), actor_id=str(character.id), payload={'character_id': character.id,
            'combat_id': str(combat.id), 'expected_turn_token': original_token,
            'use_bardic_inspiration': continuation.get('use_bardic_inspiration', False)}, response=result)
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=result)
    await commit_revisioned(db, session, session_changed=bool(result.get('combat_over')), combat_changed=True)
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    await _broadcast_combat(session, combat, CombatUpdate(action='death_save', actor_id=str(character.id),
        actor_name=character.name, target_id=str(character.id), target_name=character.name,
        narration=result['narration'], target_state=result['target_state'], dice_result=result['dice_result'],
        death_save=result['death_save'], combat_over=result.get('combat_over', False),
        outcome=result.get('outcome') if result.get('combat_over') else None), db=db)
    return result


async def _resume_end_turn(db, session, combat, character, req, continuation, save, user_id):
    from copy import deepcopy
    from api.combat.turns import EndTurnRequest, DelayTurnRequest, _end_player_turn_locked
    from api.combat._shared import _broadcast_combat, _project_ai_control_prompts_for_user
    from schemas.ws_events import CombatUpdate, TurnChanged
    from services.combat_repeat_save_service import apply_end_save_result, build_condition_end_save_log
    from services.combat_confusion_service import build_confusion_end_save_log
    from services.combat_turn_command_service import remember_turn_command

    completed = apply_end_save_result(character, continuation['result'], save)
    phase = deepcopy(continuation['phase'])
    phase['results'].append(completed)
    delay = continuation['delay']
    turn_req = (DelayTurnRequest if delay else EndTurnRequest)(**continuation['request'])
    result = await _end_player_turn_locked(session.id, turn_req, db, user_id, session,
        delay_current_turn=delay, resume_saves=phase, combat=combat)
    formatter = build_confusion_end_save_log if completed['type'] == 'confusion_end_save' else build_condition_end_save_log
    result = {**result, 'reaction_type': req.reaction_type, 'pending_reaction_id': req.pending_reaction_id,
        'reaction_resolved': True, 'pending_save': bool(result.get('pending_save')),
        'reaction_prompt': result.get('reaction_prompt'),
        'narration': result.get('narration') or formatter(character.name, completed),
        'class_resources': dict(character.class_resources or {}),
        'target_state': {**completed['target_state'], 'conditions': list(character.conditions or []),
            'condition_durations': dict(character.condition_durations or {}),
            'class_resources': dict(character.class_resources or {})}}
    if save.get('indomitable'):
        result['dice_roll'] = {'faces': 20, 'result': save['indomitable'].get('rolled_result', save['d20']), 'rolls': save['indomitable']['rolls'],
            'count': len(save['indomitable']['rolls']), 'label': '不屈：回合末豁免'}
    remember_turn_command(session, turn_req, kind='delay_turn' if delay else 'end_turn',
                          actor_id=str(character.id), response=result)
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=result)
    if result.get('pending_save'):
        event = CombatUpdate(action='saving_throw', actor_id=str(character.id), actor_name=character.name,
            reaction_prompt=result['reaction_prompt'], target_state=result['target_state'],
            pending_save=True, turn_start_hazard=result.get('turn_start_hazard'))
    elif result.get('combat_over'):
        event = CombatUpdate(combat=None, combat_over=True, outcome=result.get('outcome'))
    else:
        event = TurnChanged(**{key: result[key] for key in (
            'round_number', 'next_turn_index', 'lair_action_prompt', 'legendary_action_prompt',
            'turn_start_recovery', 'turn_order_delayed', 'delayed_turn', 'confusion_end_save', 'condition_end_saves',
            'end_save_logs', 'turn_start_hazard', 'turn_start_hazard_log') if key in result})
    await commit_revisioned(db, session, session_changed=bool(result.get('combat_over')), combat_changed=True)
    await _broadcast_combat(session, combat, event, db=db)
    return await _project_ai_control_prompts_for_user(db, session, user_id, result)
