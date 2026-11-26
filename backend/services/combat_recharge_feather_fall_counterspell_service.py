"""Resolve Feather Fall and Counterspell inside the original paid Recharge turn."""
from copy import deepcopy

from fastapi import HTTPException

from models import Character
from schemas.ws_events import CombatUpdate
from services.ai_counterspell_service import identity as ai_receipt_key
from services.combat_banishment_service import is_banished
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_feather_fall_service import (
    begin_combat_feather_fall, cancel_combat_feather_fall_payment, finish_combat_feather_fall,
    prepare_combat_feather_fall, require_combat_feather_fall_payment,
)
from services.combat_move_continuation_service import public_move_state
from services.combat_movement_actor_service import load_movement_actor
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_reaction_spell_timing_service import record_reaction_spell, require_reaction_spell_timing
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.feather_fall_service import FeatherFallError
from services.instant_counterspell_service import advance
from services.move_feather_fall_counterspell_service import (
    begin_paid_window, counter_prompt, finish_window, require_waiting_receipt,
)
from services.spell_component_service import session_component_others

KIND = 'recharge_feather_fall'


def _parent(combat, window):
    from api.combat.schemas import ReactionRequest
    from services.combat_recharge_fall_service import validate_recharge_fall

    cast, pending = window.cast_state, window.pending_snapshot
    origin = cast.get('origin') or {}
    spell = window.stack[0]
    if (combat is None or window.engine != 'defense' or cast.get('parent_kind') != KIND
            or window.combat_id != str(combat.id) or window.turn_token != turn_token(combat)
            or pending.get('reactor_character_id') != window.caster_id
            or origin.get('receipt_key') != f"reaction:{pending.get('pending_reaction_id')}"
            or spell.caster_id != window.caster_id or spell.side != 'party' or spell.spell_name != '羽落术'
            or spell.spell_level != (cast.get('payment') or {}).get('slot_level_number')):
        return None
    try:
        req = ReactionRequest(**origin['payload'])
        if req.character_id != window.caster_id or req.reaction_type != 'feather_fall':
            return None
        fall, frame, event = validate_recharge_fall(combat, req, pending, wait_id=window.pending_spell_id)
    except (HTTPException, KeyError, ValueError):
        return None
    if fall != (cast.get('fall_snapshot') or {}).get('event') or frame['fingerprint'] != cast.get('recharge_stamp'):
        return None
    return req, fall, frame, event


def parent_matches(combat, window):
    return _parent(combat, window) is not None


def _require_ai_receipt(session, frame, wait_id, *, paid=False):
    key = ai_receipt_key(frame['combat_id'], frame['turn_token'])
    row = combat_receipt(session, key)
    expected = combat_command_fingerprint({'combat_id': frame['combat_id'], 'expected_turn_token': frame['turn_token']})
    prompt = (row.response or {}).get('reaction_prompt') if row else None
    marker = 'instant_spell_id' if paid else 'pending_reaction_id'
    if (not row or not row.response or row.combat_id != frame['combat_id']
            or row.actor_character_id != frame['source_id'] or row.fingerprint != expected
            or not row.response.get('pending_damage') or not prompt or prompt.get(marker) != wait_id):
        raise HTTPException(409, '原怪物充能回合的回执或等待已改变，请刷新。')


def require_origin_receipt(session, window, *, combat):
    parent = _parent(combat, window)
    if parent is None:
        raise HTTPException(409, '原充能位移的落差或回合已经改变，请刷新。')
    _, fall, frame, _ = parent
    cast, origin = window.cast_state, window.cast_state['origin']
    require_waiting_receipt(session, window, origin['receipt_key'], window.caster_id,
        origin['payload'], waiting='pending_counterspell')
    _require_ai_receipt(session, frame, window.pending_spell_id, paid=True)
    try:
        payment = require_combat_feather_fall_payment(session, combat, fall['id'], window.caster_id,
            cast['fall_snapshot'], [fall['target_id']], cast['payment'])
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    if payment.get('outcome') is not None:
        raise HTTPException(409, '原羽落术费用已经结算，请刷新。')


async def _target(db, session, fall):
    target = await load_movement_actor(db, session, fall['target_id'])
    if target is None or is_banished(target):
        raise HTTPException(409, '原充能坠落者已经不在战场。')
    return target


async def _finish_paid(db, session, combat, caster, window, parent):
    from services.combat_recharge_fall_service import settle_recharge_fall

    req, fall, frame, event = parent
    cast = window.cast_state
    snapshot, payment = cast['fall_snapshot'], cast['payment']
    target = await _target(db, session, fall)
    try:
        if window.outcome == 'cancelled':
            cancel_combat_feather_fall_payment(session, combat, fall['id'], window.caster_id,
                snapshot, [fall['target_id']], payment)
            effect = {'outcome': 'cancelled', 'feather_fall_descents': [],
                **{key: payment[key] for key in ('slot_level', 'slot_level_number', 'reaction_spent')}}
        else:
            effect = finish_combat_feather_fall(session, combat, caster, snapshot, [fall['target_id']],
                cast_id=fall['id'], target_entities=[target], payment=payment, countered=window.outcome == 'countered')
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    finish_window(db, session, combat, window)
    if window.events or window.choices:
        effect.update(outcome=window.outcome, counterspell_events=deepcopy(window.events))
    result = await settle_recharge_fall(db, session, combat, caster, req, window.pending_snapshot,
        fall, frame, event, effect=effect)
    result.setdefault('reaction_effect', effect)
    return result


async def resolve_recharge_fall(db, session, combat, caster, req, pending):
    from api.combat.ai_turn_special import resume
    from services.combat_recharge_fall_service import (
        save_recharge_fall_wait, settle_recharge_fall, validate_recharge_fall,
    )

    fall, frame, event = validate_recharge_fall(combat, req, pending)
    _require_ai_receipt(session, frame, req.pending_reaction_id)
    caster_id = str(caster.id)
    state = get_turn_state(combat, caster_id)
    if state.get('pending_attack_reaction') != pending:
        raise HTTPException(409, '原充能坠落反应已改变，请刷新。')
    if req.reaction_type == 'decline':
        state.pop('pending_attack_reaction')
        save_turn_state(combat, caster_id, state)
        return await settle_recharge_fall(db, session, combat, caster, req, pending, fall, frame, event)

    target = await _target(db, session, fall)
    require_reaction_spell_timing(combat, caster_id, state)
    try:
        snapshot = prepare_combat_feather_fall(session, combat, fall, [target])
        payment = begin_combat_feather_fall(session, combat, caster, snapshot, [fall['target_id']],
            cast_id=fall['id'], target_entities=[target], component_others=await session_component_others(db, session))
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    state = get_turn_state(combat, caster_id)
    record_reaction_spell(combat, caster_id, state)
    save_turn_state(combat, caster_id, state)
    window = begin_paid_window(session, combat, caster, req, pending, payment, snapshot,
        parent={'parent_kind': KIND, 'recharge_stamp': frame['fingerprint']})
    save_recharge_fall_wait(combat, frame, event, window.pending_spell_id)
    await advance(db, session, combat, window)
    if window.reactor_id:
        result = await resume(db, session, combat)
        result['reaction_effect'] = {**payment, 'outcome': 'pending'}
        return result
    parent = _parent(combat, window)
    if parent is None:
        raise HTTPException(409, '原充能坠落等待已改变，请刷新。')
    return await _finish_paid(db, session, combat, caster, window, parent)


async def continue_cast(db, session, combat, window):
    from api.combat.ai_turn_special import resume
    from services.combat_recharge_fall_service import cancel_recharge_fall
    from services.combat_recharge_receipt_service import refresh_recharge_result, remember_recharge_choice
    from services.combat_recharge_sequence_service import get_recharge_frame

    origin = window.cast_state['origin']
    caster = await db.get(Character, window.caster_id)
    parent = _parent(combat, window)
    if not caster or not parent or window.cast_state.get('closing_combat'):
        cast = window.cast_state
        snapshot = cast['fall_snapshot']
        fall = snapshot['event']
        window.outcome = 'cancelled'
        cancel_combat_feather_fall_payment(session, combat, fall['id'], window.caster_id,
            snapshot, [fall['target_id']], cast['payment'])
        finish_window(db, session, combat, window)
        frame = get_recharge_frame(combat)
        marker = window.pending_snapshot.get('recharge_fall') or {}
        index = marker.get('index')
        if (frame and frame.get('id') == marker.get('id') and frame.get('fingerprint') == cast.get('recharge_stamp')
                and type(index) is int and 0 <= index < len(frame['targets'])
                and frame['targets'][index]['target_id'] == fall['target_id']):
            cancel_recharge_fall(combat, frame, frame['targets'][index], wait_id=window.pending_spell_id)
        row = combat_receipt(session, origin['receipt_key'])
        response = {**deepcopy(row.response if row and row.response else {}),
            'action': 'reaction', 'reaction_type': 'feather_fall', 'reaction_resolved': True,
            'pending_reaction_id': window.pending_snapshot['pending_reaction_id'], 'actor_id': window.caster_id,
            'reaction_prompt': None, 'pending_counterspell': False, 'pending_defense': False,
            'pending_damage': False, 'cancelled': True,
            'narration': '原充能坠落的羽落术已失效，保留已支付的法术位和反应。'}
        remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
            actor_id=window.caster_id, payload=origin['payload'], response=response)
        return response, CombatUpdate(**response)

    req, _, frame, _ = parent
    if window.reactor_id:
        result = await resume(db, session, combat)
        effect = {**window.cast_state['payment'], 'outcome': 'pending'}
    else:
        if window.outcome not in {'resolved', 'countered', 'cancelled'}:
            raise HTTPException(409, '原充能坠落的羽落术尚未完成反制。')
        result = await _finish_paid(db, session, combat, caster, window, parent)
        effect = result.pop('reaction_effect')
    result = await refresh_recharge_result(db, session, combat, frame, result)
    response = {**result, 'reaction_type': 'feather_fall', 'reaction_resolved': True,
        'pending_reaction_id': req.pending_reaction_id, 'reaction_effect': effect,
        'remaining_slots': dict(caster.spell_slots or {}), 'turn_state': public_move_state(get_turn_state(combat, caster.id))}
    return await remember_recharge_choice(db, session, combat, frame, caster.id, req, response), result
