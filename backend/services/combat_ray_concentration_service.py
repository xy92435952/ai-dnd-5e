"""A ray's paid injury survives its concentration choice before the next ray."""
from copy import deepcopy

from fastapi import HTTPException

from models import Character
from services.combat_concentration_service import do_concentration_check, finish_concentration_check
from services.combat_turn_state_service import get_turn_state, save_turn_state


def visible_ray_results(sequence, checkpoint, attack):
    results = deepcopy(sequence['results'])
    application = (checkpoint or {}).get('application')
    if application:
        results.append({'index': sequence['index'] + 1, 'target_id': sequence['targets'][sequence['index']],
            'attack_roll': deepcopy(attack), 'damage': application['target_state']['damage'],
            'raw_damage': application['result_damage'], 'dice_detail': deepcopy(application['dice_detail']),
            'target_state': deepcopy(application['target_state'])})
    return results


async def finish_ray_concentration(db, session, combat, target, checkpoint, log, caster_id):
    from services.combat_concentration_effect_service import clear_concentration_effects_for_caster
    from services.combat_ready_spell_concentration_service import clear_ready_spell_for_lost_concentration
    from services.combat_temporary_hp_service import build_character_target_state
    application = checkpoint['application']
    updates = {}
    if log:
        db.add(log)
        application['dice_detail']['concentration_check'] = deepcopy(log.dice_result)
        if log.dice_result.get('broke'):
            spell = log.dice_result['spell_name']
            effects = await clear_concentration_effects_for_caster(db, session, target.id, spell_name=spell)
            cleared = await clear_ready_spell_for_lost_concentration(db, session, target,
                concentration_spell_name=spell, reason='concentration_lost', triggered_by=caster_id)
            if effects:
                updates['concentration_effect_updates'] = effects
            if cleared and cleared.ready_action_failed:
                updates['ready_action_failed'] = cleared.ready_action_failed
    application['target_state'].update(build_character_target_state(target), **updates,
        spell_slots=dict(target.spell_slots or {}), class_resources=dict(target.class_resources or {}),
        condition_durations=dict(target.condition_durations or {}))
    application['target_new_hp'] = target.hp_current


async def advance_ray_concentration(db, *, session, combat, checkpoint, application, origin):
    target = await db.get(Character, origin['target_id'])
    if not target or str(target.session_id) != str(session.id):
        raise HTTPException(409, '原射线的受伤角色已不属于当前战役。')
    if not checkpoint.get('concentration_started'):
        checkpoint['concentration_started'] = True
        log = await do_concentration_check(target, application.target_state['damage'], str(session.id),
            session=session, combat=combat, continuation={**origin, 'source': 'ray_spell'},
            context=f"第{origin['ray_index'] + 1}束射线伤害后的专注豁免")
        await finish_ray_concentration(db, session, combat, target, checkpoint, log, origin['caster_id'])
    pending = get_turn_state(combat, target.id).get('pending_indomitable') or {}
    saved = pending.get('continuation') or {}
    # The original failed save remains server-owned, never inferred from HP.
    if saved.get('source') == 'ray_spell' and all(saved.get(key) == origin[key]
            for key in ('caster_id', 'family', 'ray_index', 'target_id')):
        pending.update(damage_applied=True, applied_damage=application.target_state['damage'],
            ray_progress={'current': origin['ray_index'] + 1, 'total': origin['ray_total']})
        state = get_turn_state(combat, target.id)
        state['pending_indomitable'] = pending
        save_turn_state(combat, target.id, state)
        return {key: deepcopy(value) for key, value in pending.items() if key != 'continuation'}
    application.target_state = deepcopy(checkpoint['application']['target_state'])
    application.dice_detail = deepcopy(checkpoint['application']['dice_detail'])
    return None


def concentration_response(response, effect):
    check = effect.get('concentration_check')
    if check:
        response['concentration_check'] = deepcopy(check)
        rolled = check.get('indomitable')
        if rolled:
            response['dice_roll'] = {'faces': 20, 'result': rolled.get('rolled_result', check['d20']),
                'rolls': rolled['rolls'], 'count': len(rolled['rolls']), 'label': '不屈：专注豁免'}
    return response


def load_ray_frame(combat, origin):
    caster_id, family = origin['caster_id'], origin['family']
    state = get_turn_state(combat, caster_id)
    if family == 'character':
        frame = deepcopy(state.get('pending_spell_hit') or {})
        context = {'pending': deepcopy(state.get('pending_spell') or {}), 'cast_state': frame.get('cast_state')}
    elif family == 'ai':
        frame = deepcopy(state.get('ai_spell_continuation') or {})
        context = frame.get('hit_resolution') or {}
    elif family == 'ready':
        frame = deepcopy(state.get('pending_ready_spell_hit') or {})
        context = frame.get('context') or {}
    else:
        raise HTTPException(409, '原射线流程已变化，请刷新。')
    pending = context.get('pending') or context
    return frame, context, pending


async def resume_ray_concentration(db, *, session, combat, character, req, continuation, save, user_id):
    from services.combat_death_save_service import turn_token
    caster_id, family = continuation['caster_id'], continuation['family']
    frame, context, pending = load_ray_frame(combat, continuation)
    sequence = pending.get('ray_sequence') or {}
    checkpoint = pending.get('ray_damage') or {}
    identity = context if family == 'ai' else frame
    if (req.pending_spell_id or req.target_id not in {None, str(character.id)}
            or character.concentration != continuation['check']['spell_name']
            or identity.get('combat_id') != str(combat.id)
            or identity.get('pending_reaction_id') != req.pending_reaction_id
            or frame.get('turn_token') != turn_token(combat)
            or sequence.get('index') != continuation['ray_index']
            or (checkpoint.get('application') or {}).get('target_state', {}).get('target_id') != str(character.id)
            or not checkpoint.get('concentration_started')):
        raise HTTPException(409, '原射线的专注选择已变化，请刷新。')
    check = {**deepcopy(continuation['check']), 'roll_result': deepcopy(save), 'broke': not save['success']}
    log = finish_concentration_check(character, check, str(session.id))
    await finish_ray_concentration(db, session, combat, character, checkpoint, log, caster_id)
    effect = {'hit_blocked': False, 'save': deepcopy(save), 'concentration_check': deepcopy(log.dice_result)}
    return await continue_ray_frame(db, session=session, combat=combat, character=character, req=req,
        origin=continuation, frame=frame, context=context, pending=pending, effect=effect, user_id=user_id, save=save)


async def continue_ray_frame(db, *, session, combat, character, req, origin, frame, context, pending,
        effect, user_id, save=None):
    caster_id, family = origin['caster_id'], origin['family']
    if family == 'character':
        from services.combat_ray_spell_service import resume_ray_reaction
        caster = await db.get(Character, caster_id)
        if not caster or str(caster.session_id) != str(session.id):
            raise HTTPException(409, '原施法者已离场，请刷新。')
        state = get_turn_state(combat, caster_id)
        state.pop('pending_spell_hit', None)
        save_turn_state(combat, caster_id, state)
        pending['hit_resolution'] = context['cast_state']
        pending.pop('pending_concentration', None)
        pending.pop('pending_defense', None)
        return await resume_ray_reaction(db, session=session, combat=combat, caster=caster,
            character=character, pending=pending, req=req, effect=effect, cast_state=context['cast_state'])
    if family == 'ai':
        from services.combat_ai_spell_save_decision_service import resume_paid_ai_cast
        return await resume_paid_ai_cast(db, session=session, combat=combat, character=character,
            req=req, saved=frame, caster_id=caster_id, user_id=user_id, effect=effect, save=save)
    from services.combat_ready_spell_hit_service import continue_ready_spell_choice
    from services.combat_movement_frame_service import movement_frame
    ready = frame['ready_action']
    owner_id = str(ready.get('_movement_owner_id') or character.id)
    parent = movement_frame(combat, owner_id, ready.get('_movement_depth', 0)) or {}
    entries = parent.get('ready_actions') or []
    if parent.get('phase') != 'ready' or not entries or entries[-1].get('actor_id') != caster_id:
        raise HTTPException(409, '准备法术所属移动已变化，请刷新。')
    state = get_turn_state(combat, caster_id)
    state.pop('pending_ready_spell_hit', None)
    save_turn_state(combat, caster_id, state)
    return await continue_ready_spell_choice(db, session=session, combat=combat, character=character,
        req=req, effect=effect, frame=frame, context=context, caster_id=caster_id)
