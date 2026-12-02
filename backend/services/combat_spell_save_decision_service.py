"""Finish a committed spell after its defenders choose their failed-save results."""
from copy import deepcopy

from services.combat_reaction_command_service import reaction_command_payload
from fastapi import HTTPException

from models import Character
from services.combat_pending_spell_service import find_pending_spell
from services.combat_spell_confirm_service import confirm_pending_spell
from services.combat_spell_save_phase_service import SpellSavePending, accept_spell_save_choice
from services.combat_confirmed_spell_response_service import build_confirmed_spell_response, build_waiting_spell_response
from services.combat_command_service import remember_combat_response
from services.state_revision_service import commit_revisioned
from services.spell_service import spell_service
from services.combat_outcome_service import check_and_cleanup_combat_outcome


async def remember_bardic_spell_response(db, *, session, combat, origin, caster_response, prompt=None):
    """Keep the earlier Bardic decision receipt in sync while Indomitable continues."""
    receipt = origin.get('bardic_receipt')
    if not receipt:
        return None
    actor = await db.get(Character, receipt['actor_id'])
    if actor is None:
        raise HTTPException(409, '原吟游激励选择角色已不存在。')
    from services.combat_turn_state_service import get_turn_state
    response = {**caster_response, 'action': 'reaction_prompt' if prompt else 'spell',
        'reaction_type': 'bardic_spell_save', 'reaction_resolved': True, 'pending_save': bool(prompt),
        'reaction_prompt': prompt if caster_response.get('return_spell') or (prompt and prompt['reactor_character_id'] == str(actor.id)) else None,
        'class_resources': dict(actor.class_resources or {}),
        'reaction_effect': {'class_resources': dict(actor.class_resources or {}),
            'used_bardic_inspiration': receipt['used']},
        'caster_turn_state': caster_response.get('turn_state'),
        '_caster_turn_state_owner_id': (caster_response.get('caster_state') or {}).get('entity_id'),
        'turn_state': get_turn_state(combat, actor.id), '_turn_state_owner_id': str(actor.id)}
    response.pop('remaining_slots', None)
    remember_combat_response(session, key=receipt['key'], combat_id=str(combat.id),
        actor_id=str(actor.id), payload=receipt['payload'], response=response)
    return response


async def resume_confirmed_spell_save(db, *, session, combat, character, req, continuation, save):
    origin = continuation['origin']
    if origin.get('source') not in {'spell_confirm', 'ready_wild_magic'} or continuation['target_id'] != str(character.id):
        raise HTTPException(409, '法术豁免选择的来源已经改变，请刷新。')
    caster_id, pending = find_pending_spell(combat.turn_states or {}, origin['pending_spell_id'])
    resolution = (pending or {}).get('save_resolution') or {}
    if (not pending or resolution.get('origin') != origin
            or resolution.get('phase') != continuation['phase']):
        raise HTTPException(409, '待处理法术与豁免选择不一致，请刷新。')
    caster = await db.get(Character, caster_id)
    if caster is None or str(caster.session_id) != str(session.id):
        raise HTTPException(409, '原施法者已不属于当前战役。')
    from services.combat_area_spell_continuation_service import (
        bind_area_shield_after_choices, require_area_ready_confirmed_receipts,
    )
    require_area_ready_confirmed_receipts(session, combat, str(caster_id), pending, origin)
    pending = deepcopy(pending)
    pending['save_resolution']['phase'] = accept_spell_save_choice(continuation, save)
    if continuation.get('choice') == 'bardic':
        pending['initial_bardic_receipt'] = {'pending_id': req.pending_reaction_id,
            'kind': req.reaction_type, 'actor_id': str(character.id),
            'payload': reaction_command_payload(req), 'save': deepcopy(save)}
    from services.combat_spell_reference_service import saved_spell_name
    from services.combat_blight_cast_service import saved_blight_cast
    from services.combat_toll_cast_service import saved_toll_cast
    original_cast = saved_blight_cast(pending) or saved_toll_cast(pending)
    if original_cast:
        spell = original_cast['spell']
    elif pending.get('area_plan'):
        from services.combat_area_cast_service import require_area_cast
        spell = require_area_cast(pending.get('area_cast_snapshot'))['spell']
    else:
        spell = spell_service.get(saved_spell_name(pending, snapshot=resolution.get('spell')))
    if spell is None:
        raise HTTPException(409, '原法术定义暂不可用，请刷新。')
    from services.combat_acid_splash_service import is_acid_splash
    if pending.get('area_plan') or is_acid_splash(spell) or original_cast:
        choice = {'actor_id': str(character.id),
            'key': f'reaction:{req.pending_reaction_id}', 'payload': reaction_command_payload(req),
            'pending_reaction_id': req.pending_reaction_id, 'kind': req.reaction_type,
            'effect': {'save': deepcopy(save)},
            **({'dice_roll': {'faces': 20, 'result': save['indomitable'].get('rolled_result', save['d20']),
                'rolls': deepcopy(save['indomitable']['rolls']), 'count': len(save['indomitable']['rolls']),
                'label': '不屈：法术豁免'}} if save.get('indomitable') else {})}
        if original_cast:
            sequence = pending.get('single_attack')
            if not isinstance(sequence, dict) or not isinstance(sequence.get('reactions'), list):
                raise HTTPException(409, '原法术的单目标结算记录不完整，请核实存档。')
            from services.combat_ray_spell_service import remember_ray_choice
            remember_ray_choice(sequence, choice)
        else:
            pending.setdefault('area_save_choices' if pending.get('area_plan') else 'acid_save_choices', []).append(choice)
    from services.combat_spell_hit_reaction_service import SpellHitPending
    from services.combat_banishment_return_ray_service import RayReturnPending, ray_return_event
    next_prompt = None
    try:
        confirmed = await confirm_pending_spell(db, session_id=session.id, session=session,
            combat_obj=combat, caster=caster, caster_entity_id=str(caster_id), pending=pending, spell=spell,
            state=session.game_state or {}, enemies=list((session.game_state or {}).get('enemies', [])),
            damage_values=None, check_combat_outcome_func=check_and_cleanup_combat_outcome)
        caster_response, event = build_confirmed_spell_response(db, session=session, combat=combat,
            caster=caster, confirmed=confirmed)
        from services.combat_banishment_return_spell_service import begin_spell_return
        caster_response, event = await begin_spell_return(db, session=session, combat=combat, caster=caster,
            origin=origin, response=caster_response, event=event)
        next_prompt = caster_response.get('reaction_prompt')
    except (SpellSavePending, SpellHitPending) as waiting:
        next_prompt = waiting.prompt
        caster_response, event = build_waiting_spell_response(session=session, combat=combat, caster=caster,
            pending=pending, prompt=next_prompt)
    except RayReturnPending as waiting:
        caster_response = waiting.response
        event = ray_return_event(caster, caster_response)
        next_prompt = caster_response.get('reaction_prompt')
    remember_combat_response(session, key=origin['receipt_key'], combat_id=str(combat.id),
        actor_id=str(caster_id), payload=origin['payload'], response=caster_response)
    await remember_bardic_spell_response(db, session=session, combat=combat, origin=origin,
        caster_response=caster_response, prompt=next_prompt)
    response = {**caster_response, 'action': 'reaction_prompt' if next_prompt else 'spell',
        'reaction_type': req.reaction_type, 'pending_reaction_id': req.pending_reaction_id,
        'reaction_resolved': True, 'pending_save': bool(next_prompt),
        'reaction_prompt': next_prompt if caster_response.get('return_spell') or (next_prompt and next_prompt['reactor_character_id'] == str(character.id)) else None,
        'class_resources': dict(character.class_resources or {}),
        'reaction_effect': {'class_resources': dict(character.class_resources or {}), 'save': save}}
    if str(character.id) != str(caster_id):
        response.pop('remaining_slots', None)
        response['caster_turn_state'] = response.pop('turn_state', None)
        response['_caster_turn_state_owner_id'] = str(caster_id)
    if req.reaction_type == 'bardic_spell_save' and (bonus := save.get('bardic_inspiration')):
        response['reaction_effect']['bardic_inspiration'] = bonus
    if save.get('indomitable'):
        response['dice_roll'] = {'faces': 20, 'result': save['indomitable'].get('rolled_result', save['d20']), 'rolls': save['indomitable']['rolls'],
            'count': len(save['indomitable']['rolls']), 'label': '不屈：法术豁免'}
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=response)
    prior_bardic = pending.get('initial_bardic_receipt')
    if prior_bardic and prior_bardic['pending_id'] != req.pending_reaction_id:
        prior_save = prior_bardic['save']
        answer = {**response, 'reaction_type': prior_bardic['kind'],
            'pending_reaction_id': prior_bardic['pending_id'],
            'reaction_effect': {**response['reaction_effect'], 'save': prior_save}}
        answer.pop('dice_roll', None)
        if prior_save.get('bardic_inspiration'):
            answer['reaction_effect']['bardic_inspiration'] = prior_save['bardic_inspiration']
        remember_combat_response(session, key=f"reaction:{prior_bardic['pending_id']}", combat_id=str(combat.id),
            actor_id=prior_bardic['actor_id'], payload=prior_bardic['payload'], response=answer)
    sequence = pending.get('area_sequence') or pending.get('acid_sequence') or (pending.get('single_attack') if original_cast else None)
    if sequence:
        from services.combat_ray_spell_service import sync_ray_choice_receipts
        await sync_ray_choice_receipts(db, session=session, combat=combat, caster=caster,
            sequence=sequence, response=caster_response, prompt=next_prompt)
        # Preserve the current save decision's own die/result in its response.
        remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
            actor_id=str(character.id), payload=reaction_command_payload(req), response=response)
    from services.ready_enemy_weapon_shield_service import FLAG
    if (next_prompt or {}).get(FLAG):
        origins = list((sequence or {}).get('reactions', []))
        if origin.get('bardic_receipt'):
            origins.append(origin['bardic_receipt'])
        origins.append({'key': f'reaction:{req.pending_reaction_id}', 'actor_id': str(character.id),
            'payload': reaction_command_payload(req)})
        bind_area_shield_after_choices(session, combat, next_prompt, origins)
    await commit_revisioned(db, session, session_changed=bool(response.get('combat_over')), combat_changed=True)
    from api.combat._shared import _broadcast_combat
    await _broadcast_combat(session, combat, event, db=db)
    return response
