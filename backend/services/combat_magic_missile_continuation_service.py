"""Per-dart Magic Missile consequences under their original paid parent."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_magic_missile_service import (
    apply_magic_missile_targets, missile_target, refresh_missile_results,
)


async def apply_character_missiles(db, *, pending, cast_state, caster, **kwargs):
    from services.combat_spell_hit_reaction_service import stage_spell_hit
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    session, combat = kwargs['session'], kwargs['combat']

    async def shield(checkpoint):
        await stage_spell_hit(db, session=session, combat=combat, caster=caster,
            pending=pending, spell=kwargs['spell'], cast_state=cast_state)

    async def defense(checkpoint):
        await stage_spell_hit(db, session=session, combat=combat, caster=caster,
            pending=pending, spell=kwargs['spell'], cast_state=cast_state, damage_checkpoint=checkpoint)

    async def aftermath(checkpoint, application):
        await after_missile_damage(db, session=session, combat=combat, caster=caster,
            pending=pending, spell=kwargs['spell'], cast_state=cast_state,
            checkpoint=checkpoint, application=application)

    async def progress(saved):
        if (cast_state.get('origin') or {}).get('source') == 'spell_confirm':
            state = get_turn_state(combat, caster.id)
            state['pending_spell'] = deepcopy(saved)
            save_turn_state(combat, caster.id, state)

    return await apply_magic_missile_targets(db, pending=pending, cast_state=cast_state, caster=caster,
        before_shield_hook=shield, before_damage_hook=defense, after_damage_hook=aftermath,
        persist_progress_hook=progress, **kwargs)


async def after_missile_damage(db, *, session, combat, caster, pending, spell, cast_state, checkpoint, application,
        family=None, stage_hook=None, returns_hook=None):
    from models import Character
    from services.combat_concentration_service import do_concentration_check
    from services.combat_ray_concentration_service import finish_ray_concentration
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    from services.combat_spell_hit_reaction_service import stage_spell_hit
    sequence = pending['missile_sequence']
    target_id = missile_target(pending)
    target = await db.get(Character, target_id)
    from services.combat_core_spell_service import field
    caster_id, caster_name = str(field(caster, 'id')), field(caster, 'name')
    ready = cast_state['origin'].get('ready_action')
    origin = {'family': family or ('missile_ready' if ready else 'missile'), 'source': 'missile_spell_damage', 'caster_id': caster_id,
        'target_id': target_id, 'target_index': sequence['index'], 'target_total': len(sequence['darts'])}
    if ready:
        origin['movement_owner_id'] = str(ready.get('_movement_owner_id') or ready['target_id'])
    if target is None:
        enemies = list((session.game_state or {}).get('enemies') or [])
        enemy = next((row for row in enemies if str(row.get('id')) == target_id), None)
        if enemy is None:
            raise HTTPException(409, '魔法飞弹原伤害目标已丢失，请刷新。')
        if not checkpoint.get('concentration_started'):
            from services.combat_enemy_damage_service import apply_enemy_injury
            checkpoint['concentration_started'] = True
            settled = await apply_enemy_injury(db, session=session, combat=combat,
                enemy=enemy, enemies=enemies, damage=application.target_state['damage'],
                injury=application.target_state['damage_result'])
            checkpoint['application']['target_state'].update(deepcopy(settled['target_state']))
            if settled['concentration_check']:
                checkpoint['application']['dice_detail']['concentration_check'] = deepcopy(settled['concentration_check'])
        await refresh_missile_results(db, session=session, pending=pending, enemies=enemies)
        if returns_hook:
            await returns_hook()
        else:
            from services.combat_banishment_return_ray_service import stage_ray_returns
            await stage_ray_returns(db, session=session, combat=combat, caster=caster,
                pending=pending, spell=spell, origin=cast_state['origin'])
        return

    async def suspend(prompt):
        await refresh_missile_results(db, session=session, pending=pending,
            enemies=list((session.game_state or {}).get('enemies') or []))
        if stage_hook:
            return await stage_hook(prompt)
        return await stage_spell_hit(db, session=session, combat=combat, caster=caster,
            pending=pending, spell=spell, cast_state=cast_state, after_prompt=prompt)

    from services.combat_control_damage_choice_service import advance_control_damage_choice
    control_prompt = await advance_control_damage_choice(db, session=session, combat=combat,
        character=target, checkpoint=checkpoint, origin=origin, target_state=checkpoint['application']['target_state'])
    if control_prompt:
        return await suspend(control_prompt)

    if not checkpoint.get('concentration_started'):
        checkpoint['concentration_started'] = True
        log = await do_concentration_check(target, application.target_state['damage'], str(session.id),
            session=session, combat=combat, continuation=origin, context='魔法飞弹伤害后的专注豁免')
        await finish_ray_concentration(db, session, combat, target, checkpoint, log, caster_id)
    prompt = get_turn_state(combat, target_id).get('pending_indomitable') or {}
    saved = prompt.get('continuation') or {}
    if all(saved.get(key) == value for key, value in origin.items()):
        prompt.update(damage_applied=True, applied_damage=application.target_state['damage'])
        state = get_turn_state(combat, target_id)
        state['pending_indomitable'] = prompt
        save_turn_state(combat, target_id, state)
    else:
        prompt = None
    await refresh_missile_results(db, session=session, pending=pending,
        enemies=list((session.game_state or {}).get('enemies') or []))
    if not prompt:
        from services.combat_banishment_return_ray_service import stage_ray_returns
        if returns_hook:
            await returns_hook()
        else:
            await stage_ray_returns(db, session=session, combat=combat, caster=caster,
                pending=pending, spell=spell, origin=cast_state['origin'])
        from services.combat_ray_aftermath_service import advance_ray_aftermath
        prompt = await advance_ray_aftermath(db, session=session, combat=combat,
            checkpoint=checkpoint, application=application, origin=origin,
            caster_name=caster_name, spell_name=pending['spell_name'], spell=spell)
        if not prompt:
            if returns_hook:
                await returns_hook()
            else:
                await stage_ray_returns(db, session=session, combat=combat, caster=caster,
                    pending=pending, spell=spell, origin=cast_state['origin'])
    if prompt:
        await suspend(prompt)


def _require_missile_choice(combat, character, req, continuation):
    from services.combat_turn_state_service import get_turn_state
    from services.combat_death_save_service import turn_token
    state = get_turn_state(combat, continuation['caster_id'])
    family = continuation.get('family')
    ready, ai = family in {'missile_ready', 'missile_ready_ai'}, family == 'missile_ai'
    frame = deepcopy(state.get('ai_spell_continuation' if ai else 'pending_ready_spell_hit' if ready else 'pending_spell_hit') or {})
    context = (frame.get('hit_resolution') if ai else frame.get('context')) or {}
    pending = deepcopy((context.get('pending') or context) if ready or ai else state.get('pending_spell')) or {}
    identity = pending if ai else frame
    checkpoint = pending.get('missile_damage') or {}
    if (req.pending_spell_id or req.target_id not in {None, str(character.id)}
            or identity.get('combat_id') != str(combat.id) or frame.get('turn_token') != turn_token(combat)
            or identity.get('pending_reaction_id') != req.pending_reaction_id
            or missile_target(pending) != str(character.id)
            or (pending.get('missile_sequence') or {}).get('index') != continuation['target_index']
            or (pending.get('missile_sequence') or {}).get('phase') != 'aftermath'
            or not checkpoint.get('application')):
        raise HTTPException(409, '魔法飞弹的原伤害事件已改变，请刷新。')
    return frame, pending, checkpoint


def require_missile_concentration(combat, character, req, continuation):
    frame, pending, checkpoint = _require_missile_choice(combat, character, req, continuation)
    if not checkpoint.get('concentration_started'):
        raise HTTPException(409, '魔法飞弹原伤害的专注选择已改变，请刷新。')
    return frame, pending, checkpoint


async def resolve_missile_control_save(db, *, session, combat, character, req, prompt, user_id):
    from services.combat_control_damage_choice_service import accept_control_damage_choice

    continuation = prompt['continuation']
    frame, pending, checkpoint = _require_missile_choice(combat, character, req, continuation)
    save = accept_control_damage_choice(combat, character, req, checkpoint, prompt)
    return await _continue_missile_choice(db, session=session, combat=combat, character=character,
        req=req, continuation=continuation, frame=frame, pending=pending, save=save,
        effect={'type': 'condition_damage_save_choice', 'save': deepcopy(save)}, user_id=user_id)


async def resume_missile_concentration(db, *, session, combat, character, req, continuation, save, user_id=None):
    from services.combat_concentration_absence_service import finish_saved_damage_concentration
    from services.combat_ray_concentration_service import finish_ray_concentration

    frame, pending, checkpoint = require_missile_concentration(combat, character, req, continuation)
    _, log = finish_saved_damage_concentration(character, continuation, save, str(session.id))
    await finish_ray_concentration(db, session, combat, character, checkpoint, log, continuation['caster_id'])
    return await _continue_missile_choice(db, session=session, combat=combat, character=character,
        req=req, continuation=continuation, frame=frame, pending=pending, save=save,
        effect={'save': deepcopy(save), 'concentration_check': deepcopy(log.dice_result)}, user_id=user_id)


async def _continue_missile_choice(db, *, session, combat, character, req, continuation,
        frame, pending, save, effect, user_id):
    from models import Character
    from api.combat._shared import _project_combat_event_for_user

    caster = await db.get(Character, continuation['caster_id'])
    if continuation.get('family') == 'missile_ai':
        from services.combat_ai_spell_save_decision_service import resume_paid_ai_cast
        frame['hit_resolution'] = pending
        response = await resume_paid_ai_cast(db, session=session, combat=combat, character=character,
            req=req, saved=frame, caster_id=continuation['caster_id'], user_id=user_id,
            effect=effect, save=save)
        return await _project_combat_event_for_user(db, session, user_id, response)
    if continuation.get('family') in {'missile_ready', 'missile_ready_ai'}:
        from services.combat_ray_concentration_service import continue_ray_frame
        context = deepcopy(frame['context'])
        if continuation.get('family') == 'missile_ready':
            context['pending'] = pending
        else:
            context = pending
        # Use the saved movement-parent boundary: consume this old Ready frame
        # before resuming, so completion cannot carry it back in turn_state.
        # Any subsequent target choice installs its own fresh frame normally.
        response = await continue_ray_frame(db, session=session, combat=combat, character=character,
            req=req, effect=effect, frame=frame, context=context, pending=pending, origin=continuation,
            user_id=user_id, save=save)
        return await _project_combat_event_for_user(db, session, user_id, response)
    response = await resume_missile_reaction(db, session=session, combat=combat, caster=caster,
        character=character, pending=pending, req=req, cast_state=frame['cast_state'],
        effect=effect)
    return await _project_combat_event_for_user(db, session, user_id, response)


async def resume_missile_reaction(db, *, session, combat, caster, character, pending, req, effect, cast_state):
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
    origin, sequence = cast_state['origin'], pending['missile_sequence']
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
