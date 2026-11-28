"""Continue the paid Arcane Charge fall while Feather Fall is countered."""
from contextlib import nullcontext
from copy import deepcopy

from fastapi import HTTPException

from models import Character
from schemas.ws_events import CombatUpdate
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_feather_fall_service import (
    begin_combat_feather_fall, cancel_combat_feather_fall_payment, feather_fall_payment_summary, finish_combat_feather_fall,
    prepare_combat_feather_fall, require_combat_feather_fall_payment,
)
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_reaction_spell_timing_service import record_reaction_spell, require_reaction_spell_timing
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.feather_fall_service import FeatherFallError
from services.hazard_absorb_counterspell_service import refresh_waiting_receipts
from services.instant_counterspell_service import advance
from services.move_feather_fall_counterspell_service import (
    begin_paid_window, counter_prompt, finish_window, require_waiting_receipt,
)
from services.spell_component_service import session_component_others
from services.state_revision_service import COMBAT_BATCH_KEY, atomic_combat_batch, commit_revisioned

KIND = 'arcane_charge_feather_fall'


def _feature_stamp(frame):
    return combat_command_fingerprint({'key': frame['feature_key'], 'command': frame['feature_request']})


def _parent(combat, window):
    from api.combat.schemas import ReactionRequest
    from services.arcane_charge_fall_service import validate_charge_fall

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
        fall, frame = validate_charge_fall(combat, req, pending, wait_id=window.pending_spell_id)
        stamp = _feature_stamp(frame)
    except (HTTPException, KeyError, ValueError):
        return None
    if fall != (cast.get('fall_snapshot') or {}).get('event') or stamp != cast.get('feature_stamp'):
        return None
    return req, fall, frame


def parent_matches(combat, window):
    return _parent(combat, window) is not None


def require_origin_receipt(session, window, *, combat):
    from services.arcane_charge_fall_service import require_charge_fall_parent

    parent = _parent(combat, window)
    if parent is None:
        raise HTTPException(409, '原奥能冲锋的坠落位置或命令已经改变，请刷新。')
    _, fall, frame = parent
    cast = window.cast_state
    origin = cast['origin']
    require_waiting_receipt(session, window, origin['receipt_key'], window.caster_id,
        origin['payload'], waiting='pending_counterspell')
    require_charge_fall_parent(session, combat, frame, wait_id=window.pending_spell_id)
    try:
        payment = require_combat_feather_fall_payment(session, combat, fall['id'], window.caster_id,
            cast['fall_snapshot'], [fall['target_id']], cast['payment'])
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    if payment.get('outcome') is not None:
        raise HTTPException(409, '原奥能冲锋的羽落术已经结算，请刷新。')


async def _finish_paid(db, session, combat, caster, window, parent):
    from services.arcane_charge_fall_service import settle_charge_fall

    req, fall, frame = parent
    cast = window.cast_state
    target = await db.get(Character, fall['target_id'])
    snapshot, payment = cast['fall_snapshot'], cast['payment']
    try:
        if window.outcome == 'cancelled':
            cancel_combat_feather_fall_payment(session, combat, fall['id'], window.caster_id,
                snapshot, [fall['target_id']], payment)
            effect = {'outcome': 'cancelled', 'feather_fall_descents': [],
                **feather_fall_payment_summary(payment)}
        else:
            effect = finish_combat_feather_fall(session, combat, caster, snapshot, [fall['target_id']],
                cast_id=fall['id'], target_entities=[target], payment=payment, countered=window.outcome == 'countered')
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    finish_window(db, session, combat, window)
    if window.events or window.choices:
        effect.update(outcome=window.outcome, counterspell_events=deepcopy(window.events))
    return await settle_charge_fall(db, session, combat, caster, req, window.pending_snapshot, fall, frame, effect=effect)


async def _resolve(db, session, combat, caster, req, pending):
    from services.arcane_charge_fall_service import (
        require_charge_fall_parent, save_charge_fall_wait, settle_charge_fall, validate_charge_fall, waiting_charge_cast,
    )
    fall, frame = validate_charge_fall(combat, req, pending)
    require_charge_fall_parent(session, combat, frame, wait_id=req.pending_reaction_id)
    caster_id = str(caster.id)
    state = get_turn_state(combat, caster_id)
    if state.get('pending_attack_reaction') != pending:
        raise HTTPException(409, '原奥能冲锋的羽落术反应已改变，请刷新。')
    if req.reaction_type == 'decline':
        state.pop('pending_attack_reaction')
        save_turn_state(combat, caster_id, state)
        return await settle_charge_fall(db, session, combat, caster, req, pending, fall, frame)

    target = await db.get(Character, fall['target_id'])
    require_reaction_spell_timing(combat, caster_id, state)
    try:
        snapshot = prepare_combat_feather_fall(session, combat, fall, [target])
        payment = begin_combat_feather_fall(session, combat, caster, snapshot, [fall['target_id']],
            cast_id=fall['id'], target_entities=[target],
            component_others=await session_component_others(db, session), metamagic=getattr(req, 'metamagic', None),
            feather_fall_source=getattr(req, 'feather_fall_source', None),
            spell_slot_level=getattr(req, 'spell_slot_level', None))
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    state = get_turn_state(combat, caster_id)
    record_reaction_spell(combat, caster_id, state)
    save_turn_state(combat, caster_id, state)
    window = begin_paid_window(session, combat, caster, req, pending, payment, snapshot,
        parent={'parent_kind': KIND, 'feature_stamp': _feature_stamp(frame)})
    save_charge_fall_wait(combat, fall['target_id'], window.pending_spell_id)
    await advance(db, session, combat, window)
    if not window.reactor_id:
        parent = _parent(combat, window)
        if parent is None:
            raise HTTPException(409, '原奥能冲锋的坠落等待已改变。')
        return await _finish_paid(db, session, combat, caster, window, parent)

    return await waiting_charge_cast(db, session, combat, caster, req, frame,
        prompt=await counter_prompt(db, session, combat, window))


async def resolve_charge_fall(db, session, combat, caster, req, pending):
    from api.combat._shared import _broadcast_combat

    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        response = await _resolve(db, session, combat, caster, req, pending)
    over = bool(response.get('combat_over'))
    await commit_revisioned(db, session, session_changed=over, combat_changed=True)
    if over and not db.sync_session.info.get(COMBAT_BATCH_KEY):
        from api.combat._shared import _release_turn_advance_lock
        _release_turn_advance_lock(str(session.id))
    await _broadcast_combat(session, None if over else combat, CombatUpdate(**response), db=db)
    return response


async def continue_cast(db, session, combat, window):
    origin = window.cast_state['origin']
    caster = await db.get(Character, window.caster_id)
    parent = _parent(combat, window)
    closing = bool(window.cast_state.get('closing_combat') or not session.combat_active)
    if not caster or not parent or closing:
        cast = window.cast_state
        snapshot = cast['fall_snapshot']
        fall = snapshot['event']
        window.outcome = 'cancelled'
        cancel_combat_feather_fall_payment(session, combat, fall['id'], window.caster_id,
            snapshot, [fall['target_id']], cast['payment'])
        finish_window(db, session, combat, window)
        from services.arcane_charge_fall_service import cancel_charge_fall, charge_fall_frame
        frame = charge_fall_frame(combat, fall['target_id'])
        if frame and frame.get('event') == fall and _feature_stamp(frame) == cast.get('feature_stamp'):
            await cancel_charge_fall(db, session, combat, frame, prompt_id=window.pending_spell_id,
                closing_combat=closing)
        row = combat_receipt(session, origin['receipt_key'])
        response = {**deepcopy(row.response if row and row.response else {}),
            'reaction_prompt': None, 'pending_counterspell': False, 'pending_defense': False,
            'pending_damage': False, 'cancelled': True,
            'narration': '原奥能冲锋的羽落术已失效，保留已支付的法术位和反应。'}
        if closing:
            response.update(combat_over=True, combat=None, pending_save=False, player_can_react=False,
                reaction_effect={**feather_fall_payment_summary(cast['payment']),
                    'outcome': 'cancelled', 'feather_fall_descents': []})
    elif window.reactor_id:
        refresh_waiting_receipts(session, window, await counter_prompt(db, session, combat, window))
        response = deepcopy(combat_receipt(session, origin['receipt_key']).response)
    else:
        if window.outcome not in {'resolved','countered','cancelled'}:
            raise HTTPException(409, '原奥能冲锋羽落术尚未完成反制。')
        response = await _finish_paid(db, session, combat, caster, window, parent)
    remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id, actor_id=window.caster_id,
        payload=origin['payload'], response=response)
    return response, CombatUpdate(**response)
