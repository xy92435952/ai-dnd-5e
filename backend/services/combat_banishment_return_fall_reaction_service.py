"""Resume the exact Banishment return when a fall reaction interrupts it."""
from contextlib import nullcontext
from copy import deepcopy

from fastapi import HTTPException

from models import Character
from schemas.ws_events import CombatUpdate
from services.combat_banishment_return_command_service import (
    refresh_return_command_receipts, track_return_child, validate_return_command,
)
from services.combat_banishment_return_fall_service import (
    cancel_waiting_return_fall, return_fall_target, save_return_fall_wait, settle_return_fall, validate_return_fall,
)
from services.combat_banishment_return_hazard_service import event_turn, public_return_hazard
from services.combat_banishment_return_ready_service import finish_return_root
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_feather_fall_service import (
    begin_combat_feather_fall, cancel_combat_feather_fall_payment,
    finish_combat_feather_fall, prepare_combat_feather_fall, require_combat_feather_fall_payment,
)
from services.combat_move_continuation_service import public_move_state
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_reaction_spell_timing_service import record_reaction_spell, require_reaction_spell_timing
from services.combat_temporary_hp_service import build_character_target_state
from services.combat_turn_start_hazard_service import _refresh_origin_receipts, turn_start_wait_fields
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.feather_fall_service import FeatherFallError
from services.hazard_absorb_counterspell_service import refresh_waiting_receipts
from services.instant_counterspell_service import advance
from services.move_feather_fall_counterspell_service import (
    begin_paid_window, counter_prompt, finish_window, require_waiting_receipt,
)
from services.spell_component_service import session_component_others
from services.state_revision_service import COMBAT_BATCH_KEY, atomic_combat_batch, combat_revision_after_commit, commit_revisioned

KIND = 'return_feather_fall'


def _parent(combat, window):
    from api.combat.schemas import ReactionRequest

    pending, cast = window.pending_snapshot, window.cast_state
    origin = cast.get('origin') or {}
    root = window.stack[0]
    if (combat is None or window.engine != 'defense' or cast.get('parent_kind') != KIND
            or window.combat_id != str(combat.id) or window.turn_token != turn_token(combat)
            or pending.get('reactor_character_id') != window.caster_id
            or origin.get('receipt_key') != f"reaction:{pending.get('pending_reaction_id')}"
            or root.caster_id != window.caster_id or root.side != 'party' or root.spell_name != '羽落术'
            or root.spell_level != (cast.get('payment') or {}).get('slot_level_number')):
        return None
    try:
        req = ReactionRequest(**origin['payload'])
        if req.character_id != window.caster_id or req.reaction_type != 'feather_fall':
            return None
        fall, event = validate_return_fall(combat, req, pending, wait_id=window.pending_spell_id)
    except (HTTPException, ValueError, KeyError):
        return None
    if fall != (cast.get('fall_snapshot') or {}).get('event') or event['fall_after'] != cast.get('return_after'):
        return None
    return req, fall, event


def parent_matches(combat, window):
    if window.cast_state.get('automatic_enemy'):
        from services.enemy_return_feather_fall_service import enemy_return_parent

        return enemy_return_parent(combat, window) is not None
    return _parent(combat, window) is not None


def require_origin_receipt(session, window, *, combat):
    if window.cast_state.get('automatic_enemy'):
        from services.enemy_return_feather_fall_service import require_enemy_return_origin

        require_enemy_return_origin(session, combat, window)
        return
    parent = _parent(combat, window)
    if parent is None:
        raise HTTPException(409, '原放逐返场的坠落位置或命令已经改变，请刷新。')
    _, fall, event = parent
    cast = window.cast_state
    origin = cast['origin']
    require_waiting_receipt(session, window, origin['receipt_key'], window.caster_id,
        origin['payload'], waiting='pending_counterspell')
    after = event['fall_after']
    if after.get('kind') == 'banishment_command':
        frame = validate_return_command(combat, after)
        require_waiting_receipt(session, window, frame['key'], frame['actor_id'],
            frame['payload'], waiting='pending_counterspell')
    try:
        payment = require_combat_feather_fall_payment(session, combat, fall['id'], window.caster_id,
            cast['fall_snapshot'], [fall['target_id']], cast['payment'])
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    if payment.get('outcome') is not None:
        raise HTTPException(409, '原返场羽落术费用已经结算，请刷新。')


async def _reply(db, session, combat, caster, req, event, *, result=None, prompt=None, narration='', effect=None):
    from api.combat._shared import _build_combat_snapshot
    from services.combat_banishment_return_attack_service import return_attack_fields

    key, payload = f'reaction:{req.pending_reaction_id}', reaction_command_payload(req)
    after = event['fall_after']
    return_command = after.get('kind') == 'banishment_command'
    if return_command:
        track_return_child(combat, req)
    frame = {'after': after, 'turn_start_owner_id': event_turn(event)['actor_id']}
    root = await finish_return_root(db, session=session, combat=combat, frame=frame,
        movement={'reaction_prompt': prompt})
    active = root['reaction_prompt']
    hazard = public_return_hazard(result) if result is not None else None
    response = {**(root if not return_command else {name: deepcopy(root[name]) for name in (
            'banishment_return', 'pending_return_placement', 'combat_over', 'outcome')}),
        'action': 'reaction', 'reaction_type': req.reaction_type, 'reaction_resolved': True,
        'pending_reaction_id': req.pending_reaction_id, 'actor_id': str(caster.id), 'actor_name': caster.name,
        'actor_state': build_character_target_state(caster), 'target_id': event['target_id'],
        'turn_state': public_move_state(get_turn_state(combat, caster.id)),
        'remaining_slots': dict(caster.spell_slots or {}), 'narration': narration,
        'entity_positions': deepcopy(combat.entity_positions),
        'combat_revision': combat_revision_after_commit(db, session),
        'combat': None if root['combat_over'] else await _build_combat_snapshot(
            db, session, combat, viewer_character_id=str(caster.id)),
        'pending_counterspell': False, **turn_start_wait_fields(active)}
    if result and result.get('target_state'):
        response['target_state'] = deepcopy(result['target_state'])
    if effect is not None or hazard:
        response['reaction_effect'] = {**(effect or {}), **({'hazard': hazard} if hazard else {})}
    if hazard and not hazard.get('protected'):
        response['dice_result'] = {'hazard': hazard}
    if return_command:
        response.update(return_attack_fields(root))
        await refresh_return_command_receipts(db, session, combat, after['command_id'], response)
    else:
        for wait_id in {req.pending_reaction_id, event['fall_wait']} - {None}:
            _refresh_origin_receipts(session, wait_id, response)
    remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=str(caster.id),
        payload=payload, response=response)
    return response


async def _settle(db, session, combat, caster, req, pending, fall, event, *, effect=None):
    receipt = {'key': f'reaction:{req.pending_reaction_id}', 'actor_id': str(caster.id),
        'payload': reaction_command_payload(req)}
    result, prompt, narration = await settle_return_fall(db, session=session, combat=combat,
        caster=caster, pending=pending, fall=fall, event=event, effect=effect, receipt=receipt)
    return await _reply(db, session, combat, caster, req, event,
        result=result, prompt=prompt, narration=narration, effect=effect)


async def _finish_paid(db, session, combat, caster, window, parent):
    req, fall, event = parent
    target = await return_fall_target(db, session, fall['target_id'])
    cast = window.cast_state
    try:
        effect = finish_combat_feather_fall(session, combat, caster, cast['fall_snapshot'],
            [fall['target_id']], cast_id=fall['id'], target_entities=[target],
            payment=cast['payment'], countered=window.outcome == 'countered')
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    finish_window(db, session, combat, window)
    if window.events or window.choices:
        effect.update(outcome=window.outcome, counterspell_events=deepcopy(window.events))
    return await _settle(db, session, combat, caster, req, window.pending_snapshot, fall, event, effect=effect)


async def _stage_reaction(db, session, combat, caster, req, pending):
    fall, event = validate_return_fall(combat, req, pending)
    after = event['fall_after']
    if after.get('kind') == 'banishment_command':
        validate_return_command(combat, after)
    caster_id = str(caster.id)
    state = get_turn_state(combat, caster_id)
    if state.get('pending_attack_reaction') != pending:
        raise HTTPException(409, '原返场坠落反应已经改变，请刷新。')
    if req.reaction_type == 'decline':
        state.pop('pending_attack_reaction')
        save_turn_state(combat, caster_id, state)
        return await _settle(db, session, combat, caster, req, pending, fall, event)

    require_reaction_spell_timing(combat, caster_id, state)
    target = await return_fall_target(db, session, fall['target_id'])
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
        parent={'parent_kind': KIND, 'return_after': deepcopy(event['fall_after'])})
    save_return_fall_wait(combat, event['id'], window.pending_spell_id)
    await advance(db, session, combat, window)
    if window.reactor_id:
        return await _reply(db, session, combat, caster, req, event, prompt=await counter_prompt(db, session, combat, window),
            narration=f'{caster.name}已支付羽落术费用，等待反制。坠落伤害尚未结算。')
    parent = _parent(combat, window)
    if parent is None:
        raise HTTPException(409, '原放逐返场的坠落等待已经改变，请刷新。')
    return await _finish_paid(db, session, combat, caster, window, parent)


async def resolve_return_fall(db, session, combat, caster, req, pending):
    from api.combat._shared import _broadcast_combat

    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        response = await _stage_reaction(db, session, combat, caster, req, pending)
    await commit_revisioned(db, session, session_changed=response['combat_over'], combat_changed=True)
    if response['combat_over'] and not db.sync_session.info.get(COMBAT_BATCH_KEY):
        from api.combat._shared import _release_turn_advance_lock
        _release_turn_advance_lock(str(session.id))
    await _broadcast_combat(session, None if response['combat_over'] else combat, CombatUpdate(**response), db=db)
    return response


async def continue_cast(db, session, combat, window):
    if window.cast_state.get('automatic_enemy'):
        from services.enemy_return_feather_fall_service import continue_enemy_return_fall

        return await continue_enemy_return_fall(db, session, combat, window)
    origin = window.cast_state['origin']
    caster = await db.get(Character, window.caster_id)
    parent = _parent(combat, window)
    if not caster or parent is None or window.cast_state.get('closing_combat'):
        cast = window.cast_state
        snapshot = cast['fall_snapshot']
        event = snapshot['event']
        window.outcome = 'cancelled'
        cancel_combat_feather_fall_payment(session, combat, event['id'], window.caster_id,
            snapshot, [event['target_id']], cast['payment'])
        finish_window(db, session, combat, window)
        await cancel_waiting_return_fall(db, session, combat,
            return_event_id=window.pending_snapshot.get('return_fall_event_id'), fall=event,
            wait_id=window.pending_spell_id)
        row = combat_receipt(session, origin['receipt_key'])
        response = {**deepcopy(row.response if row and row.response else {}),
            'reaction_prompt': None, 'pending_counterspell': False, 'pending_defense': False,
            'pending_damage': False, 'cancelled': True,
            'narration': '原返场羽落术已失效，保留已支付的法术位和反应。'}
    elif window.reactor_id:
        refresh_waiting_receipts(session, window, await counter_prompt(db, session, combat, window))
        response = deepcopy(combat_receipt(session, origin['receipt_key']).response)
    else:
        if window.outcome not in {'resolved', 'countered'}:
            raise HTTPException(409, '原返场羽落术反制尚未完成，请刷新。')
        response = await _finish_paid(db, session, combat, caster, window, parent)
    remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
        actor_id=window.caster_id, payload=origin['payload'], response=response)
    return response, CombatUpdate(**response)
