"""Freeze a paid player/AI ray injury while its new Rebuke is countered."""
from contextlib import nullcontext
from copy import deepcopy

from fastapi import HTTPException
from schemas.ws_events import CombatUpdate
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_ray_aftermath_service import ORIGIN
from services.combat_ray_concentration_service import load_ray_frame
from services.state_revision_service import atomic_combat_batch, COMBAT_BATCH_KEY


def snapshot(combat, origin):
    # Bind the entire saved cast, including its roll and paid ray checkpoint.
    # The parent stays frozen until the counter stack has finished.
    if origin.get('family') not in {'character', 'ai', 'ready', 'ready_damage', 'acid', 'acid_ready', 'acid_ai', 'acid_ready_ai',
            'area', 'area_ready', 'area_ai', 'area_ready_ai', 'missile', 'missile_ready', 'missile_ai', 'missile_ready_ai', 'single', 'single_ready', 'single_ai', 'single_ready_ai'}:
        raise HTTPException(409, '本次反制尚不能恢复该射线来源。')
    frame, context, pending = load_ray_frame(combat, origin)
    ready_damage = origin['family'] == 'ready_damage'
    single = origin.get('family') in {'single', 'single_ready', 'single_ai', 'single_ready_ai'}
    area = origin.get('family') in {'area', 'area_ready', 'area_ai', 'area_ready_ai'}
    acid = origin.get('family') in {'acid', 'acid_ready', 'acid_ai', 'acid_ready_ai'}
    darts = origin.get('family') in {'missile', 'missile_ready', 'missile_ai', 'missile_ready_ai'}
    seq = pending.get('area_sequence' if area else 'single_attack' if single else 'missile_sequence' if darts else 'acid_sequence' if acid else 'ray_sequence') or {}
    damage = (context.get('damage_concentration') if ready_damage else pending.get('area_damage' if area else 'single_damage' if single else 'missile_damage' if darts else 'acid_damage' if acid else 'ray_damage')) or {}
    after = damage.get('aftermath') or {}
    if (not frame or frame.get('turn_token') != turn_token(combat)
            or frame.get('combat_id', str(combat.id)) != str(combat.id)
            or (not ready_damage and not single and seq.get('index') != origin['target_index' if area or acid or darts else 'ray_index']) or after.get('origin') != origin
            or (single and (not origin.get('hit_id') or seq.get('hit_id') != origin['hit_id']
                or seq.get('target_id') != origin['target_id']))
            or (ready_damage and (context.get('completed_ready_result') or {}).get('target_id') != origin['target_id'])
            or (damage.get('application') or {}).get('target_state', {}).get('target_id') != origin['target_id']):
        raise HTTPException(409, '地狱斥责所属射线伤害已经改变，请刷新。')
    saved = {'frame': frame, 'context': context, 'pending': pending}
    if origin['family'] in {'ready', 'ready_damage', 'acid_ready', 'acid_ready_ai', 'missile_ready', 'single_ready', 'missile_ready_ai', 'single_ready_ai', 'area_ready', 'area_ready_ai'}:
        from services.ready_ray_rebuke_counterspell_service import movement_context
        saved['movement'] = movement_context(combat, origin, frame)
    return saved


def supports(incoming, combat):
    origin = incoming.get(ORIGIN) or {}
    if (incoming.get('resolution_stage') != 'after_damage' or incoming.get('damage_source') != 'spell'
            or incoming.get('attacker_id') != origin.get('caster_id')
            or incoming.get('target_id') != origin.get('target_id')):
        return False
    try:
        snapshot(combat, origin)
    except HTTPException:
        return False
    return True


async def capture_parent(db, session, combat, incoming, payload):
    origin = deepcopy(incoming[ORIGIN])
    saved = snapshot(combat, origin)
    if 'movement' in saved:
        from services.combat_movement_frame_service import movement_frame
        from services.combat_ready_move_continuation_service import parent_frames
        move = saved['movement']
        await parent_frames(db, session, combat, move['movement_owner_id'],
            movement_frame(combat, move['movement_owner_id'], move['movement_depth']))
        return {'parent_kind': 'ray_rebuke', 'ray_origin': origin, 'ray_parent': saved,
            'request': deepcopy(payload), **move}
    if origin['family'] in {'character', 'acid', 'single', 'area'}:
        root = saved['frame']['cast_state']['origin']
        receipt = {'key': root['receipt_key'], 'payload': deepcopy(root['payload'])}
    else:
        from services.ai_counterspell_service import identity
        receipt = {'key': identity(str(combat.id), turn_token(combat)),
            'payload': {'combat_id': str(combat.id), 'expected_turn_token': turn_token(combat)}}
    return {'parent_kind': 'ray_rebuke', 'ray_origin': origin, 'ray_parent': saved,
        'parent_receipt': receipt, 'request': deepcopy(payload)}


def parent_matches(combat, window):
    context = window.cast_state
    try:
        return snapshot(combat, context['ray_origin']) == context['ray_parent']
    except HTTPException:
        return False


async def continue_cast(db, session, combat, window):
    if window.cast_state.get('movement_owner_id'):
        from services.ready_ray_rebuke_counterspell_service import continue_cast as continue_ready
        return await continue_ready(db, session, combat, window)
    from services.instant_counterspell_service import matches
    from services.rebuke_counterspell_service import resolve_cast
    context = window.cast_state
    valid = matches(session, combat, window) and not context.get('closing_combat')
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        if valid and not window.reactor_id:
            response = await resume_ray(db, session, combat, window)
        else:
            response, _ = await resolve_cast(db, session, combat, window)
            if valid:
                receipt = context['parent_receipt']
                record = combat_receipt(session, receipt['key'])
                parent = deepcopy(record.response) if record and record.response else {}
                parent.update(pending_counterspell=True, pending_after_damage=True, pending_save=True,
                    pending_defense=False, reaction_prompt=deepcopy(response['reaction_prompt']),
                    narration=response['narration'], player_can_react=True)
                remember_combat_response(session, key=receipt['key'], combat_id=window.combat_id,
                    actor_id=context['ray_origin']['caster_id'], payload=receipt['payload'], response=parent)
                response = {**parent, **response, 'pending_after_damage': True}
        origin = context['origin']
        remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
            actor_id=window.caster_id, payload=origin['payload'], response=response)
    return response, CombatUpdate(**response)


async def resume_ray(db, session, combat, window):
    from api.combat.schemas import ReactionRequest
    from services.combat_ray_aftermath_service import finish_ray_aftermath
    from services.rebuke_counterspell_service import resolve_cast
    async def resume_saved_ray(_session_id, _request, _db, _user_id, **_flags):
        response, _ = await resolve_cast(db, session, combat, window)
        return response
    await finish_ray_aftermath(db, session_id=str(session.id), req=ReactionRequest(**window.cast_state['request']),
        user_id=session.host_user_id or session.user_id, resolve_reaction=resume_saved_ray,
        resolve_other=resume_saved_ray, saved_rebuke=window)
    # Use the canonical receipt; the outer route projects for the actual owner.
    response = deepcopy(combat_receipt(session, window.cast_state['origin']['receipt_key']).response)
    response['pending_counterspell'] = False
    return response
