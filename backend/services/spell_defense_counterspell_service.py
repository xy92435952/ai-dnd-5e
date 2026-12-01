"""Counter Shield/Absorb Elements while a paid player spell hit is suspended.

The saved hit and parent cast stay frozen. Only this adapter can restore that
trigger and provide the trusted paid result to the ordinary hit resolver.
"""
from contextlib import nullcontext
from copy import deepcopy
from uuid import uuid4

from models import Character
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from schemas.ws_events import CombatUpdate
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_move_continuation_service import public_move_state
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_reaction_spell_timing_service import record_reaction_spell
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.instant_counterspell_service import advance, matches, project, prompt, record_resolution, save
from services.state_revision_service import atomic_combat_batch, COMBAT_BATCH_KEY

FRAME = 'pending_spell_hit'


def parent_matches(combat, window):
    context = window.cast_state
    if context.get('kind') == 'absorb_elements':
        from services.hazard_absorb_counterspell_service import absorb_elements_payment_matches
        if not absorb_elements_payment_matches(window):
            return False
    if context.get('parent_kind') == 'confusion_hit':
        from services.combat_confusion_shield_service import parent_matches as confusion_matches

        return confusion_matches(combat, window)
    from services.weapon_shield_counterspell_service import WEAPON_SHIELD_PARENTS, parent_matches as weapon_matches
    if context.get('parent_kind') in WEAPON_SHIELD_PARENTS:
        return weapon_matches(combat, window)
    state = get_turn_state(combat, context['parent_id'])
    if context.get('parent_kind') == 'ai':
        return state.get('ai_spell_continuation') == context['parent_pending']
    if context.get('parent_kind') == 'ready_hit':
        from services.ready_spell_defense_counterspell_service import parent_matches as ready_matches
        return ready_matches(combat, window)
    return (state.get(FRAME) == context['parent_frame']
        and state.get('pending_spell') == context['parent_pending'])


def root_pending(combat, window):
    state = get_turn_state(combat, window.caster_id)
    marker = state.get('pending_defense_cast') or {}
    return marker if (marker.get('counterspell_id') == window.pending_spell_id
        and not state.get('pending_attack_reaction') and parent_matches(combat, window)) else None


async def stage(db, session, combat, character, req, incoming, *, parent_id, frame, pending):
    return await stage_parent(db, session, combat, character, req, incoming, parent_context={
        'parent_id': parent_id, 'parent_frame': deepcopy(frame), 'parent_pending': deepcopy(pending)})


async def stage_parent(db, session, combat, character, req, incoming, *, parent_context):
    """Share payment and stack creation; each parent owns its exact continuation."""
    from services.defense_counterspell_service import pay_defense_spell
    from services.metamagic_service import tune_spell
    tune_spell(character, {})
    payment = await pay_defense_spell(db, session, character, req, incoming)
    from services.combat_reaction_service import ABSORB_ELEMENTS_FREE_SOURCES
    free_cast = req.shield_source or getattr(req, 'absorb_elements_source', None) in ABSORB_ELEMENTS_FREE_SOURCES
    saved_request = req.model_dump(exclude={'spell_slot_level'} if free_cast else None)
    identity = str(uuid4())
    window = InstantCounterWindow(engine='spell_defense', combat_id=str(combat.id),
        turn_token=turn_token(combat), caster_id=str(character.id), pending_spell_id=identity,
        pending_snapshot={**deepcopy(incoming), 'pending_reaction_id': req.pending_reaction_id},
        cast_state={'actor_name': character.name, 'kind': req.reaction_type, 'payment': payment,
            'request': saved_request, **deepcopy(parent_context),
            'origin': {'receipt_key': f'reaction:{req.pending_reaction_id}',
                'payload': reaction_command_payload(req)}},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=str(character.id), side='party',
            spell_name='护盾术' if req.reaction_type == 'shield' else '吸收元素',
            spell_level=payment['slot_level'], metamagic=payment.get('metamagic'))])
    state = get_turn_state(combat, character.id)
    record_reaction_spell(combat, character.id, state)
    state.pop('pending_attack_reaction', None)
    state['pending_defense_cast'] = {'counterspell_id': identity}
    save_turn_state(combat, character.id, state)
    save(session, window)
    await advance(db, session, combat, window)
    return await continue_cast(db, session, combat, window)


def remember_parent(session, window, response):
    context = window.cast_state
    origin = context['parent_frame']['cast_state']['origin']
    remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
        actor_id=context['parent_id'], payload=origin['payload'], response=response)


async def continue_cast(db, session, combat, window):
    if window.cast_state.get('parent_kind') == 'confusion_hit':
        from services.combat_confusion_shield_service import continue_cast as continue_confusion

        return await continue_confusion(db, session, combat, window)
    from services.weapon_shield_counterspell_service import WEAPON_SHIELD_PARENTS, continue_cast as continue_weapon
    if window.cast_state.get('parent_kind') in WEAPON_SHIELD_PARENTS:
        return await continue_weapon(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'ready_hit':
        from services.ready_spell_defense_counterspell_service import continue_cast as continue_ready_defense
        return await continue_ready_defense(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'ai':
        from services.ai_spell_defense_counterspell_service import continue_cast as continue_ai_defense
        return await continue_ai_defense(db, session, combat, window)
    context = window.cast_state
    defender = await db.get(Character, window.caster_id)
    caster = await db.get(Character, context['parent_id'])
    owned = defender is not None and str(defender.session_id) == str(session.id)
    parent_owned = caster is not None and str(caster.session_id) == str(session.id)
    valid = owned and parent_owned and matches(session, combat, window) and not context.get('closing_combat')
    origin = context['origin']
    parent_origin = context['parent_frame']['cast_state']['origin']
    from services.combat_wild_magic_ready_service import ai_ready_wild_turn
    delegated_ready = ai_ready_wild_turn(parent_origin)
    payment = context['payment']
    effect = {'hit_blocked': False, **{key: value for key, value in payment.items() if key != 'absorption'}}
    if window.reactor_id:
        from services.combat_confirmed_spell_response_service import build_waiting_spell_response
        actor = await db.get(Character, window.reactor_id)
        reaction = await project(db, session, combat, actor, prompt(window, actor))
        parent_response, event = build_waiting_spell_response(session=session, combat=combat,
            caster=caster, pending=context['parent_pending'], prompt=reaction)
        text = f"{context['actor_name']}已施放{'护盾术' if context['kind'] == 'shield' else '吸收元素'}，等待反制；原法术保留已付资源与原骰。"
        parent_response.update(pending_counterspell=True, pending_defense=False, narration=text)
        event.narration = text
        remember_parent(session, window, parent_response)
        response = {**parent_response, 'reaction_prompt': reaction, 'reaction_resolved': False}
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
        if valid:
            from api.combat.schemas import ReactionRequest
            from services.combat_spell_hit_reaction_service import resolve_spell_hit
            state = get_turn_state(combat, window.caster_id)
            state['pending_attack_reaction'] = deepcopy(window.pending_snapshot)
            save_turn_state(combat, window.caster_id, state)
            # Suppress the leaf command's commit/broadcast. The enclosing choice
            # persists the counter costs, parent result and all receipts together.
            with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
                response = await resolve_spell_hit(db, session=session, combat=combat, character=defender,
                    req=ReactionRequest(**context['request']), paid_defense={
                        'effect': effect, 'payment': payment, 'resolved': window.outcome == 'resolved'})
            effect = response['reaction_effect']
            parent_response = deepcopy(combat_receipt(session, parent_origin['receipt_key']).response)
        else:
            # Clear only the exact old parent. Replacement commands/targets must
            # survive a stale child window, and no saved hit is applied on close.
            if parent_matches(combat, window):
                state = get_turn_state(combat, context['parent_id'])
                state.pop(FRAME, None)
                state.pop('pending_spell', None)
                save_turn_state(combat, context['parent_id'], state)
            parent_response = {'combat_id': window.combat_id, 'cancelled': True, 'damage': 0,
                'pending_save': False, 'pending_defense': False, 'reaction_prompt': None,
                'pending_spell_id': context['parent_pending']['pending_spell_id'],
                'remaining_slots': dict(caster.spell_slots or {}) if parent_owned else {},
                'turn_state': public_move_state(get_turn_state(combat, context['parent_id'])),
                'narration': '原法术或防御等待已失效，不再造成伤害；保留已付动作、反应与法术位。',
                'combat_over': bool(context.get('closing_combat') or not session.combat_active)}
            if delegated_ready and parent_owned and parent_response['combat_over']:
                from services.combat_wild_magic_ready_service import close_ready_wild_hold, settle_ai_ready_wild
                from services.combat_ready_spell_concentration_service import build_ready_spell_actor_state
                ready_parent = context['parent_pending']['wild_magic_parent']['pending']['wild_magic_ready_parent']
                updates = await close_ready_wild_hold(db, session, combat, caster, ready_parent)
                actor_state = build_ready_spell_actor_state(caster)
                parent_response.update(ready_action=None, concentration_ended=True,
                    concentration_effect_updates=updates, actor_state=actor_state, caster_state=actor_state,
                    turn_state=public_move_state(get_turn_state(combat, caster.id)))
                parent_response, _ = await settle_ai_ready_wild(db, session=session, combat=combat,
                    caster=caster, origin=parent_origin, response=parent_response, event=None, closing=True)
            response = {**parent_response, 'reaction_resolved': True}
        parent_response['pending_counterspell'] = False
        remember_parent(session, window, parent_response)
        response['pending_counterspell'] = False
        event = CombatUpdate(**{**parent_response, 'actor_id': context['parent_id'],
            'actor_name': context['parent_frame']['caster_name']})
    response.update(reaction_type=context['kind'], pending_reaction_id=window.pending_snapshot['pending_reaction_id'],
        reaction_effect=effect, remaining_slots=dict(defender.spell_slots or {}) if owned else {},
        class_resources=dict(defender.class_resources or {}) if owned else {},
        caster_turn_state=parent_response.get('turn_state'), _caster_turn_state_owner_id=context['parent_id'],
        turn_state=public_move_state(get_turn_state(combat, window.caster_id)), _turn_state_owner_id=window.caster_id)
    remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
        actor_id=window.caster_id, payload=origin['payload'], response=response,
        follow_spell_receipt=parent_origin['receipt_key'])
    if delegated_ready:
        from services.instant_counterspell_service import replay_following_spell
        response = await replay_following_spell(db, session, combat_receipt(session, origin['receipt_key']), response)
    return response, event
