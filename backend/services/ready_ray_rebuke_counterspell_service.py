"""A released Ready injury retains its spell and every enclosing movement."""
from contextlib import nullcontext
from copy import deepcopy

from fastapi import HTTPException
from models import Character
from schemas.ws_events import CombatUpdate
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_movement_frame_service import movement_frame
from services.state_revision_service import atomic_combat_batch, COMBAT_BATCH_KEY


def movement_context(combat, origin, frame):
    from services.movement_rebuke_parent_service import snapshot
    ready = frame.get('ready_action') or {}
    owner = str(ready.get('_movement_owner_id') or origin['target_id'])
    depth = ready.get('_movement_depth', 0)
    parent = movement_frame(combat, owner, depth) or {}
    entries = parent.get('ready_actions') or []
    if (origin.get('movement_owner_id') != owner or frame.get('target_id') != origin['target_id']
            or parent.get('phase') != 'ready' or not entries
            or entries[-1].get('actor_id') != origin['caster_id']
            or entries[-1].get('target_id') != origin['target_id']
            or not entries[-1].get('awaiting_damage') or not entries[-1].get('pending_after_damage')):
        raise HTTPException(409, '地狱斥责所属准备法术或移动已经改变，请刷新。')
    return {'movement_owner_id': owner, 'movement_depth': depth,
        'movement_chain': snapshot(combat, owner, depth)}


async def owns_request(db, session, combat, state, req):
    from services.ray_rebuke_counterspell_service import supports, ORIGIN
    incoming = state.get('pending_attack_reaction') or {}
    if (incoming.get('pending_reaction_id') == req.pending_reaction_id
            and req.reaction_type == 'hellish_rebuke'
            and (incoming.get(ORIGIN) or {}).get('family') in {'ready', 'ready_damage', 'single_ready', 'single_ready_ai', 'area_ready', 'area_ready_ai'}
            and supports(incoming, combat)):
        from services.combat_rebuke_absence_service import rebuke_trigger_absent
        caster = await db.get(Character, req.character_id)
        return bool(caster and not await rebuke_trigger_absent(db, session, caster, incoming))
    from services.instant_counterspell_service import windows
    pending = state.get('pending_spell_reaction') or {}
    window = windows(session).get(pending.get('instant_spell_id'))
    return bool(window and pending.get('pending_reaction_id') == req.pending_reaction_id
        and window.cast_state.get('parent_kind') == 'ray_rebuke' and window.cast_state.get('movement_owner_id'))


async def continue_cast(db, session, combat, window):
    from api.combat.schemas import ReactionRequest
    from services.combat_move_continuation_service import finish_movement_reaction
    from services.instant_counterspell_service import matches
    from services.ray_rebuke_counterspell_service import resume_ray
    from services.rebuke_counterspell_service import resolve_cast
    context = window.cast_state
    valid = matches(session, combat, window) and not context.get('closing_combat')
    finish_absent = not valid and await can_finish_absent_move(db, session, combat, window)
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        if valid or finish_absent:
            async def resume_saved_ready(_session_id, _request, _db, _user_id):
                if not window.reactor_id:
                    return await resume_ray(db, session, combat, window)
                response, _ = await resolve_cast(db, session, combat, window)
                return response
            await finish_movement_reaction(db, session_id=str(session.id),
                req=ReactionRequest(**context['request']), user_id=session.host_user_id or session.user_id,
                resolve_reaction=resume_saved_ready, saved_defense_owner=context['movement_owner_id'])
            response = deepcopy(combat_receipt(session, context['origin']['receipt_key']).response)
            response['pending_counterspell'] = bool(window.reactor_id)
            if window.reactor_id:
                response['pending_after_damage'] = True
        else:
            response, _ = await resolve_cast(db, session, combat, window)
        origin = context['origin']
        remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
            actor_id=window.caster_id, payload=origin['payload'], response=response)
    return response, CombatUpdate(**response)


async def can_finish_absent_move(db, session, combat, window):
    """Cancel an absent mover's exact old root without accepting a new cast.

    Banishment removes a position legitimately. Every execution field and the
    cast marker must still match; only verified absent actors' missing positions
    may differ. resolve_cast keeps its strict validation and cancels the Rebuke.
    """
    from services.combat_banishment_service import is_banished
    from services.combat_death_save_service import turn_token
    from services.combat_movement_actor_service import load_movement_actor
    from services.combat_turn_state_service import get_turn_state
    from services.ray_rebuke_counterspell_service import snapshot
    context = window.cast_state
    marker = get_turn_state(combat, window.caster_id).get('pending_defense_cast') or {}
    if (window.reactor_id or context.get('closing_combat') or not session.combat_active
            or window.combat_id != str(combat.id) or window.turn_token != turn_token(combat)
            or marker.get('counterspell_id') != window.pending_spell_id):
        return False
    try:
        current = deepcopy(snapshot(combat, context['ray_origin']))
    except HTTPException:
        return False
    saved = context['ray_parent']
    frames = current['movement']['movement_chain']['frames']
    old_frames = saved['movement']['movement_chain']['frames']
    if len(frames) != len(old_frames):
        return False
    absent = False
    for frame, old in zip(frames, old_frames):
        if frame['position'] != old['position']:
            if (frame['owner_id'] != old['owner_id'] or frame['position'] is not None
                    or not is_banished(await load_movement_actor(db, session, frame['owner_id']))):
                return False
            frame['position'] = deepcopy(old['position'])
            absent = True
    return absent and current == saved
