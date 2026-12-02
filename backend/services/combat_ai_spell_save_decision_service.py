"""Resume a paid AI cast, including its end-of-turn, in the choice transaction."""
from copy import deepcopy
from contextlib import nullcontext

from services.combat_reaction_command_service import reaction_command_payload
from fastapi import HTTPException

from services.combat_command_service import remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_spell_save_phase_service import accept_spell_save_choice
from services.combat_turn_state_service import get_turn_state
from services.state_revision_service import atomic_combat_batch, COMBAT_BATCH_KEY, commit_revisioned


def _remember_choice(session, combat, saved, *, actor_id, event_id, payload, response):
    from services.ai_counterspell_service import identity
    from services.ai_spell_enemy_shield_service import KINDS

    effect = response.get('reaction_effect') or {}
    from services.combat_slow_spell_delay_service import MANUAL_AI_COMPLETION

    parent = None
    if effect.get('source') in KINDS:
        manual = saved.get(MANUAL_AI_COMPLETION)
        parent = manual['receipt_key'] if manual else identity(str(combat.id), saved['turn_token'])
    remember_combat_response(session, key=f'reaction:{event_id}', combat_id=str(combat.id), actor_id=actor_id,
        payload=payload, response=response, follow_spell_receipt=parent)


async def resume_ai_spell_save(db, *, session, combat, character, req, continuation, save, user_id):
    origin = continuation['origin']
    caster_id = origin.get('caster_id')
    current = combat.turn_order[combat.current_turn_index]
    saved = deepcopy(get_turn_state(combat, caster_id).get('ai_spell_continuation'))
    resolution = (saved or {}).get('save_resolution') or {}
    if (origin.get('source') != 'ai_spell' or continuation['target_id'] != str(character.id)
            or not saved or saved.get('turn_token') != turn_token(combat)
            or str(current.get('character_id')) != caster_id
            or resolution.get('origin') != origin or resolution.get('phase') != continuation['phase']):
        raise HTTPException(409, 'AI法术的待处理豁免已经改变，请刷新。')
    resolution['phase'] = accept_spell_save_choice(continuation, save)
    if continuation.get('choice') == 'bardic':
        resolution['phase'].setdefault('bardic_choices', {})[str(character.id)] = True
    return await resume_paid_ai_cast(db, session=session, combat=combat, character=character,
        req=req, saved=saved, caster_id=caster_id, user_id=user_id, save=save)


async def resume_paid_ai_cast(db, *, session, combat, character, req, saved, caster_id, user_id,
        save=None, effect=None, return_result=False, defer_publication=False):
    from api.combat.ai_turn_context import build_ai_turn_context
    from api.combat.ai_turn_spell import handle_ai_spell_action
    from api.combat.ai_turn import _broadcast_ai_turn_result
    from services.encounter_objectives import automatic_objective
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.combat_service import CombatService
    from services.ai_spell_enemy_shield_service import KINDS, require_paid_ai_shield_receipts
    from services.enemy_spell_shield_counterspell_service import ABSORB_EFFECTS, EFFECTS

    hit = saved.get('hit_resolution') or {}
    if any(row.get('source') in KINDS for key in (EFFECTS, ABSORB_EFFECTS) for row in hit.get(key, [])):
        require_paid_ai_shield_receipts(session, combat, caster_id, saved)

    current = combat.turn_order[combat.current_turn_index]
    state = session.game_state or {}
    enemies = list(state.get('enemies', []))
    context = await build_ai_turn_context(db, session, combat, caster_id, current.get('name', ''), enemies)
    choices = saved.setdefault('return_receipts', [])
    if not any(row['pending_reaction_id'] == req.pending_reaction_id for row in choices):
        choices.append({'actor_id': str(character.id), 'pending_reaction_id': req.pending_reaction_id,
            'payload': reaction_command_payload(req), 'kind': req.reaction_type,
            'effect': {**deepcopy(effect or {}), **({'save': deepcopy(save)} if save is not None else {})}})
    seq = ((saved.get('hit_resolution') or {}).get('single_attack')
        or (saved.get('hit_resolution') or {}).get('missile_sequence')
        or (saved.get('hit_resolution') or {}).get('acid_sequence')
        or (saved.get('hit_resolution') or {}).get('area_sequence')
        or (saved.get('hit_resolution') or {}).get('ray_sequence'))
    if seq is not None:
        from services.combat_ray_spell_service import remember_ray_choice
        remember_ray_choice(seq, {'actor_id': str(character.id), 'pending_reaction_id': req.pending_reaction_id,
            'payload': reaction_command_payload(req), 'kind': req.reaction_type, 'effect': deepcopy(effect or {})})
    try:
        with (nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db)):
            result = await handle_ai_spell_action(str(session.id), db, session, combat, combat.turn_order,
                (combat.current_turn_index + 1) % len(combat.turn_order), caster_id, current.get('name', ''),
                context['enemy_ref'] is not None, context['ally_ref'], saved['actor_derived'],
                saved['decided_target_id'], saved['decided_reason'], saved['decision'], state, enemies,
                context['enemies_alive'], context['all_characters'], enemy=context['enemy_ref'], resume_cast=saved)
            if result is None:
                raise HTTPException(409, '已支付的AI法术无法继续结算，请刷新。')
            from services.combat_banishment_return_ai_spell_service import decorate_ai_spell_return
            result = await decorate_ai_spell_return(db, session=session, combat=combat,
                actor_id=caster_id, token=saved['turn_token'], result=result)
            from services.ai_counterspell_service import (
                current_ai_area_fall_prompt, remember_result, require_ai_area_fall_wait,
            )
            area_fall_wait = bool(current_ai_area_fall_prompt(combat, caster_id, saved['turn_token']))
            if area_fall_wait:
                await require_ai_area_fall_wait(db, session, combat, caster_id, saved['turn_token'],
                    result.get('reaction_prompt'))
            if automatic_objective(combat) and not (result.get('pending_save') or area_fall_wait):
                over, outcome = await check_and_cleanup_combat_outcome(db, session=session, session_id=session.id,
                    enemies=list((session.game_state or {}).get('enemies', [])),
                    check_combat_over=CombatService().check_combat_over)
                result = {**result, 'combat_over': over, 'outcome': outcome}
            # Acid's non-spell defenses have no Counterspell parent to create
            # the original AI receipt. Retain it once a real defense was chosen.
            # Pure save/concentration continuations keep their existing boundary.
            acid_defense = bool(((saved.get('hit_resolution') or {}).get('acid_sequence')
                or (saved.get('hit_resolution') or {}).get('area_sequence')
                or (saved.get('hit_resolution') or {}).get('single_attack')
                or (saved.get('hit_resolution') or {}).get('missile_sequence'))
                and saved.get('hit_reaction'))
            remember_result(session, combat, caster_id, saved['turn_token'], result, saved=saved,
                allow_new_defense=acid_defense or area_fall_wait)
            prompt = result.get('reaction_prompt')
            response = {**result, 'pending_save': bool(result.get('pending_save')),
                'pending_defense': bool(result.get('pending_defense')),
                'pending_concentration': bool(result.get('pending_concentration')),
                'pending_after_damage': bool(result.get('pending_after_damage')),
                'reaction_type': req.reaction_type, 'pending_reaction_id': req.pending_reaction_id,
                'reaction_resolved': True, 'class_resources': dict(character.class_resources or {}),
                'remaining_slots': dict(character.spell_slots or {}),
                'reaction_prompt': prompt if prompt and prompt['reactor_character_id'] == str(character.id) else None,
                'reaction_effect': {**(effect or {}), 'class_resources': dict(character.class_resources or {}),
                    **({'save': save} if save is not None else {})}}
            if req.reaction_type == 'bardic_spell_save' and (bonus := (save or {}).get('bardic_inspiration')):
                response['reaction_effect']['bardic_inspiration'] = bonus
            if (save or {}).get('indomitable'):
                response['dice_roll'] = {'faces': 20, 'result': save['indomitable'].get('rolled_result', save['d20']), 'rolls': save['indomitable']['rolls'],
                    'count': len(save['indomitable']['rolls']), 'label': '不屈：法术豁免'}
            from services.combat_ray_concentration_service import concentration_response
            concentration_response(response, effect or {})
            _remember_choice(session, combat, saved, event_id=req.pending_reaction_id,
                actor_id=str(character.id), payload=reaction_command_payload(req),
                response=response)
            if seq is not None:
                from models import Character
                for receipt in seq['reactions']:
                    reactor = await db.get(Character, receipt['actor_id'])
                    answer = {**response, 'reaction_type': receipt['kind'],
                        'pending_reaction_id': receipt['pending_reaction_id'],
                        'remaining_slots': dict(reactor.spell_slots or {}),
                        'class_resources': dict(reactor.class_resources or {}),
                        'reaction_effect': {**receipt['effect'], 'class_resources': dict(reactor.class_resources or {})},
                        'reaction_prompt': prompt if prompt and prompt['reactor_character_id'] == receipt['actor_id'] else None}
                    answer['player_can_react'] = bool(answer['reaction_prompt'])
                    if response.get('concentration_check'):
                        answer.pop('concentration_check', None)
                        answer.pop('dice_roll', None)
                    concentration_response(answer, receipt['effect'])
                    _remember_choice(session, combat, saved, event_id=receipt['pending_reaction_id'],
                        actor_id=receipt['actor_id'], payload=receipt['payload'], response=answer)
                    if receipt['pending_reaction_id'] == req.pending_reaction_id:
                        response = answer
            if seq is not None:
                from services.combat_ray_aftermath_service import refresh_ray_aftermath_receipts
                await refresh_ray_aftermath_receipts(db, session, combat, seq, response)
            from services.combat_acid_splash_service import is_acid_splash
            acid = is_acid_splash(((saved.get('hit_resolution') or saved.get('save_resolution') or {}).get('spell_data') or {}))
            # A paid area may finish directly from its last save without ever
            # creating a hit-resolution frame. Its earlier choices still belong
            # to this completed cast and must receive the final result.
            area_save = saved.get('save_resolution') or {}
            area_save_complete = (area_save.get('area_spell_policy') == 1
                and isinstance(area_save.get('area_plan'), dict) and not result.get('pending_save'))
            single_save_complete = not result.get('pending_save') and (
                area_save.get('blight_spell_policy') == 1 and isinstance(area_save.get('blight_target_facts'), dict)
                or area_save.get('toll_spell_policy') == 1 and isinstance(area_save.get('toll_target_facts'), dict))
            initial_bardic_resolved = not result.get('pending_save') and (area_save.get('phase') or {}).get('bardic_choices')
            if result.get('return_spell') or saved.get('damage_concentration') or acid or area_save_complete or single_save_complete or initial_bardic_resolved or (saved.get('hit_resolution') or {}).get('area_sequence') or (saved.get('hit_resolution') or {}).get('missile_sequence') or (saved.get('hit_resolution') or {}).get('single_attack'):
                await sync_ai_spell_choices(db, session=session, combat=combat, saved=saved, result=result)
                from services.combat_command_service import combat_receipt
                response = combat_receipt(session, f'reaction:{req.pending_reaction_id}').response
        if not defer_publication:
            await commit_revisioned(db, session, session_changed=bool(result.get('combat_over')), combat_changed=True)
    except BaseException:
        await db.rollback()
        raise
    if not defer_publication:
        await _broadcast_ai_turn_result(session, combat, db, result, user_id)
    return (response, result) if return_result else response


async def sync_ai_spell_choices(db, *, session, combat, saved, result):
    """Advance earlier decisions with their own costs and dice, keeping raw prompts for projection."""
    from models import Character
    from services.combat_ray_concentration_service import concentration_response
    sequence = ((saved.get('hit_resolution') or {}).get('single_attack')
        or (saved.get('hit_resolution') or {}).get('missile_sequence')
        or (saved.get('hit_resolution') or {}).get('acid_sequence')
        or (saved.get('hit_resolution') or {}).get('area_sequence')
        or (saved.get('hit_resolution') or {}).get('ray_sequence') or {})
    choices = {row['pending_reaction_id']: row for row in sequence.get('reactions', [])}
    choices.update({row['pending_reaction_id']: row for row in saved.get('return_receipts', [])})
    for row in choices.values():
        actor = await db.get(Character, row['actor_id'])
        if not actor:
            continue
        effect = deepcopy(row['effect'])
        answer = {**deepcopy(result), 'reaction_type': row['kind'], 'reaction_resolved': True,
            'pending_reaction_id': row['pending_reaction_id'],
            'class_resources': dict(actor.class_resources or {}), 'remaining_slots': dict(actor.spell_slots or {}),
            'reaction_effect': {**effect, 'class_resources': dict(actor.class_resources or {})}}
        save = effect.get('save') or {}
        if row['kind'] == 'bardic_spell_save' and (bonus := save.get('bardic_inspiration')):
            answer['reaction_effect']['bardic_inspiration'] = bonus
        if save.get('indomitable'):
            answer['dice_roll'] = {'faces': 20, 'result': save['indomitable'].get('rolled_result', save['d20']),
                'rolls': save['indomitable']['rolls'], 'count': len(save['indomitable']['rolls']), 'label': '不屈：法术豁免'}
        concentration_response(answer, effect)
        _remember_choice(session, combat, saved, event_id=row['pending_reaction_id'],
            actor_id=row['actor_id'], payload=row['payload'], response=answer)
    from services.combat_ray_aftermath_service import refresh_ray_aftermath_receipts
    await refresh_ray_aftermath_receipts(db, session, combat, sequence, result)
