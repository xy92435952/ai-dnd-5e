"""A defensive counter chain remains a child of the original paid boss attack."""
from contextlib import nullcontext
from copy import deepcopy

from models import Character
from schemas.ws_events import CombatUpdate
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_legendary_continuation_service import FRAME
from services.combat_turn_state_service import get_turn_state
from services.state_revision_service import atomic_combat_batch, COMBAT_BATCH_KEY


def identity(frame):
    if frame is None:
        return None
    result = deepcopy(frame)
    for key in ('receipts', 'children'):
        result.pop(key, None)
    return result


def supports(incoming, combat):
    if (incoming.get('trigger') != 'incoming_attack' or incoming.get('resolution_stage') != 'before_damage'
            or incoming.get('damage_basis') != 'raw_v1' or len(incoming.get('events', [])) != 1):
        return False
    if any(key.endswith('_owner_id') or key.startswith(('active_', 'movement_', 'ready_', 'ray_', 'ai_'))
            or key in {'damage_source', 'deferred_hit_effects', 'continuation', 'riposte_origin'} for key in incoming):
        return False
    frame = get_turn_state(combat, incoming.get('attacker_id')).get(FRAME) or {}
    return bool(frame.get('phase') == 'effects'
        and str(frame.get('target_id')) == str(incoming.get('target_id'))
        and incoming.get('pending_reaction_id') in frame.get('children', []))


def capture_parent(combat, incoming, payload):
    from services.combat_banishment_return_boss_service import FRAME as RETURN_FRAME
    owner = incoming['attacker_id']
    return {'parent_kind': 'legendary_hit', 'parent_id': owner,
        'parent_frame': identity(get_turn_state(combat, owner).get(FRAME)),
        'return_frame': identity((combat.grid_data or {}).get(RETURN_FRAME)),
        'request': deepcopy(payload)}


def parent_matches(combat, window):
    return parent_context_matches(combat, window.cast_state)


def parent_context_matches(combat, context):
    from services.combat_banishment_return_boss_service import FRAME as RETURN_FRAME
    return (identity(get_turn_state(combat, context['parent_id']).get(FRAME)) == context['parent_frame']
        and identity((combat.grid_data or {}).get(RETURN_FRAME)) == context['return_frame'])


async def owns_defense_request(db, session, combat, state, req):
    incoming = state.get('pending_attack_reaction') or {}
    if incoming.get('pending_reaction_id') == req.pending_reaction_id and req.reaction_type == 'hellish_rebuke':
        from services.legendary_rebuke_counterspell_service import supports as supports_rebuke
        from services.combat_rebuke_absence_service import rebuke_trigger_absent
        defender = await db.get(Character, req.character_id)
        if supports_rebuke(incoming, combat) and defender and not await rebuke_trigger_absent(db, session, defender, incoming):
            return True
    if (incoming.get('pending_reaction_id') == req.pending_reaction_id
            and req.reaction_type in {'shield', 'absorb_elements'} and supports(incoming, combat)):
        from services.combat_incoming_attack_service import incoming_attack_absent
        defender = await db.get(Character, req.character_id)
        return bool(defender and not await incoming_attack_absent(db, session, defender, incoming, combat=combat))
    from services.instant_counterspell_service import windows
    pending = state.get('pending_spell_reaction') or {}
    window = windows(session).get(pending.get('instant_spell_id'))
    if not window or pending.get('pending_reaction_id') != req.pending_reaction_id:
        return False
    parent_kind = window.cast_state.get('parent_kind')
    if parent_kind == 'incoming_rebuke_absorb':
        return window.cast_state['rebuke'].get('parent_kind') == 'legendary_rebuke'
    return parent_kind in {'legendary_hit', 'legendary_rebuke'}


async def resume_saved_boss(db, session, context, resolve):
    """Run a checked defense continuation inside its original paid boss command."""
    from api.combat.schemas import ReactionRequest
    from services.combat_banishment_return_boss_service import finish_boss_return_reaction
    from services.combat_legendary_continuation_service import finish_legendary_reaction

    async def resume_hit(_session_id, _req, _db, _user_id):
        response, _ = await resolve()
        return response

    async def resume_legendary(session_id, req, db, user_id):
        return await finish_legendary_reaction(db, session_id=session_id, req=req,
            user_id=user_id, resolve_reaction=resume_hit, saved_defense=True)

    # The public choice checked its current controller before resuming this paid action.
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        response = await finish_boss_return_reaction(db, session_id=str(session.id),
            req=ReactionRequest(**context['request']), user_id=session.host_user_id or session.user_id,
            resolve_reaction=resume_legendary, saved_defense=True)
        if context.get('parent_kind') == 'legendary_rebuke':
            # Leave projection to the current controller's response, using the canonical receipt.
            response = deepcopy(combat_receipt(session, context['origin']['receipt_key']).response)
    return response, CombatUpdate(**response)


async def continue_cast(db, session, combat, window):
    if window.cast_state.get('parent_kind') == 'legendary_rebuke':
        from services.rebuke_counterspell_service import resolve_cast
    else:
        from services.defense_counterspell_service import resolve_cast
    from services.instant_counterspell_service import matches
    context = window.cast_state
    defender = await db.get(Character, window.caster_id)
    valid = bool(defender and str(defender.session_id) == str(session.id)
        and matches(session, combat, window) and not context.get('closing_combat'))
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        if valid:
            async def resume():
                return await resolve_cast(db, session, combat, window)

            response, event = await resume_saved_boss(db, session, context, resume)
        else:
            response, event = await resolve_cast(db, session, combat, window)
        origin = context['origin']
        remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
            actor_id=window.caster_id, payload=origin['payload'], response=deepcopy(response))
    return response, event
