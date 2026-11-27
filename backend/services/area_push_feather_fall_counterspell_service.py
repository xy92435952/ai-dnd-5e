"""Resolve Counterspell while a paid Thunderwave displacement is paused mid-fall."""
from copy import deepcopy

from fastapi import HTTPException

from models import Character
from schemas.ws_events import CombatUpdate
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.instant_counterspell_service import advance, matches, windows
from services.move_feather_fall_counterspell_service import (
    begin_paid_window, counter_prompt as project_counter_prompt, finish_window, require_waiting_receipt,
)


KIND = 'area_push_feather_fall'
FLAG = 'area_push_feather_fall_counterspell'
counter_prompt = project_counter_prompt


def _push_stamp(frame, owner):
    pending = frame['pending']
    progress = pending['area_sequence']['push_state']['progress'][owner]
    return combat_command_fingerprint({
        'source': frame['source'], 'origin': frame['origin'], 'cast': frame['cast_state']['origin'],
        'pending_spell_id': pending.get('pending_spell_id'), 'cursor': progress['cursor'],
    })


async def stage(db, *, session, combat, caster, req, pending, payment, snapshot):
    from services.combat_area_push_fall_service import require_area_push_fall, set_area_push_fall_wait

    _, frame = require_area_push_fall(combat, pending)
    owner = pending['movement_owner_id']
    window = begin_paid_window(session, combat, caster, req, pending, payment, snapshot, parent={
        'parent_kind': KIND, 'movement_owner_id': owner, 'push_stamp': _push_stamp(frame, owner),
    })
    set_area_push_fall_wait(combat, owner, frame, window.pending_spell_id)
    await advance(db, session, combat, window)
    if window.reactor_id:
        _, frame = require_area_push_fall(combat, pending, wait_id=window.pending_spell_id)
        set_area_push_fall_wait(combat, owner, frame, window.pending_spell_id,
            prompt=await counter_prompt(db, session, combat, window))
    return window


def _parent(combat, window):
    from services.combat_area_push_fall_service import require_area_push_fall

    cast, pending = window.cast_state, window.pending_snapshot
    payload = (cast.get('origin') or {}).get('payload') or {}
    owner = cast.get('movement_owner_id')
    spell = window.stack[0]
    if (combat is None or window.engine != 'defense' or cast.get('parent_kind') != KIND
            or window.combat_id != str(combat.id) or owner != pending.get('movement_owner_id')
            or pending.get('reactor_character_id') != window.caster_id
            or payload.get('reaction_type') != 'feather_fall' or payload.get('character_id') != window.caster_id
            or payload.get('pending_reaction_id') != pending.get('pending_reaction_id')
            or spell.caster_id != window.caster_id or spell.side != 'party' or spell.spell_name != '羽落术'
            or spell.spell_level != (cast.get('payment') or {}).get('slot_level_number')):
        return None
    try:
        event, frame = require_area_push_fall(combat, pending, wait_id=window.pending_spell_id)
        stamp = _push_stamp(frame, owner)
    except (HTTPException, KeyError, ValueError):
        return None
    if (event != (cast.get('fall_snapshot') or {}).get('event') or frame['turn_token'] != window.turn_token
            or stamp != cast.get('push_stamp')):
        return None
    return event, frame


def parent_matches(combat, window):
    if window.cast_state.get('automatic_enemy'):
        from services.enemy_area_push_feather_fall_service import enemy_area_parent
        return enemy_area_parent(combat, window) is not None
    return _parent(combat, window) is not None


def owns_counter_request(session, state, req):
    pending = state.get('pending_spell_reaction') or {}
    if not pending.get(FLAG) or pending.get('pending_reaction_id') != req.pending_reaction_id:
        return False
    window = windows(session).get(pending.get('instant_spell_id'))
    return bool(window and window.cast_state.get('parent_kind') == KIND)


def _remember_ai_wait(session, combat, window, frame, response, prompt):
    from services.ai_counterspell_service import remember_result

    caster_id = frame['source']['caster_id']
    answer = {**response, 'reaction_prompt': deepcopy(prompt), 'pending_counterspell': True,
        'pending_damage': True, 'pending_defense': True, 'pending_save': False, 'pending_concentration': False}
    remember_result(session, combat, caster_id, window.turn_token, answer)
    return answer


def remember_waiting_cast(session, combat, req, child):
    from services.combat_area_push_continuation_service import require_ai_area_fall_receipt
    from services.combat_reaction_command_service import reaction_command_payload
    from services.hazard_absorb_counterspell_service import refresh_waiting_receipts

    prompt = child['reaction_prompt']
    window = windows(session).get(prompt.get('instant_spell_id'))
    if not window or window.cast_state.get('parent_kind') != KIND:
        raise HTTPException(409, '原雷鸣波羽落术反制窗口已改变，请刷新。')
    origin = window.cast_state['origin']
    if reaction_command_payload(req) != origin['payload']:
        raise HTTPException(409, '原雷鸣波羽落术命令已改变，请刷新。')
    parent = _parent(combat, window)
    if parent is None:
        raise HTTPException(409, '原雷鸣波推离位置已改变，请刷新。')
    _, frame = parent
    area_origin = frame['cast_state']['origin']
    ai_response = (require_ai_area_fall_receipt(session, combat, frame, window.pending_snapshot)
        if frame['source']['family'] == 'area_ai' else None)
    refresh_waiting_receipts(session, window, prompt, from_reaction_id=req.pending_reaction_id,
        hidden_origin=area_origin.get('receipt_key'))
    if ai_response is not None:
        _remember_ai_wait(session, combat, window, frame, ai_response, prompt)
    # Direct spell confirmation can deliberately hide another actor's prompt;
    # save the internal identity here so its replay can follow the exact cast.
    if key := area_origin.get('receipt_key'):
        row = combat_receipt(session, key)
        actor = frame['source']['caster_id']
        payload = area_origin['payload']
        if (not row or not row.response or row.combat_id != window.combat_id
                or row.actor_character_id != actor or row.fingerprint != combat_command_fingerprint(payload)
                or not row.response.get('pending_movement')):
            raise HTTPException(409, '原雷鸣波施法回执已缺失或改变，请刷新。')
        remember_combat_response(session, key=key, combat_id=window.combat_id, actor_id=actor, payload=payload,
            response={**row.response, 'pending_counterspell': True, 'pending_damage': True, 'pending_defense': True,
                'reaction_prompt': deepcopy(prompt)})
    remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
        actor_id=window.caster_id, payload=origin['payload'], response=child)


async def require_origin_receipt(db, session, window, *, combat):
    if window.cast_state.get('automatic_enemy'):
        from services.enemy_area_push_feather_fall_service import require_enemy_area_origin
        return await require_enemy_area_origin(db, session, combat, window)

    from services.combat_area_push_continuation_service import require_ai_area_fall_receipt, require_area_push_parent
    from services.combat_feather_fall_service import require_combat_feather_fall_payment
    from services.feather_fall_service import FeatherFallError

    parent = _parent(combat, window)
    if parent is None:
        raise HTTPException(409, '原雷鸣波推离位置或回合已改变，请刷新。')
    event, frame = parent
    cast = window.cast_state
    origin = cast['origin']
    if origin['receipt_key'] != f"reaction:{window.pending_snapshot['pending_reaction_id']}":
        raise HTTPException(409, '原雷鸣波羽落术反应已经改变，请刷新。')
    require_waiting_receipt(session, window, origin['receipt_key'], window.caster_id, origin['payload'])
    await require_area_push_parent(db, session, combat, cast['movement_owner_id'], frame)
    if frame['source']['family'] == 'area_ai':
        waiting = frame['prompt']
        closing = cast.get('closing_combat') and window.outcome == 'cancelled'
        if (waiting.get('instant_spell_id') != window.pending_spell_id
                or not closing and (waiting.get('pending_reaction_id') != window.reaction_id
                    or waiting.get('reactor_character_id') != window.reactor_id)):
            raise HTTPException(409, 'AI雷鸣波原羽落术反制回执已改变，请刷新。')
        require_ai_area_fall_receipt(session, combat, frame, waiting)
    area_origin = frame['cast_state']['origin']
    if key := area_origin.get('receipt_key'):
        require_waiting_receipt(session, window, key, frame['source']['caster_id'], area_origin['payload'])
    try:
        payment = require_combat_feather_fall_payment(session, combat, event['id'], window.caster_id,
            cast['fall_snapshot'], [event['target_id']], cast['payment'])
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    if payment.get('outcome') is not None:
        raise HTTPException(409, '原雷鸣波羽落术费用已结算，请刷新。')


async def _close_owned_ai_fall(db, session, combat, window, frame, previous):
    from services.ai_counterspell_service import remember_result
    from services.combat_ai_spell_save_decision_service import sync_ai_spell_choices
    from services.combat_area_spell_service import area_results
    from services.combat_movement_frame_service import take_movement_frame
    from services.combat_turn_state_service import get_turn_state, save_turn_state

    caster_id, owner = frame['source']['caster_id'], window.cast_state['movement_owner_id']
    saved = get_turn_state(combat, caster_id)['ai_spell_continuation']
    take_movement_frame(combat, owner, frame['depth'])
    # Movement frames can be owned by the original caster. Re-read the
    # updated turn state so closing the spell cannot restore that frame.
    turn = get_turn_state(combat, caster_id)
    turn.pop('ai_spell_continuation', None)
    save_turn_state(combat, caster_id, turn)
    pending = frame['pending']
    target = pending['area_sequence']['checkpoints'][owner]['application']['target_state']
    target['forced_movement']['pending_movement'] = False
    targets = area_results(pending)
    response = {**previous, 'target_results': targets, 'reaction_prompt': None,
        'player_can_react': False, 'pending_movement': False, 'pending_damage': False,
        'pending_defense': False, 'pending_counterspell': False, 'pending_save': False,
        'pending_concentration': False, 'pending_after_damage': False, 'ai_turn_continues': False,
        'combat_over': True, 'combat': None, 'cancelled': True,
        'narration': '原雷鸣波推离已随战斗结束，保留已结算的伤害。'}
    if isinstance(response.get('dice_detail'), dict):
        response['dice_detail']['target_results'] = deepcopy(targets)
    remember_result(session, combat, caster_id, window.turn_token, response, complete=True)
    await sync_ai_spell_choices(db, session=session, combat=combat, saved=saved, result=response)
    return response


async def continue_cast(db, session, combat, window):
    if window.cast_state.get('automatic_enemy'):
        from services.enemy_area_push_feather_fall_service import continue_enemy_area_fall
        return await continue_enemy_area_fall(db, session, combat, window)

    from api.combat.schemas import ReactionRequest
    from services.character_control_service import character_operator
    from services.combat_area_push_continuation_service import require_ai_area_fall_receipt
    from services.combat_area_push_fall_service import complete_paid_area_push_fall, set_area_push_fall_wait
    from services.combat_feather_fall_service import cancel_combat_feather_fall_payment
    from services.combat_move_continuation_service import finish_movement_reaction
    from services.hazard_absorb_counterspell_service import refresh_waiting_receipts

    cast = window.cast_state
    origin = cast['origin']
    owner = cast['movement_owner_id']
    caster = await db.get(Character, window.caster_id)
    parent = _parent(combat, window)
    if not caster or not parent or not matches(session, combat, window) or cast.get('closing_combat'):
        ai_response = None
        if parent and cast.get('closing_combat') and parent[1]['source']['family'] == 'area_ai':
            _, frame = parent
            await require_origin_receipt(db, session, window, combat=combat)
            ai_response = require_ai_area_fall_receipt(session, combat, frame, frame['prompt'])
        snapshot = cast['fall_snapshot']
        event = snapshot['event']
        window.outcome = 'cancelled'
        cancel_combat_feather_fall_payment(session, combat, event['id'], window.caster_id,
            snapshot, [event['target_id']], cast['payment'])
        finish_window(db, session, combat, window)
        row = combat_receipt(session, origin['receipt_key'])
        response = {**deepcopy(row.response if row and row.response else {}),
            'reaction_prompt': None, 'pending_counterspell': False, 'pending_defense': False,
            'pending_damage': False, 'pending_movement': False, 'cancelled': True,
            'narration': '原雷鸣波羽落术已失效，保留已支付的法术位和反应。'}
        if ai_response is not None:
            terminal = await _close_owned_ai_fall(db, session, combat, window, frame, ai_response)
            payment = cast['payment']
            response = {**terminal, **{key: response[key] for key in ('reaction_type',
                'reaction_resolved', 'pending_reaction_id', 'remaining_slots', 'narration')},
                'reaction_effect': {'outcome': 'cancelled', 'feather_fall_descents': [],
                    **{key: payment[key] for key in ('slot_level', 'slot_level_number', 'reaction_spent')}}}
    elif window.reactor_id:
        _, frame = parent
        ai_response = (require_ai_area_fall_receipt(session, combat, frame, frame['prompt'])
            if frame['source']['family'] == 'area_ai' else None)
        prompt = await counter_prompt(db, session, combat, window)
        set_area_push_fall_wait(combat, owner, frame, window.pending_spell_id, prompt=prompt)
        refresh_waiting_receipts(session, window, prompt)
        if ai_response is not None:
            _remember_ai_wait(session, combat, window, frame, ai_response, prompt)
        response = deepcopy(combat_receipt(session, origin['receipt_key']).response)
    else:
        request = ReactionRequest(**origin['payload'])

        async def resume(_session_id, _request, _db, _user_id):
            return await complete_paid_area_push_fall(db, session=session, combat=combat,
                caster=caster, req=request, window=window)

        operator = await character_operator(db, session, caster)
        await finish_movement_reaction(db, session_id=str(session.id), req=request,
            user_id=operator or session.host_user_id or session.user_id, resolve_reaction=resume, saved_defense_owner=owner)
        response = deepcopy(combat_receipt(session, origin['receipt_key']).response)
    remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
        actor_id=window.caster_id, payload=origin['payload'], response=response)
    return response, CombatUpdate(**response)
