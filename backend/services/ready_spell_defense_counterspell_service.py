"""A defensive cast during Ready release owns both saved spell and movement."""
from copy import deepcopy
from contextlib import nullcontext

from models import Character
from schemas.ws_events import CombatUpdate
from services.combat_command_service import remember_combat_response
from services.combat_move_continuation_service import public_move_state
from services.combat_movement_frame_service import movement_frame
from services.combat_ready_spell_hit_service import FRAME
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.instant_counterspell_service import matches, project, prompt, record_resolution, save, windows


def movement_identity(frame):
    if frame is None:
        return None
    result = deepcopy(frame)
    # Receipt bookkeeping and public actor projections change while waiting;
    # neither can authorize a different route, trigger, release or original roll.
    for key in ('child_receipts', 'protection_receipts', 'bound_parent_receipts', 'prompt'):
        result.pop(key, None)
    for ready in result.get('ready_actions', []):
        ready.pop('turn_state', None)
    return result


def parent_matches(combat, window):
    context = window.cast_state
    return (get_turn_state(combat, context['parent_id']).get(FRAME) == context['parent_frame']
        and movement_identity(movement_frame(combat, context['movement_owner_id'], context['movement_depth']))
            == context['movement_parent'])


async def owns_defense_request(db, session, combat, state, req):
    incoming = state.get('pending_attack_reaction') or {}
    if (incoming.get('ready_spell_hit_owner_id') and incoming.get('pending_reaction_id') == req.pending_reaction_id
            and req.reaction_type in {'shield', 'absorb_elements'}):
        from services.combat_spell_hit_absence_service import cancelled_saved_spell_defense
        defender = await db.get(Character, req.character_id)
        return bool(defender and not await cancelled_saved_spell_defense(db, session, combat, defender, incoming, req))
    pending = state.get('pending_spell_reaction') or {}
    window = windows(session).get(pending.get('instant_spell_id'))
    return bool(window and pending.get('pending_reaction_id') == req.pending_reaction_id
        and window.cast_state.get('parent_kind') == 'ready_hit')


async def continue_cast(db, session, combat, window):
    from services.state_revision_service import atomic_combat_batch, COMBAT_BATCH_KEY
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        return await _continue_cast(db, session, combat, window)


async def _continue_cast(db, session, combat, window):
    from api.combat.schemas import ReactionRequest
    from services.combat_move_continuation_service import finish_movement_reaction
    context = window.cast_state
    defender = await db.get(Character, window.caster_id)
    owned = defender is not None and str(defender.session_id) == str(session.id)
    same_parent = parent_matches(combat, window)
    valid = owned and matches(session, combat, window) and not context.get('closing_combat')
    payment, origin = context['payment'], context['origin']
    effect = {'hit_blocked': False, **{k: v for k, v in payment.items() if k != 'absorption'}}
    waiting = bool(window.reactor_id)
    reaction = None
    if waiting:
        actor = await db.get(Character, window.reactor_id)
        reaction = await project(db, session, combat, actor, prompt(window, actor))
    else:
        save(session, window, remove=True)
        if not valid:
            window.outcome = 'cancelled'
        record_resolution(db, session, window)
        state = get_turn_state(combat, window.caster_id)
        if (state.get('pending_defense_cast') or {}).get('counterspell_id') == window.pending_spell_id:
            state.pop('pending_defense_cast', None)
            save_turn_state(combat, window.caster_id, state)
        effect.update(counterspelled=window.outcome == 'countered', cancelled=window.outcome == 'cancelled',
            counterspell_events=deepcopy(window.events))
    response = {'action': 'spell', 'reaction_type': context['kind'], 'reaction_resolved': not waiting,
        'pending_reaction_id': window.pending_snapshot['pending_reaction_id'],
        'reaction_effect': effect, 'pending_counterspell': waiting, 'pending_defense': False,
        'pending_save': waiting, 'reaction_prompt': reaction, 'damage': 0,
        'narration': ('防御法术已支付，等待反制；原准备法术与移动保持暂停。' if waiting else
            '原准备法术或移动已变化，结束旧防御等待并保留已付资源。'),
        'combat_over': bool(context.get('closing_combat') or not session.combat_active), 'outcome': None}
    if valid:
        request = ReactionRequest(**context['request'])
        if not waiting:
            # The movement continuation must see the authenticated Ready child
            # before it selects the enclosing movement scope.
            state = get_turn_state(combat, window.caster_id)
            state['pending_attack_reaction'] = deepcopy(window.pending_snapshot)
            save_turn_state(combat, window.caster_id, state)

        async def resume_saved_defense(_session_id, _request, _db, _user_id):
            if waiting:
                return deepcopy(response)
            from services.combat_ready_spell_hit_service import resolve_ready_spell_hit
            return await resolve_ready_spell_hit(db, session=session, combat=combat, character=defender,
                req=request, paid_defense={'effect': effect, 'payment': payment, 'resolved': window.outcome == 'resolved'})
        # Only the exact already-authorized saved move can be continued. The
        # internal callback does not execute an external request or reauthorize
        # a new defense on behalf of its former controller. Public responses are
        # projected again by the actual command's current-user boundary.
        response = await finish_movement_reaction(db, session_id=str(session.id), req=request,
            user_id=session.host_user_id or session.user_id, resolve_reaction=resume_saved_defense,
            saved_defense_owner=context['movement_owner_id'])
        effect = response['reaction_effect']
        response['pending_counterspell'] = waiting or bool(response.get('pending_counterspell'))
    elif same_parent:
        state = get_turn_state(combat, context['parent_id'])
        state.pop(FRAME, None)
        save_turn_state(combat, context['parent_id'], state)
    response.update(reaction_type=context['kind'], pending_reaction_id=window.pending_snapshot['pending_reaction_id'],
        reaction_effect=effect, remaining_slots=dict(defender.spell_slots or {}) if owned else {},
        class_resources=dict(defender.class_resources or {}) if owned else {},
        turn_state=public_move_state(get_turn_state(combat, window.caster_id)))
    remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
        actor_id=window.caster_id, payload=origin['payload'], response=response)
    return response, CombatUpdate(**response)
