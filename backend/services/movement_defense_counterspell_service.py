"""Resume a saved movement weapon hit after its paid defensive counter chain."""
from contextlib import nullcontext
from copy import deepcopy

from models import Character
from schemas.ws_events import CombatUpdate
from services.combat_command_service import remember_combat_response
from services.combat_movement_frame_service import movement_frame
from services.ready_spell_defense_counterspell_service import movement_identity
from services.state_revision_service import atomic_combat_batch, COMBAT_BATCH_KEY


def supports(incoming, combat):
    if (incoming.get('trigger') != 'incoming_attack' or incoming.get('resolution_stage') != 'before_damage'
            or incoming.get('damage_basis') != 'raw_v1' or len(incoming.get('events', [])) != 1):
        return False
    owner = incoming.get('movement_owner_id')
    if not owner or incoming.get('damage_source') or not incoming.get('is_attack', True):
        return False
    if any(key.startswith(('active_', 'ray_', 'ai_')) or key.endswith('_hit_owner_id')
            or key in {'continuation', 'riposte_origin'} for key in incoming):
        return False
    frame = movement_frame(combat, owner)
    if not frame or frame.get('phase') not in {'ready', 'opportunity'}:
        return False
    entries = frame.get('ready_actions') if frame['phase'] == 'ready' else frame.get('opportunities')
    hit = (entries[-1] if frame['phase'] == 'ready' else entries[-1]['result']) if entries else {}
    return bool(hit.get('awaiting_damage') and str(hit.get('actor_id')) == str(incoming.get('attacker_id')))


def capture_parent(combat, incoming, payload):
    owner = incoming['movement_owner_id']
    frame = movement_frame(combat, owner)
    result = {'parent_kind': 'movement_hit', 'movement_owner_id': owner,
        'movement_depth': frame.get('depth', 0), 'movement_parent': movement_identity(frame),
        # Keep the caller's exact payload. Trigger binding may have filled in
        # req.target_id; using that mutated request would poison later receipts.
        'request': deepcopy(payload)}
    from services.movement_rebuke_parent_service import chain, snapshot
    if chain(combat, owner, validate_root=False)[-1][1].get('kind') == 'area_push':
        result['movement_chain'] = snapshot(combat, owner)
    return result


def parent_matches(combat, window):
    context = window.cast_state
    if 'movement_chain' in context:
        from fastapi import HTTPException
        from services.movement_rebuke_parent_service import snapshot
        try:
            return snapshot(combat, context['movement_owner_id'], context['movement_depth']) == context['movement_chain']
        except HTTPException:
            return False
    return movement_identity(movement_frame(combat, context['movement_owner_id'],
        context['movement_depth'])) == context['movement_parent']


async def owns_defense_request(db, session, combat, state, req):
    incoming = state.get('pending_attack_reaction') or {}
    if (incoming.get('pending_reaction_id') == req.pending_reaction_id
            and req.reaction_type in {'shield', 'absorb_elements'} and supports(incoming, combat)):
        from services.combat_incoming_attack_service import incoming_attack_absent
        defender = await db.get(Character, req.character_id)
        return bool(defender and not await incoming_attack_absent(db, session, defender, incoming, combat=combat))
    from services.instant_counterspell_service import windows
    pending = state.get('pending_spell_reaction') or {}
    window = windows(session).get(pending.get('instant_spell_id'))
    return bool(window and pending.get('pending_reaction_id') == req.pending_reaction_id
        and window.cast_state.get('parent_kind') == 'movement_hit')


async def continue_cast(db, session, combat, window):
    from api.combat.schemas import ReactionRequest
    from services.combat_move_continuation_service import finish_movement_reaction
    from services.defense_counterspell_service import resolve_cast
    from services.instant_counterspell_service import matches
    context = window.cast_state
    valid = matches(session, combat, window) and not context.get('closing_combat')
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        if valid and window.reactor_id and (context.get('movement_chain') or {}).get('area_spell'):
            # The existing push frame owns the unfinished hit. Until the
            # counter stack closes, keep that frame exactly as captured.
            response, _ = await resolve_cast(db, session, combat, window)
            response['pending_movement'] = True
        elif valid:
            async def resume_saved_hit(_session_id, _request, _db, _user_id):
                response, _ = await resolve_cast(db, session, combat, window)
                return response
            response = await finish_movement_reaction(db, session_id=str(session.id),
                req=ReactionRequest(**context['request']), user_id=session.host_user_id or session.user_id,
                resolve_reaction=resume_saved_hit, saved_defense_owner=context['movement_owner_id'])
        else:
            response, _ = await resolve_cast(db, session, combat, window)
        origin = context['origin']
        remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
            actor_id=window.caster_id, payload=origin['payload'], response=deepcopy(response))
    return response, CombatUpdate(**response)


async def allows_paid_pushing_attack(db, session, combat, state, req):
    """Admit only the exact child defense of a validated, already-paid push."""
    if not await owns_defense_request(db, session, combat, state, req):
        return False
    incoming = state.get('pending_attack_reaction') or {}
    owner = incoming.get('movement_owner_id')
    frame = movement_frame(combat, owner) if owner else None
    if not frame:
        return False
    from services.combat_pushing_move_continuation_service import pushing_parent_context
    return bool(await pushing_parent_context(db, session, combat, owner, frame, allow_other=True))
