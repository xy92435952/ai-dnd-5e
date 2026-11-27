"""2014 Acid Splash explicit-target contract; this is never an area spell."""
from fastapi import HTTPException
from copy import deepcopy

from services.combat_grid_service import chebyshev_distance
from services.combat_spell_target_service import validate_creature_spell_targets


def is_acid_splash(spell):
    # Source admission and learned identity are checked by the parent command.
    return (spell or {}).get('name_en') == 'Acid Splash'


def held_ready_acid_splash(ready):
    """Recognize a native, receipt-backed 2014 cantrip declaration."""
    return bool(ready.get('action_type') == 'spell' and ready.get('trigger') == 'target_moves'
        and not ready.get('spell_target_id') and ready.get('target_id')
        and type(ready.get('spell_level')) is int and ready['spell_level'] == 0
        and ready.get('spell_identity') == {'version': 1, 'spell_id': '5e_2014:spell:acid-splash'}
        and ready.get('ready_declaration_origin'))


async def validate_acid_splash_targets(db, *, session, caster, caster_id,
        target_ids, enemies, positions, grid, spell_range=12):
    ids = await validate_creature_spell_targets(db, session=session, caster=caster,
        caster_id=caster_id, target_ids=target_ids, enemies=enemies, positions=positions,
        grid=grid, spell_range=spell_range, max_targets=2, require_visible=True)
    if len(ids) == 2 and chebyshev_distance(positions[ids[0]], positions[ids[1]]) > 1:
        raise HTTPException(400, '酸液飞溅的两个目标必须彼此相距不超过 5 尺。')
    return ids


async def validate_first_cantrip_targets(db, *, spell, **kwargs):
    name = spell.get('name_en')
    if name == 'Acid Splash':
        return await validate_acid_splash_targets(db, spell_range=spell.get('range', 12), **kwargs)
    if name in {'Poison Spray', 'Ray of Frost', 'Chill Touch', 'Shocking Grasp'}:
        return await validate_creature_spell_targets(db, spell_range=spell.get('range'),
            require_visible=name == 'Poison Spray', **kwargs)
    return kwargs['target_ids']


def acid_target(pending):
    sequence = pending.get('acid_sequence') or {}
    ids, index = sequence.get('targets') or [], sequence.get('index', 0)
    return ids[index] if 0 <= index < len(ids) else None


def active_acid_damage_checkpoint(pending, checkpoint, target_id):
    """Match one unresolved target against the paid Acid Splash pool and save."""
    sequence = pending.get('acid_sequence') or {}
    phase = (pending.get('save_resolution') or {}).get('phase') or {}
    targets, index = sequence.get('targets') or [], sequence.get('index')
    if (sequence.get('phase') != 'defenses' or not isinstance(targets, list)
            or len(targets) not in (1, 2) or any(not isinstance(key, str) or not key for key in targets)
            or len(set(targets)) != len(targets) or targets != pending.get('target_ids')
            or type(index) is not int or not 0 <= index < len(targets) or targets[index] != target_id
            or sequence.get('results')):
        return False
    shared = sequence.get('shared_damage') or {}
    save = checkpoint.get('save_result') or {}
    return ((sequence.get('checkpoints') or {}).get(target_id) == checkpoint
        and not checkpoint.get('defense_offered') and not checkpoint.get('enemy_absorb_target_absent')
        and type(shared.get('raw')) is int and shared['raw'] > 0
        and checkpoint.get('raw_damage') == shared['raw'] and checkpoint.get('dice_detail') == shared.get('dice')
        and checkpoint.get('save_ability') == (phase.get('signature') or {}).get('save_ability') == 'dex'
        and checkpoint.get('half_on_save') is False and not phase.get('remaining') and not phase.get('pending_target')
        and save.get('success') is False and save == (phase.get('results') or {}).get(target_id)
        and isinstance(checkpoint.get('save_damage'), dict) and bool(checkpoint.get('components')))


def acid_results(pending):
    sequence = pending.get('acid_sequence') or {}
    by_id = {row['target_id']: deepcopy(row) for row in sequence.get('results') or []}
    for target_id, checkpoint in (sequence.get('checkpoints') or {}).items():
        if checkpoint.get('application'):
            by_id[target_id] = deepcopy(checkpoint['application']['target_state'])
    applied = (pending.get('acid_damage') or {}).get('application')
    if applied and acid_target(pending):
        by_id[acid_target(pending)] = deepcopy(applied['target_state'])
    return [by_id[target_id] for target_id in sequence.get('targets') or [] if target_id in by_id]


async def apply_acid_targets(db, *, pending, cast_state, caster,
        before_damage_hook=None, after_damage_hook=None, persist_progress_hook=None, **kwargs):
    """One shared damage roll, frozen saves, and one durable injury per target."""
    from services.combat_spell_application_service import apply_confirmed_spell_effects, SpellApplicationResult
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    session, combat = kwargs['session'], kwargs['combat']
    caller_enemies = kwargs['enemies']
    sequence = pending.setdefault('acid_sequence', {
        'targets': list(kwargs['target_ids']), 'index': 0, 'results': [],
        'phase': 'defenses', 'checkpoints': {},
        'reactions': deepcopy(pending.get('acid_save_choices') or [])})
    if sequence['targets'] != kwargs['target_ids']:
        raise HTTPException(409, '酸液飞溅的原目标已改变，请刷新。')
    if 'shared_damage' not in sequence:
        raw, dice = kwargs['resolve_damage'](kwargs['spell_name'], kwargs['spell_level'], kwargs['spell_mod'])
        sequence['shared_damage'] = {'raw': raw, 'dice': deepcopy(dice)}
    pending['acid_cast_state'] = deepcopy(cast_state)
    if pending.get('acid_damage'):
        sequence['checkpoints'][acid_target(pending)] = pending['acid_damage']
    if sequence.get('phase') == 'defenses':
        while sequence['index'] < len(sequence['targets']):
            target_id = acid_target(pending)
            checkpoint = sequence['checkpoints'].setdefault(target_id, {})
            pending['acid_damage'] = checkpoint
            await refresh_acid_checkpoint(db, sequence, checkpoint, target_id, kwargs)
            if not checkpoint.get('defense_offered'):
                if sequence['shared_damage']['raw'] > 0:
                    if before_damage_hook:
                        await before_damage_hook(checkpoint)
                    else:
                        from services.combat_spell_hit_reaction_service import stage_spell_hit
                        await stage_spell_hit(db, session=session, combat=combat, caster=caster,
                            pending=pending, spell=kwargs['spell'], cast_state=cast_state, damage_checkpoint=checkpoint)
                checkpoint['defense_offered'] = True
            sequence['index'] += 1
            pending.pop('acid_damage', None)
        # Cutting Words changes the one shared roll. Complete every eligible
        # defense before any target HP, then derive each save/resistance result.
        sequence.update(phase='injuries', index=0)
        for target_id, checkpoint in sequence['checkpoints'].items():
            await refresh_acid_checkpoint(db, sequence, checkpoint, target_id, kwargs)
    if sequence.get('phase') == 'injuries':
        # These are simultaneous injuries. No concentration, retaliation, or
        # arrival may change another target's defenses or HP pools beforehand.
        for target_id in sequence['targets']:
            checkpoint = sequence['checkpoints'][target_id]
            if checkpoint.get('enemy_absorb_target_absent'):
                continue
            kwargs['enemies'] = list((session.game_state or {}).get('enemies', kwargs['enemies']))
            application = await apply_confirmed_spell_effects(db, **{**kwargs,
                'target_ids': [target_id], 'damage_checkpoint': checkpoint,
                'resolve_damage': lambda *_: (sequence['shared_damage']['raw'], deepcopy(sequence['shared_damage']['dice'])),
                'before_damage': None, 'after_damage': None,
                'defer_concentration': True, 'defer_enemy_concentration': True,
                'use_bardic_inspiration': False})
            checkpoint['application'] = {key: deepcopy(getattr(application, key)) for key in (
                'result_damage', 'dice_detail', 'target_state', 'target_new_hp', 'enemies_changed')}
        sequence.update(phase='aftermath', index=0)
    while sequence['index'] < len(sequence['targets']):
        target_id = acid_target(pending)
        checkpoint = sequence['checkpoints'][target_id]
        if checkpoint.get('enemy_absorb_target_absent'):
            sequence['index'] += 1
            continue
        pending['acid_damage'] = checkpoint
        application = SpellApplicationResult(**deepcopy(checkpoint['application']))
        if after_damage_hook:
            await after_damage_hook(checkpoint, application)
        else:
            await after_acid_damage(db, session=session, combat=combat, caster=caster,
                pending=pending, spell=kwargs['spell'], cast_state=cast_state,
                checkpoint=checkpoint, application=application)
        sequence['results'].append(deepcopy(checkpoint['application']['target_state']))
        sequence['index'] += 1
        pending.pop('acid_damage', None)
        pending.pop('hit_resolution', None)
        for key in ('pending_defense', 'pending_concentration', 'pending_after_damage'):
            pending.pop(key, None)
        if persist_progress_hook:
            await persist_progress_hook(pending)
        elif cast_state['origin']['source'] == 'spell_confirm':
            state = get_turn_state(combat, caster.id)
            state['pending_spell'] = deepcopy(pending)
            save_turn_state(combat, caster.id, state)
    rows = deepcopy(sequence['results'])
    caller_enemies[:] = list((session.game_state or {}).get('enemies', kwargs['enemies']))
    damage = sum(row.get('damage', 0) for row in rows)
    first_target = rows[0] if rows else None
    return SpellApplicationResult(result_damage=damage, target_state=first_target,
        target_new_hp=first_target.get('new_hp') if first_target else None, aoe_results=rows,
        dice_detail={**deepcopy(sequence['shared_damage']['dice']), 'target_results': rows,
            **({'shared_damage_reduction': sequence['shared_damage']['reduction']}
                if sequence['shared_damage'].get('reduction') else {}),
            'mechanical_summary': '；'.join(f"{row['target_name']}：{row['damage']} 点酸蚀伤害" for row in rows)},
        enemies_changed=any(row.get('is_enemy') for row in rows))


async def refresh_acid_checkpoint(db, sequence, checkpoint, target_id, arguments):
    from services.combat_core_spell_service import resolve_target
    from services.combat_evasion_service import resolve_save_damage
    from services.combat_spell_damage_component_service import resolve_spell_damage_components, apply_save_to_damage_components
    if checkpoint.get('enemy_absorb_target_absent'):
        checkpoint['defense_offered'] = True
        return
    if checkpoint.get('reaction_type') == 'cutting_words_damage':
        checkpoint['defense_offered'] = True
        checkpoint['shared_cutting_words'] = int(checkpoint['reaction_effect'].get('cutting_words', {}).get('roll', 0))
    elif checkpoint.get('resolved'):
        checkpoint['defense_offered'] = True
    shared = sequence['shared_damage']
    # D2: keep each paid Bard roll, but only the greatest reduces this shared roll.
    reduction = max((int(c.get('shared_cutting_words', 0))
        for c in sequence.get('checkpoints', {}).values()), default=0)
    shared['reduction'] = min(shared['raw'], reduction)
    amount = max(0, shared['raw'] - reduction)
    target = await resolve_target(db, arguments['enemies'], target_id)
    save = deepcopy(arguments['resolved_saves'][target_id])
    components = resolve_spell_damage_components(arguments['spell_name'], arguments['spell'],
        dice_detail=shared['dice'], total_damage=shared['raw'])
    remaining = reduction
    for component in components:
        removed = min(component['damage'], remaining)
        component['damage'] -= removed
        remaining -= removed
    saved_components = apply_save_to_damage_components(components, save_result=save,
        save_ability='dex', half_on_save=False, target=target)
    checkpoint.update(rolled=True, raw_damage=shared['raw'], raw_damage_effective=amount,
        dice_detail=deepcopy(shared['dice']), save_result=save, save_ability='dex', half_on_save=False,
        raw_components=deepcopy(components), components=deepcopy(saved_components),
        save_damage=resolve_save_damage(amount, save_result=save, save_ability='dex', half_on_save=False, target=target))
    if checkpoint.get('reaction_type') == 'cutting_words_damage':
        checkpoint['reduced_components'] = deepcopy(saved_components)
    if checkpoint.get('incoming'):
        checkpoint['incoming']['incoming_damage'] = checkpoint['save_damage']['damage']
        event = checkpoint['incoming']['events'][0]
        event.update(damage=checkpoint['save_damage']['damage'], damage_components=deepcopy(saved_components))


async def after_acid_damage(db, *, session, combat, caster, pending, spell, cast_state, checkpoint, application,
        family=None, stage_hook=None, returns_hook=None):
    from models import Character
    from services.combat_concentration_service import do_concentration_check
    from services.combat_ray_concentration_service import finish_ray_concentration
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    from services.combat_spell_hit_reaction_service import stage_spell_hit
    sequence = pending['acid_sequence']
    target_id = acid_target(pending)
    target = await db.get(Character, target_id)
    from services.combat_core_spell_service import field
    caster_id, caster_name = str(field(caster, 'id')), field(caster, 'name')
    ready = cast_state['origin'].get('ready_action')
    origin = {'family': family or ('acid_ready' if ready else 'acid'), 'source': 'acid_spell_damage', 'caster_id': caster_id,
        'target_id': target_id, 'target_index': sequence['index'], 'target_total': len(sequence['targets'])}
    if ready:
        origin['movement_owner_id'] = str(ready.get('_movement_owner_id') or ready['target_id'])
    if target is None:
        enemies = list((session.game_state or {}).get('enemies') or [])
        enemy = next((row for row in enemies if str(row.get('id')) == target_id), None)
        if enemy is None:
            raise HTTPException(409, '酸液飞溅原伤害目标已丢失，请刷新。')
        if not checkpoint.get('concentration_started'):
            from services.combat_enemy_damage_service import apply_enemy_injury
            checkpoint['concentration_started'] = True
            settled = await apply_enemy_injury(db, session=session, combat=combat,
                enemy=enemy, enemies=enemies, damage=application.target_state['damage'],
                injury=application.target_state['damage_result'])
            checkpoint['application']['target_state'].update(deepcopy(settled['target_state']))
            if settled['concentration_check']:
                checkpoint['application']['dice_detail']['concentration_check'] = deepcopy(settled['concentration_check'])
        if returns_hook:
            await returns_hook()
        else:
            from services.combat_banishment_return_ray_service import stage_ray_returns
            await stage_ray_returns(db, session=session, combat=combat, caster=caster,
                pending=pending, spell=spell, origin=cast_state['origin'])
        return
    if not checkpoint.get('concentration_started'):
        checkpoint['concentration_started'] = True
        log = await do_concentration_check(target, application.target_state['damage'], str(session.id),
            session=session, combat=combat, continuation=origin, context='酸液飞溅伤害后的专注豁免')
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
        if stage_hook:
            return await stage_hook(prompt)
        await stage_spell_hit(db, session=session, combat=combat, caster=caster,
            pending=pending, spell=spell, cast_state=cast_state, after_prompt=prompt)


def require_acid_concentration(combat, character, req, continuation):
    from services.combat_turn_state_service import get_turn_state
    from services.combat_death_save_service import turn_token
    state = get_turn_state(combat, continuation['caster_id'])
    family = continuation.get('family')
    ready, ai = family in {'acid_ready', 'acid_ready_ai'}, family == 'acid_ai'
    frame = deepcopy(state.get('ai_spell_continuation' if ai else 'pending_ready_spell_hit' if ready else 'pending_spell_hit') or {})
    context = (frame.get('hit_resolution') if ai else frame.get('context')) or {}
    pending = deepcopy((context.get('pending') or context) if ready or ai else state.get('pending_spell')) or {}
    identity = pending if ai else frame
    checkpoint = pending.get('acid_damage') or {}
    if (req.pending_spell_id or req.target_id not in {None, str(character.id)}
            or identity.get('combat_id') != str(combat.id) or frame.get('turn_token') != turn_token(combat)
            or identity.get('pending_reaction_id') != req.pending_reaction_id
            or acid_target(pending) != str(character.id)
            or (pending.get('acid_sequence') or {}).get('index') != continuation['target_index']
            or not checkpoint.get('concentration_started') or not checkpoint.get('application')):
        raise HTTPException(409, '酸液飞溅原伤害的专注选择已改变，请刷新。')
    return frame, pending, checkpoint


async def resume_acid_concentration(db, *, session, combat, character, req, continuation, save, user_id=None):
    from models import Character
    from services.combat_concentration_absence_service import finish_saved_damage_concentration
    from services.combat_ray_concentration_service import finish_ray_concentration
    from api.combat._shared import _project_combat_event_for_user
    frame, pending, checkpoint = require_acid_concentration(combat, character, req, continuation)
    _, log = finish_saved_damage_concentration(character, continuation, save, str(session.id))
    await finish_ray_concentration(db, session, combat, character, checkpoint, log, continuation['caster_id'])
    caster = await db.get(Character, continuation['caster_id'])
    if continuation.get('family') == 'acid_ai':
        from services.combat_ai_spell_save_decision_service import resume_paid_ai_cast
        frame['hit_resolution'] = pending
        response = await resume_paid_ai_cast(db, session=session, combat=combat, character=character,
            req=req, saved=frame, caster_id=continuation['caster_id'], user_id=user_id,
            effect={'save': deepcopy(save), 'concentration_check': deepcopy(log.dice_result)}, save=save)
        return await _project_combat_event_for_user(db, session, user_id, response)
    if continuation.get('family') in {'acid_ready', 'acid_ready_ai'}:
        from services.combat_ray_concentration_service import continue_ray_frame
        context = deepcopy(frame['context'])
        if continuation.get('family') == 'acid_ready':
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
    response = await resume_acid_reaction(db, session=session, combat=combat, caster=caster,
        character=character, pending=pending, req=req, cast_state=frame['cast_state'],
        effect={'save': deepcopy(save), 'concentration_check': deepcopy(log.dice_result)})
    return await _project_combat_event_for_user(db, session, user_id, response)


async def resume_acid_reaction(db, *, session, combat, caster, character, pending, req, effect, cast_state):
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
    origin, sequence = cast_state['origin'], pending['acid_sequence']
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
