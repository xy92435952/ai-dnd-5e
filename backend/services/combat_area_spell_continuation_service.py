"""Resume an area effect under the original ordinary/AI/Ready command."""
from copy import deepcopy
from fastapi import HTTPException
from services.combat_area_spell_service import area_target


def require_area_concentration(combat, character, req, continuation):
    from services.combat_turn_state_service import get_turn_state
    from services.combat_death_save_service import turn_token
    state = get_turn_state(combat, continuation['caster_id'])
    family = continuation.get('family')
    ready, ai = family in {'area_ready', 'area_ready_ai'}, family == 'area_ai'
    frame = deepcopy(state.get('ai_spell_continuation' if ai else 'pending_ready_spell_hit' if ready else 'pending_spell_hit') or {})
    context = (frame.get('hit_resolution') if ai else frame.get('context')) or {}
    pending = deepcopy((context.get('pending') or context) if ready or ai else state.get('pending_spell')) or {}
    identity = pending if ai else frame
    checkpoint = pending.get('area_damage') or {}
    if (req.pending_spell_id or req.target_id not in {None, str(character.id)}
            or identity.get('combat_id') != str(combat.id) or frame.get('turn_token') != turn_token(combat)
            or identity.get('pending_reaction_id') != req.pending_reaction_id
            or area_target(pending) != str(character.id)
            or (pending.get('area_sequence') or {}).get('index') != continuation['target_index']
            or not checkpoint.get('concentration_started') or not checkpoint.get('application')):
        raise HTTPException(409, '区域法术原伤害的专注选择已改变，请刷新。')
    return frame, pending, checkpoint


async def resume_area_concentration(db, *, session, combat, character, req, continuation, save, user_id=None):
    from models import Character
    from services.combat_concentration_absence_service import finish_saved_damage_concentration
    from services.combat_ray_concentration_service import finish_ray_concentration
    from api.combat._shared import _project_combat_event_for_user
    frame, pending, checkpoint = require_area_concentration(combat, character, req, continuation)
    _, log = finish_saved_damage_concentration(character, continuation, save, str(session.id))
    await finish_ray_concentration(db, session, combat, character, checkpoint, log, continuation['caster_id'])
    caster = await db.get(Character, continuation['caster_id'])
    if continuation.get('family') == 'area_ai':
        from services.combat_ai_spell_save_decision_service import resume_paid_ai_cast
        frame['hit_resolution'] = pending
        response = await resume_paid_ai_cast(db, session=session, combat=combat, character=character,
            req=req, saved=frame, caster_id=continuation['caster_id'], user_id=user_id,
            effect={'save': deepcopy(save), 'concentration_check': deepcopy(log.dice_result)}, save=save)
        return await _project_combat_event_for_user(db, session, user_id, response)
    if continuation.get('family') in {'area_ready', 'area_ready_ai'}:
        from services.combat_ray_concentration_service import continue_ray_frame
        context = deepcopy(frame['context'])
        if continuation.get('family') == 'area_ready':
            context['pending'] = pending
        else:
            context = pending
        # Use the saved movement-parent boundary: consume this old Ready frame
        # before resuming, so completion cannot carry it back in turn_state.
        # Any subsequent target choice installs its own fresh frame normally.
        response = await continue_ray_frame(db, session=session, combat=combat, character=character,
            req=req, effect={'save': deepcopy(save), 'concentration_check': deepcopy(log.dice_result)},
            frame=frame, context=context, pending=pending, origin=continuation,
            user_id=user_id, save=save)
        return await _project_combat_event_for_user(db, session, user_id, response)
    response = await resume_area_reaction(db, session=session, combat=combat, caster=caster,
        character=character, pending=pending, req=req, cast_state=frame['cast_state'],
        effect={'save': deepcopy(save), 'concentration_check': deepcopy(log.dice_result)})
    return await _project_combat_event_for_user(db, session, user_id, response)


async def resume_area_reaction(db, *, session, combat, caster, character, pending, req, effect, cast_state):
    from services.combat_ray_spell_service import remember_ray_choice, sync_ray_choice_receipts
    from services.combat_reaction_command_service import reaction_command_payload
    from services.combat_spell_confirm_service import confirm_pending_spell
    from services.combat_spell_hit_reaction_service import SpellHitPending
    from services.combat_confirmed_spell_response_service import build_confirmed_spell_response, build_waiting_spell_response
    from services.combat_banishment_return_ray_service import RayReturnPending, ray_return_event, decorate_ray_return
    from services.combat_command_service import remember_combat_response
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    from services.state_revision_service import commit_revisioned
    from api.combat._shared import _broadcast_combat
    origin, sequence = cast_state['origin'], pending['area_sequence']
    remember_ray_choice(sequence, {'actor_id': str(character.id), 'key': f'reaction:{req.pending_reaction_id}',
        'payload': reaction_command_payload(req), 'pending_reaction_id': req.pending_reaction_id,
        'effect': deepcopy(effect), 'kind': req.reaction_type})
    state = get_turn_state(combat, caster.id)
    state.pop('pending_spell_hit', None)
    save_turn_state(combat, caster.id, state)
    pending['hit_resolution'] = deepcopy(cast_state)
    try:
        confirmed = await confirm_pending_spell(db, session_id=session.id, session=session, combat_obj=combat,
            caster=caster, caster_entity_id=str(caster.id), pending=pending, spell=cast_state['spell'],
            state=session.game_state or {}, enemies=list((session.game_state or {}).get('enemies', [])),
            damage_values=None, check_combat_outcome_func=check_and_cleanup_combat_outcome)
        response, event = build_confirmed_spell_response(db, session=session, combat=combat, caster=caster, confirmed=confirmed)
        response.update(pending_save=False, pending_defense=False, pending_concentration=False,
            pending_after_damage=False, reaction_prompt=None, pending_spell_id=pending['pending_spell_id'])
        from services.combat_banishment_return_spell_service import begin_spell_return
        response, event = await begin_spell_return(db, session=session, combat=combat, caster=caster,
            origin=origin, response=response, event=event)
    except SpellHitPending as waiting:
        response, event = build_waiting_spell_response(session=session, combat=combat, caster=caster,
            pending=pending, prompt=waiting.prompt)
    except RayReturnPending as waiting:
        response = waiting.response
        event = ray_return_event(caster, response)
    response = await decorate_ray_return(db, session, combat, pending, response, prompt=event.reaction_prompt)
    remember_combat_response(session, key=origin['receipt_key'], combat_id=str(combat.id),
        actor_id=str(caster.id), payload=origin['payload'], response=response)
    answers = await sync_ray_choice_receipts(db, session=session, combat=combat, caster=caster,
        sequence=sequence, response=response, prompt=event.reaction_prompt)
    await commit_revisioned(db, session, session_changed=bool(response.get('combat_over')), combat_changed=True)
    await _broadcast_combat(session, combat, event, db=db)
    return answers[f'reaction:{req.pending_reaction_id}']
