"""Continue the paid legendary or lair action through a new Feather Fall cast."""
from copy import deepcopy

from fastapi import HTTPException

from models import Character, CombatState
from schemas.ws_events import CombatUpdate
from services.combat_banishment_service import is_banished
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_feather_fall_service import (
    cancel_combat_feather_fall_payment, require_combat_feather_fall_payment,
)
from services.combat_movement_actor_service import load_movement_actor
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.feather_fall_service import FeatherFallError
from services.instant_counterspell_service import advance
from services.move_feather_fall_counterspell_service import (
    begin_nested_fall_spell, counter_prompt, finish_nested_fall_spell, finish_window, group_feather_selection,
    nested_feather_payment_identity, require_waiting_receipt,
)

KIND = 'boss_feather_fall'


def _waiting_effect(window):
    public = {key: deepcopy(value) for key, value in window.cast_state['payment'].items()
        if key != 'payment_id'}
    return {**public, 'outcome': 'pending'}


def _parent(combat, window):
    from api.combat.schemas import ReactionRequest
    from services.combat_boss_fall_service import validate_boss_fall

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
        fall, frame, event = validate_boss_fall(combat, req, pending, wait_id=window.pending_spell_id)
    except (HTTPException, KeyError, ValueError):
        return None
    snapshot = cast.get('fall_snapshot') or {}
    if fall != snapshot.get('event') or frame['fingerprint'] != cast.get('boss_stamp'):
        return None
    if marker := pending.get('boss_fall_group'):
        from services.combat_fall_move_service import PRIVATE

        private = pending.get(PRIVATE) or {}
        try:
            if (snapshot.get('version') != 2 or snapshot.get('events') != private.get('events')
                    or snapshot.get('fall_id') != marker['id']
                    or snapshot.get('cast_id') != f"{marker['id']}:{req.pending_reaction_id}"
                    or group_feather_selection(req, pending) != cast['payment']['target_ids']):
                return None
        except (FeatherFallError, KeyError, TypeError):
            return None
    elif snapshot.get('version') != 1:
        return None
    return req, fall, frame, event


def _enemy_parent(combat, window):
    from services.combat_boss_fall_service import require_boss_fall_events
    from services.combat_boss_save_damage_service import receipt_key
    from services.combat_fall_move_service import PRIVATE
    from services.enemy_feather_fall_counterspell_service import enemy_fall_window_matches

    cast, pending = window.cast_state, window.pending_snapshot
    try:
        falls, frame, event = require_boss_fall_events(combat, pending, window.pending_spell_id)
        snapshot = cast['fall_snapshot']
        group = frame.get('boss_fall_group')
        if (cast.get('parent_kind') != KIND or cast.get('boss_action_id') != frame['id']
                or cast.get('boss_stamp') != frame['fingerprint'] or cast.get('boss_receipt_key') != receipt_key(frame)
                or snapshot['fall_id'] != (group['id'] if group else falls[0]['id'])):
            return None
        if group and (pending[PRIVATE]['declined'] != group['declined'] or pending[PRIVATE]['events'] != falls
                or snapshot['cast_id'] != f"{group['id']}:{window.pending_spell_id}"):
            return None
        hostile_falls = {row['target_id'] for row in frame['targets'] if row['target_type'] == 'enemy'}
        if set(cast['payment']['target_ids']) - hostile_falls:
            return None
        if not enemy_fall_window_matches(combat, window, falls[0], allow_ally=True,
                events=falls if group else None):
            return None
        return falls, frame, event
    except (HTTPException, AttributeError, IndexError, KeyError, TypeError, ValueError):
        return None


def parent_matches(combat, window):
    if window.cast_state.get('automatic_enemy'):
        return _enemy_parent(combat, window) is not None
    return _parent(combat, window) is not None


def require_origin_receipt(session, window, *, combat):
    from services.combat_boss_save_damage_service import require_boss_receipt

    if window.cast_state.get('automatic_enemy'):
        from services.enemy_feather_fall_counterspell_service import require_enemy_fall_payment

        parent = _enemy_parent(combat, window)
        if parent is None:
            raise HTTPException(409, '原传奇或巢穴动作的坠落位置已改变，请刷新。')
        _, frame, _ = parent
        root = require_boss_receipt(session, frame, window.reaction_id)
        prompt = root.response.get('reaction_prompt') or {}
        if (prompt.get('instant_spell_id') != window.pending_spell_id
                or prompt.get('reactor_character_id') != window.reactor_id
                or (not window.bardic_check and not window.cutting_words_check
                    and prompt.get('caster_id') != window.stack[-1].caster_id)):
            raise HTTPException(409, '原传奇或巢穴动作的反制等待已改变，请刷新。')
        require_enemy_fall_payment(session, combat, window)
        return

    parent = _parent(combat, window)
    if parent is None:
        raise HTTPException(409, '原传奇或巢穴动作的坠落位置已改变，请刷新。')
    _, _, frame, _ = parent
    cast, origin = window.cast_state, window.cast_state['origin']
    require_waiting_receipt(session, window, origin['receipt_key'], window.caster_id,
        origin['payload'], waiting='pending_counterspell')
    root = require_boss_receipt(session, frame, window.reaction_id)
    if (root.response.get('reaction_prompt') or {}).get('instant_spell_id') != window.pending_spell_id:
        raise HTTPException(409, '原传奇或巢穴动作的反制等待已改变，请刷新。')
    try:
        cast_id, selected = nested_feather_payment_identity(cast['fall_snapshot'], cast['payment'])
        payment = require_combat_feather_fall_payment(session, combat, cast_id, window.caster_id,
            cast['fall_snapshot'], selected, cast['payment'])
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    if payment.get('outcome') is not None:
        raise HTTPException(409, '原羽落术费用已经结算，请刷新。')


async def require_waiting_enemy_replay(db, session, combat_id, key, response):
    from services.instant_counterspell_service import windows

    active = windows(session)
    prompt = response.get('reaction_prompt') or {}
    spell_id = prompt.get('instant_spell_id')
    window = next((item for item in active.values()
        if item.cast_state.get('parent_kind') == KIND and item.cast_state.get('automatic_enemy')
        and (item.cast_state.get('boss_receipt_key') == key or item.pending_spell_id == spell_id)), None)
    if window:
        if (window.combat_id != combat_id or window.cast_state.get('boss_receipt_key') != key
                or spell_id != window.pending_spell_id or not prompt.get('boss_feather_fall_counterspell')):
            raise HTTPException(409, '原传奇或巢穴动作的反制等待已改变，请刷新。')
        combat = await db.get(CombatState, combat_id)
        require_origin_receipt(session, window, combat=combat)
    elif prompt.get('boss_feather_fall_counterspell') and spell_id not in active:
        raise HTTPException(409, '原传奇或巢穴动作的反制等待已改变，请刷新。')


async def _target(db, session, fall):
    target = await load_movement_actor(db, session, fall['target_id'])
    if target is None or is_banished(target):
        raise HTTPException(409, '原传奇或巢穴动作的坠落者已经离开战场。')
    return target


async def _finish_paid(db, session, combat, caster, window, parent):
    from services.combat_boss_fall_service import settle_boss_fall

    req, fall, frame, event = parent
    target = await _target(db, session, fall)
    targets = None
    if window.pending_snapshot.get('boss_fall_group'):
        from services.combat_fall_move_service import group_fall_targets
        try:
            targets = await group_fall_targets(db, session, window.pending_snapshot)
        except FeatherFallError as exc:
            raise HTTPException(409, str(exc)) from exc
    effect = finish_nested_fall_spell(db, session, combat, caster, window, fall, target, targets=targets)
    return await settle_boss_fall(db, session, combat, caster, window.pending_snapshot,
        fall, frame, event, effect=effect)


async def resolve_boss_fall(db, session, combat, caster, req, pending):
    from services.combat_boss_fall_service import save_boss_fall_wait, settle_boss_fall, validate_boss_fall
    from services.combat_boss_save_damage_service import resume

    fall, frame, event = validate_boss_fall(combat, req, pending)
    state = get_turn_state(combat, caster.id)
    if state.get('pending_attack_reaction') != pending:
        raise HTTPException(409, '原传奇或巢穴坠落反应已改变，请刷新。')
    if req.reaction_type == 'decline':
        state.pop('pending_attack_reaction')
        save_turn_state(combat, caster.id, state)
        return await settle_boss_fall(db, session, combat, caster, pending, fall, frame, event)

    target = await _target(db, session, fall)
    window = await begin_nested_fall_spell(db, session, combat, caster, req, pending, fall, target,
        parent={'parent_kind': KIND, 'boss_stamp': frame['fingerprint']})
    save_boss_fall_wait(combat, frame, event, window.pending_spell_id)
    await advance(db, session, combat, window)
    if window.reactor_id:
        result = await resume(db, session, combat)
        result['reaction_effect'] = _waiting_effect(window)
        return result
    parent = _parent(combat, window)
    if parent is None:
        raise HTTPException(409, '原传奇或巢穴坠落等待已改变，请刷新。')
    return await _finish_paid(db, session, combat, caster, window, parent)


def _closed_boss_response(combat, response, effect, narration):
    closed = {**deepcopy(response or {}), 'combat': None, 'combat_over': True,
        'cancelled': True, 'reaction_prompt': None, 'pending_counterspell': False,
        'pending_save': False, 'pending_concentration': False, 'pending_defense': False,
        'pending_damage': False, 'awaiting_reaction': False, 'player_can_react': False,
        'entity_positions': deepcopy(combat.entity_positions or {}),
        'reaction_effect': {**effect, 'feather_fall_descents': []}, 'narration': narration}
    for key in ('dice_result', 'special_action', 'legendary_action', 'lair_action'):
        if isinstance(closed.get(key), dict):
            closed[key]['awaiting_reaction'] = False
    return closed


def _close_original_boss_receipt(session, combat, frame, window, effect, narration):
    from services.combat_boss_save_damage_service import receipt_key, save_boss_frame

    save_boss_frame(combat, frame, remove=True)
    key = receipt_key(frame)
    payload = {'kind': frame['kind'], 'skip': False, **frame['request']}
    root = combat_receipt(session, key)
    if (not root or not root.response or root.combat_id != window.combat_id
            or root.actor_character_id != frame['source_id']
            or root.fingerprint != combat_command_fingerprint(payload)
            or (root.response.get('reaction_prompt') or {}).get('instant_spell_id') != window.pending_spell_id):
        return None
    response = _closed_boss_response(combat, root.response, effect, narration)
    remember_combat_response(session, key=key, combat_id=window.combat_id, actor_id=frame['source_id'],
        payload=payload, response=response)
    return response


async def continue_cast(db, session, combat, window):
    from services.combat_boss_fall_service import cancel_boss_fall
    from services.combat_boss_save_damage_service import get_boss_frame, remember_boss_choice, resume

    if window.cast_state.get('automatic_enemy'):
        return await _continue_enemy_cast(db, session, combat, window)

    origin = window.cast_state['origin']
    caster = await db.get(Character, window.caster_id)
    parent = _parent(combat, window)
    closing = bool(window.cast_state.get('closing_combat') or not session.combat_active)
    if not caster or not parent or closing:
        cast = window.cast_state
        snapshot = cast['fall_snapshot']
        fall = snapshot['event']
        window.outcome = 'cancelled'
        cast_id, selected = nested_feather_payment_identity(snapshot, cast['payment'])
        cancel_combat_feather_fall_payment(session, combat, cast_id, window.caster_id,
            snapshot, selected, cast['payment'])
        finish_window(db, session, combat, window)
        frame = get_boss_frame(combat)
        marker = window.pending_snapshot.get('boss_fall') or {}
        index = marker.get('index')
        intact = (frame and frame.get('id') == marker.get('id') and frame.get('fingerprint') == cast.get('boss_stamp')
            and type(index) is int and 0 <= index < len(frame['targets'])
            and frame['targets'][index]['target_id'] == fall['target_id'])
        if intact:
            cancel_boss_fall(combat, frame, frame['targets'][index], wait_id=window.pending_spell_id)
        row = combat_receipt(session, origin['receipt_key'])
        narration = '原传奇或巢穴坠落的羽落术已失效，保留已支付的法术位和反应。'
        response = {**deepcopy(row.response if row and row.response else {}),
            'action': 'reaction', 'reaction_type': 'feather_fall', 'reaction_resolved': True,
            'pending_reaction_id': window.pending_snapshot['pending_reaction_id'], 'actor_id': window.caster_id,
            'reaction_prompt': None, 'pending_counterspell': False, 'pending_defense': False,
            'pending_damage': False, 'cancelled': True, 'narration': narration}
        if closing:
            effect = {**_waiting_effect(window), 'outcome': 'cancelled',
                'counterspell_events': deepcopy(window.events)}
            response = _closed_boss_response(combat, response, effect, narration)
            if intact:
                _close_original_boss_receipt(session, combat, frame, window, effect, narration)
        remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
            actor_id=window.caster_id, payload=origin['payload'], response=response)
        return response, CombatUpdate(**response)

    req, _, frame, _ = parent
    if window.reactor_id:
        result = await resume(db, session, combat)
        result['reaction_effect'] = _waiting_effect(window)
    else:
        if window.outcome not in {'resolved', 'countered', 'cancelled'}:
            raise HTTPException(409, '原传奇或巢穴坠落的羽落术尚未完成反制。')
        result = await _finish_paid(db, session, combat, caster, window, parent)
    response = await remember_boss_choice(db, session, combat, frame, caster, req, result)
    return response, CombatUpdate(**result)


async def _continue_enemy_cast(db, session, combat, window):
    from services.combat_boss_fall_service import cancel_boss_fall, settle_boss_fall
    from services.combat_boss_save_damage_service import get_boss_frame, receipt_key, resume
    from services.enemy_feather_fall_counterspell_service import enemy_fall_caster, finish_enemy_fall_spell

    parent = _enemy_parent(combat, window)
    if window.cast_state.get('closing_combat') or not session.combat_active:
        cast = window.cast_state
        window.outcome = 'cancelled'
        effect = finish_enemy_fall_spell(db, session, combat, window, None)
        narration = '原传奇或巢穴坠落的羽落术已失效，保留已支付的法术位和反应。'
        response = None
        frame = get_boss_frame(combat)
        marker = window.pending_snapshot.get('boss_fall') or {}
        if (frame and frame.get('id') == cast['boss_action_id'] and frame.get('fingerprint') == cast['boss_stamp']
                and receipt_key(frame) == cast['boss_receipt_key']):
            index = marker.get('index', frame['target_index'])
            if type(index) is int and 0 <= index < len(frame['targets']):
                cancel_boss_fall(combat, frame, frame['targets'][index], wait_id=window.pending_spell_id)
            response = _close_original_boss_receipt(session, combat, frame, window, effect, narration)
        if response is None:
            response = _closed_boss_response(combat, None, effect, narration)
        return response, CombatUpdate(**response)

    if parent is None:
        raise HTTPException(409, '原传奇或巢穴动作的坠落位置已改变，请刷新。')
    if window.reactor_id:
        response = await resume(db, session, combat)
        return response, CombatUpdate(**response)
    if window.outcome not in {'resolved', 'countered', 'cancelled'}:
        raise HTTPException(409, '原传奇或巢穴坠落的羽落术尚未完成反制。')
    falls, frame, event = parent
    targets = [await _target(db, session, fall) for fall in falls]
    caster = enemy_fall_caster(session, window)
    if caster is None:
        raise HTTPException(409, '原敌方羽落术施法者已离场。')
    effect = finish_enemy_fall_spell(db, session, combat, window, targets[0], targets=targets)
    response = await settle_boss_fall(db, session, combat, caster, window.pending_snapshot,
        falls[0], frame, event, effect=effect)
    return response, CombatUpdate(**response)
