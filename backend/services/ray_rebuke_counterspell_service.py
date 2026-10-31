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
    if origin.get('family') not in {'character', 'ai'}:
        raise HTTPException(409, '本次反制尚不能恢复该射线来源。')
    frame, context, pending = load_ray_frame(combat, origin)
    seq, damage = pending.get('ray_sequence') or {}, pending.get('ray_damage') or {}
    after = damage.get('aftermath') or {}
    if (not frame or frame.get('turn_token') != turn_token(combat)
            or frame.get('combat_id', str(combat.id)) != str(combat.id)
            or seq.get('index') != origin['ray_index'] or after.get('origin') != origin
            or (damage.get('application') or {}).get('target_state', {}).get('target_id') != origin['target_id']):
        raise HTTPException(409, '地狱斥责所属射线伤害已经改变，请刷新。')
    return {'frame': frame, 'context': context, 'pending': pending}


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


def capture_parent(combat, incoming, payload):
    origin = deepcopy(incoming[ORIGIN])
    saved = snapshot(combat, origin)
    if origin['family'] == 'character':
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
    from api.combat.schemas import ReactionRequest
    from services.combat_ray_aftermath_service import finish_ray_aftermath
    from services.instant_counterspell_service import matches
    from services.rebuke_counterspell_service import resolve_cast
    context = window.cast_state
    valid = matches(session, combat, window) and not context.get('closing_combat')
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        if valid and not window.reactor_id:
            async def resume_saved_ray(_session_id, _request, _db, _user_id, **_flags):
                response, _ = await resolve_cast(db, session, combat, window)
                return response
            await finish_ray_aftermath(db, session_id=str(session.id), req=ReactionRequest(**context['request']),
                user_id=session.host_user_id or session.user_id, resolve_reaction=resume_saved_ray,
                resolve_other=resume_saved_ray, saved_rebuke=window)
            # The finisher's return is projected for its caller. Use the
            # canonical receipt so the outer route can project for each owner.
            response = deepcopy(combat_receipt(session, context['origin']['receipt_key']).response)
            response['pending_counterspell'] = False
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
