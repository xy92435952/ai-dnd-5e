"""A new Rebuke after a settled weapon hit pauses its original ordinary move."""
from contextlib import nullcontext
from copy import deepcopy

from models import Character
from schemas.ws_events import CombatUpdate
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_movement_frame_service import movement_frame
from services.ready_spell_defense_counterspell_service import movement_identity
from services.state_revision_service import atomic_combat_batch, COMBAT_BATCH_KEY


def supports(incoming, combat):
    if (incoming.get('trigger') != 'incoming_attack' or incoming.get('resolution_stage') != 'after_damage'
            or incoming.get('damage_source') not in {None, 'weapon'}):
        return False
    owner = incoming.get('movement_owner_id')
    if not owner or any(key.startswith(('active_', 'ray_', 'ai_')) or key.endswith('_hit_owner_id')
            or key in {'continuation', 'riposte_origin'} for key in incoming):
        return False
    frame = movement_frame(combat, owner)
    # Nested reaction/pushing/return moves need their entire parent chain bound.
    if (not frame or frame.get('kind') or frame.get('source') or frame.get('depth', 0)
            or frame.get('outer_frames') or frame.get('phase') not in {'ready', 'opportunity'}):
        return False
    ready = frame['phase'] == 'ready'
    entries = frame.get('ready_actions' if ready else 'opportunities') or []
    hit = (entries[-1] if ready else entries[-1]['result']) if entries else {}
    return bool(not hit.get('awaiting_damage') and hit.get('incoming_attack') and hit.get('damage', 0) > 0
        and str(hit.get('actor_id')) == str(incoming.get('attacker_id')))


def capture_parent(combat, incoming, payload):
    owner = incoming['movement_owner_id']
    frame = movement_frame(combat, owner)
    return {'parent_kind': 'movement_rebuke', 'movement_owner_id': owner,
        'movement_depth': frame.get('depth', 0), 'movement_parent': movement_identity(frame),
        'request': deepcopy(payload)}


def parent_matches(combat, window):
    context = window.cast_state
    return movement_identity(movement_frame(combat, context['movement_owner_id'],
        context['movement_depth'])) == context['movement_parent']


async def owns_request(db, session, combat, state, req):
    incoming = state.get('pending_attack_reaction') or {}
    if (incoming.get('pending_reaction_id') == req.pending_reaction_id
            and req.reaction_type == 'hellish_rebuke' and supports(incoming, combat)):
        from services.combat_rebuke_absence_service import rebuke_trigger_absent
        caster = await db.get(Character, req.character_id)
        return bool(caster and not await rebuke_trigger_absent(db, session, caster, incoming))
    from services.instant_counterspell_service import windows
    pending = state.get('pending_spell_reaction') or {}
    window = windows(session).get(pending.get('instant_spell_id'))
    return bool(window and pending.get('pending_reaction_id') == req.pending_reaction_id
        and window.cast_state.get('parent_kind') == 'movement_rebuke')


async def continue_cast(db, session, combat, window):
    from api.combat.schemas import ReactionRequest
    from services.combat_move_continuation_service import finish_movement_reaction
    from services.instant_counterspell_service import matches
    from services.rebuke_counterspell_service import resolve_cast
    context = window.cast_state
    valid = matches(session, combat, window) and not context.get('closing_combat')
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        if valid:
            async def resume_saved_move(_session_id, _request, _db, _user_id):
                response, _ = await resolve_cast(db, session, combat, window)
                return response
            response = await finish_movement_reaction(db, session_id=str(session.id),
                req=ReactionRequest(**context['request']), user_id=session.host_user_id or session.user_id,
                resolve_reaction=resume_saved_move, saved_defense_owner=context['movement_owner_id'])
            # The public helper returns a host projection. Keep the canonical
            # receipt for subsequent guest saves and per-user broadcasts.
            record = combat_receipt(session, context['origin']['receipt_key'])
            if record and record.response is not None:
                response = deepcopy(record.response)
        else:
            response, _ = await resolve_cast(db, session, combat, window)
        origin = context['origin']
        remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
            actor_id=window.caster_id, payload=origin['payload'], response=deepcopy(response))
    return response, CombatUpdate(**response)
