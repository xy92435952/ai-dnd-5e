"""Keep a paid enemy AI subattack behind its returned target's Rebuke cast."""
from contextlib import nullcontext
from copy import deepcopy

from fastapi import HTTPException

from schemas.ws_events import CombatUpdate
from services.combat_banishment_return_ai_service import identity, update_ai_return_receipt, ai_return_fields
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.state_revision_service import COMBAT_BATCH_KEY, atomic_combat_batch


def parent_snapshot(combat, incoming):
    actor_id = incoming.get('attacker_id')
    state = get_turn_state(combat, actor_id)
    frame = state.get('ai_attack_continuation') or {}
    token = turn_token(combat)
    if (incoming.get('trigger') != 'incoming_attack' or incoming.get('resolution_stage') != 'after_damage'
            or incoming.get('damage_source') not in {None, 'weapon'}
            or incoming.get('ai_return_key') != identity(str(combat.id), token)
            or state.get('ai_start_token') != token or not frame.get('return_summary')
            or frame.get('target_id') != incoming.get('target_id')
            or frame.get('attacks_completed', 0) < 1
            or any(key.endswith('_owner_id') or key.startswith(('movement_', 'ready_', 'ray_', 'active_'))
                or key in {'riposte_origin', 'commanders_origin'} for key in incoming)):
        return None
    return _attack_snapshot(actor_id, token, state)


def _attack_snapshot(actor_id, token, state):
    return {'actor_id': actor_id, 'token': token, 'attacks_made': state.get('attacks_made'),
        'continuation': deepcopy(state.get('ai_attack_continuation') or {})}


def supports(incoming, combat):
    return parent_snapshot(combat, incoming) is not None


def owns(incoming):
    # A damaged bound parent must fail validation, never fall through to the
    # legacy immediate-Rebuke path and silently skip Counterspell.
    return bool(incoming.get('ai_return_key') and incoming.get('trigger') == 'incoming_attack'
        and incoming.get('resolution_stage') == 'after_damage'
        and incoming.get('damage_source') in {None, 'weapon'})


def receipt_identity(record):
    if not record or not record.response or not record.response.get('ai_return'):
        return None
    return {'combat_id': record.combat_id, 'actor_id': record.actor_character_id,
        'fingerprint': record.fingerprint, 'attack_result': deepcopy(record.response.get('attack_result')),
        'damage': record.response.get('damage'), 'target_id': record.response.get('target_id')}


def capture_parent(session, combat, incoming):
    parent = parent_snapshot(combat, incoming)
    record = combat_receipt(session, incoming['ai_return_key'])
    saved = receipt_identity(record)
    if (not parent or not saved or saved['combat_id'] != str(combat.id)
            or saved['actor_id'] != parent['actor_id']
            or (record.response.get('reaction_prompt') or {}).get('pending_reaction_id') != incoming['pending_reaction_id']):
        raise HTTPException(409, '原AI攻击与返场回执已改变，请刷新。')
    return {'parent_kind': 'ai_return_rebuke', 'ai_parent': parent,
        'ai_receipt': {'key': incoming['ai_return_key'], 'identity': saved}}


def parent_matches(combat, window):
    return parent_snapshot(combat, window.pending_snapshot) == window.cast_state['ai_parent']


def parent_context_matches(combat, context):
    original = context['ai_parent']
    actor_id = original['actor_id']
    token = turn_token(combat)
    state = get_turn_state(combat, actor_id)
    return state.get('ai_start_token') == token and _attack_snapshot(actor_id, token, state) == original


def receipt_matches(session, window):
    return receipt_context_matches(session, window.cast_state)


def receipt_context_matches(session, context):
    original = context['ai_receipt']
    return receipt_identity(combat_receipt(session, original['key'])) == original['identity']


async def resume_saved_ai(db, session, combat, context, caster_id, resolve, *, bound, closing=False):
    """Publish the latest reaction prompt or resume the same paid AI turn."""
    from services.combat_banishment_return_ai_service import check_ai_outcome
    from services.combat_turn_start_hazard_service import turn_start_wait_fields

    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        response, _ = await resolve()
        if bound:
            waiting = bool(response.get('reaction_prompt'))
            over, outcome = (False, None) if waiting or closing else await check_ai_outcome(db, session, combat)
            if closing:
                state = get_turn_state(combat, context['ai_parent']['actor_id'])
                state.pop('ai_attack_continuation', None)
                save_turn_state(combat, context['ai_parent']['actor_id'], state)
            parent = deepcopy(combat_receipt(session, context['ai_receipt']['key']).response)
            parent.update(turn_start_wait_fields(response.get('reaction_prompt')))
            parent.update(pending_counterspell=bool(response.get('pending_counterspell')),
                pending_after_damage=waiting, pending_save=waiting,
                pending_defense=bool(response.get('pending_defense')), combat_over=over, outcome=outcome)
            parent = await update_ai_return_receipt(db, session=session, combat=combat,
                actor_id=context['ai_parent']['actor_id'], token=context['ai_parent']['token'], result=parent, cancelled=closing)
            response.update(ai_return_fields(parent), combat_over=over, outcome=outcome,
                banishment_return=deepcopy(parent['banishment_return']))
        origin = context['origin']
        remember_combat_response(session, key=origin['receipt_key'], combat_id=str(combat.id),
            actor_id=caster_id, payload=origin['payload'], response=response)
    return response, CombatUpdate(**response)


async def continue_cast(db, session, combat, window):
    from services.instant_counterspell_service import matches
    from services.rebuke_counterspell_service import resolve_cast

    async def resolve():
        return await resolve_cast(db, session, combat, window)

    return await resume_saved_ai(db, session, combat, window.cast_state, window.caster_id, resolve,
        bound=matches(session, combat, window), closing=bool(window.cast_state.get('closing_combat')))
