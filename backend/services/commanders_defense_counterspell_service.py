"""A defensive cast resumes the exact paid Commander's Strike that hit it."""
from contextlib import nullcontext
from copy import deepcopy

from models import Character
from schemas.ws_events import CombatUpdate
from services.combat_command_service import remember_combat_response
from services.combat_commanders_service import FRAME
from services.combat_turn_state_service import get_turn_state
from services.state_revision_service import atomic_combat_batch, COMBAT_BATCH_KEY


def identity(frame):
    if frame is None:
        return None
    result = deepcopy(frame)
    result.pop('receipts', None)
    return result


def supports(incoming, combat, *, stage='before_damage'):
    origin = incoming.get('commanders_origin') or {}
    frame = get_turn_state(combat, origin.get('source_id')).get(FRAME) or {}
    if (stage not in {'before_damage', 'after_damage'} or incoming.get('trigger') != 'incoming_attack'
            or incoming.get('resolution_stage') != stage or len(incoming.get('events', [])) != 1
            or stage == 'before_damage' and (incoming.get('damage_basis') != 'raw_v1' or 'damage_source' in incoming)
            or incoming.get('damage_source') not in {None, 'weapon'}):
        return False
    # Other attacks can be nested inside this frame (for example Riposte).
    # Only the original commanded hit belongs to this adapter.
    if any(key.endswith('_owner_id') or key.startswith(('active_', 'movement_', 'ready_', 'ray_', 'ai_'))
            or key in {'continuation', 'riposte_origin'} for key in incoming):
        return False
    return bool(frame.get('phase') == 'effects' and origin.get('reaction_key')
        and frame.get('reaction_key') == origin['reaction_key']
        and frame.get('source_id') == origin.get('source_id')
        and frame.get('actor_id') == incoming.get('attacker_id')
        and frame.get('target_id') == incoming.get('target_id') and frame.get('target_is_enemy') is False)


def capture_parent(combat, incoming, payload):
    owner = incoming['commanders_origin']['source_id']
    state = get_turn_state(combat, owner)
    return {'parent_kind': 'commanders_hit', 'parent_id': owner,
        'parent_frame': identity(state.get(FRAME)),
        'ai_attack': deepcopy(state.get('ai_attack_continuation')), 'request': deepcopy(payload)}


def parent_matches(combat, window):
    context = window.cast_state
    state = get_turn_state(combat, context['parent_id'])
    return (identity(state.get(FRAME)) == context['parent_frame']
        and state.get('ai_attack_continuation') == context.get('ai_attack'))


async def owns_defense_request(db, session, combat, state, req):
    incoming = state.get('pending_attack_reaction') or {}
    if incoming.get('pending_reaction_id') == req.pending_reaction_id and req.reaction_type == 'hellish_rebuke':
        from services.combat_rebuke_absence_service import rebuke_trigger_absent
        defender = await db.get(Character, req.character_id)
        if supports(incoming, combat, stage='after_damage') and defender and not await rebuke_trigger_absent(db, session, defender, incoming):
            return True
    if (incoming.get('pending_reaction_id') == req.pending_reaction_id
            and req.reaction_type in {'shield', 'absorb_elements'} and supports(incoming, combat)):
        from services.combat_incoming_attack_service import incoming_attack_absent
        defender = await db.get(Character, req.character_id)
        return bool(defender and not await incoming_attack_absent(db, session, defender, incoming, combat=combat))
    from services.enemy_commanders_weapon_absorb_service import KINDS as COMMANDERS_WEAPON_DEFENSES
    from services.instant_counterspell_service import windows
    pending = state.get('pending_spell_reaction') or {}
    window = windows(session).get(pending.get('instant_spell_id'))
    return bool(window and pending.get('pending_reaction_id') == req.pending_reaction_id
        and window.cast_state.get('parent_kind') in {'commanders_hit', 'commanders_rebuke', *COMMANDERS_WEAPON_DEFENSES})


async def continue_cast(db, session, combat, window):
    from api.combat.schemas import ReactionRequest
    from services.combat_commanders_service import finish_commanders_reaction
    if window.cast_state.get('parent_kind') == 'commanders_rebuke':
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
            async def resume_hit(_session_id, _req, _db, _user_id):
                response, _ = await resolve_cast(db, session, combat, window)
                return response
            # The public entry checked the current controller. This callback
            # can only finish the saved hit; it never declares a new attack.
            response = await finish_commanders_reaction(db, session_id=str(session.id),
                req=ReactionRequest(**context['request']), user_id=session.host_user_id or session.user_id,
                resolve_reaction=resume_hit, saved_defense=True)
            if context.get('parent_kind') == 'commanders_rebuke':
                from services.combat_command_service import combat_receipt
                response = deepcopy(combat_receipt(session, context['origin']['receipt_key']).response)
        else:
            response, _ = await resolve_cast(db, session, combat, window)
        origin = context['origin']
        remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
            actor_id=window.caster_id, payload=origin['payload'], response=deepcopy(response))
    return response, CombatUpdate(**response)
