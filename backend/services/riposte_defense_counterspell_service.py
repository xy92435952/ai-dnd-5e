"""A countered defense remains inside the original miss and its paid Riposte."""
from contextlib import nullcontext
from copy import deepcopy

from models import Character
from schemas.ws_events import CombatUpdate
from services.combat_active_miss_service import FRAME as MISS
from services.combat_riposte_protection_service import FRAME as RIPOSTE
from services.combat_command_service import remember_combat_response
from services.combat_turn_state_service import get_turn_state
from services.state_revision_service import atomic_combat_batch, COMBAT_BATCH_KEY


def identity(frame):
    if frame is None:
        return None
    result = deepcopy(frame)
    result.pop('receipts', None)
    return result


def supports(incoming, combat, *, stage='before_damage'):
    owner = incoming.get('active_miss_owner_id')
    origin = incoming.get('riposte_origin') or {}
    miss = get_turn_state(combat, owner).get(MISS) or {}
    riposte = get_turn_state(combat, incoming.get('attacker_id')).get(RIPOSTE)
    if (stage not in {'before_damage', 'after_damage'} or incoming.get('trigger') != 'incoming_attack'
            or incoming.get('resolution_stage') != stage or len(incoming.get('events', [])) != 1
            or stage == 'before_damage' and (incoming.get('damage_basis') != 'raw_v1' or 'damage_source' in incoming)
            or incoming.get('damage_source') not in {None, 'weapon'}):
        return False
    if any((key.endswith('_owner_id') and key != 'active_miss_owner_id')
            or key.startswith(('movement_', 'ready_', 'ray_', 'ai_'))
            or key in {'continuation', 'commanders_origin'} for key in incoming):
        return False
    return bool(owner and owner == incoming.get('target_id')
        and origin.get('actor_id') == incoming.get('attacker_id')
        and origin.get('target_id') == owner and origin.get('key')
        and (miss.get('pending') or {}).get('target_id') == incoming.get('attacker_id')
        and (miss.get('pending') or {}).get('hit') is False
        and any(row.get('key') == origin['key'] and row.get('actor_id') == origin['actor_id']
            for row in miss.get('receipts', []))
        and (not riposte or riposte.get('phase') == 'effects' and riposte.get('target_id') == owner
            and f"reaction:{riposte['request']['pending_reaction_id']}" == origin['key']))


def capture_parent(combat, incoming, payload):
    owner, attacker = incoming['active_miss_owner_id'], incoming['attacker_id']
    return {'parent_kind': 'riposte_hit', 'parent_id': owner, 'riposte_actor_id': attacker,
        'parent_frame': identity(get_turn_state(combat, owner).get(MISS)),
        'riposte_frame': identity(get_turn_state(combat, attacker).get(RIPOSTE)), 'request': deepcopy(payload)}


def parent_matches(combat, window):
    context = window.cast_state
    return (identity(get_turn_state(combat, context['parent_id']).get(MISS)) == context['parent_frame']
        and identity(get_turn_state(combat, context['riposte_actor_id']).get(RIPOSTE)) == context['riposte_frame'])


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
    from services.enemy_riposte_weapon_absorb_service import KINDS as RIPOSTE_WEAPON_DEFENSES
    from services.instant_counterspell_service import windows
    pending = state.get('pending_spell_reaction') or {}
    window = windows(session).get(pending.get('instant_spell_id'))
    return bool(window and pending.get('pending_reaction_id') == req.pending_reaction_id
        and window.cast_state.get('parent_kind') in {'riposte_hit', 'riposte_rebuke', *RIPOSTE_WEAPON_DEFENSES})


async def continue_cast(db, session, combat, window):
    from api.combat.schemas import ReactionRequest
    from services.combat_active_miss_service import finish_active_miss
    from services.combat_riposte_protection_service import _finish_riposte_protection
    if window.cast_state.get('parent_kind') == 'riposte_rebuke':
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
            async def resume_riposte(session_id, req, db, user_id):
                return await _finish_riposte_protection(session_id, req, db, user_id,
                    resolve_reaction=resume_hit, saved_defense=True)
            # Public entry owns authorization; only the exact saved hit may
            # resume inside these parents, without declaring any new attack.
            response = await finish_active_miss(db, session_id=str(session.id),
                req=ReactionRequest(**context['request']), user_id=session.host_user_id or session.user_id,
                resolve_reaction=resume_riposte, saved_defense=True)
            if context.get('parent_kind') == 'riposte_rebuke':
                from services.combat_command_service import combat_receipt
                response = deepcopy(combat_receipt(session, context['origin']['receipt_key']).response)
        else:
            response, _ = await resolve_cast(db, session, combat, window)
        origin = context['origin']
        remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
            actor_id=window.caster_id, payload=origin['payload'], response=deepcopy(response))
    return response, CombatUpdate(**response)
