"""Keep the original combat drop suspended while paid Feather Fall is countered."""
from contextlib import nullcontext
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from models import Character
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from schemas.ws_events import CombatUpdate
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import save_movement_frame, take_movement_frame, movement_frame
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.instant_counterspell_service import advance, matches, project, prompt, record_resolution, save, windows
from services.state_revision_service import atomic_combat_batch, COMBAT_BATCH_KEY


KIND = 'move_feather_fall'
FLAG = 'move_feather_fall_counterspell'


def nested_feather_payment_identity(snapshot, payment):
    """Recover the exact paid target set, including older singleton saves."""
    if snapshot.get('version') == 2:
        return snapshot['cast_id'], payment['target_ids']
    event = snapshot['event']
    return event['id'], [event['target_id']]


def begin_paid_window(session, combat, caster, req, pending, payment, snapshot, *, parent):
    from services.combat_feather_fall_service import require_combat_feather_fall_payment
    from services.feather_fall_service import FeatherFallError

    caster_id = str(caster.id)
    state = get_turn_state(combat, caster_id)
    if (pending.get('reactor_character_id') != caster_id or req.character_id != caster_id
            or state.get('pending_attack_reaction') != pending or state.get('pending_defense_cast')):
        raise HTTPException(409, '原羽落术施法者或反应已改变，请刷新。')
    if payment.get('metamagic') != getattr(req, 'metamagic', None):
        raise HTTPException(409, '原羽落术付款的超魔选择已改变，请刷新。')
    if payment.get('feather_fall_source') != getattr(req, 'feather_fall_source', None):
        raise HTTPException(409, '原羽落术付款的施法来源已改变，请刷新。')
    cast_id, selected = nested_feather_payment_identity(snapshot, payment)
    try:
        require_combat_feather_fall_payment(session, combat, cast_id, caster_id, snapshot,
            selected, payment)
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    identity = str(uuid4())
    window = InstantCounterWindow(engine='defense', combat_id=str(combat.id), turn_token=turn_token(combat),
        caster_id=caster_id, pending_spell_id=identity, pending_snapshot=deepcopy(pending),
        cast_state={**parent, 'actor_name': caster.name,
            'payment': deepcopy(payment), 'fall_snapshot': deepcopy(snapshot),
            'origin': {'receipt_key': f'reaction:{req.pending_reaction_id}', 'payload': reaction_command_payload(req)}},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=caster_id, side='party',
            spell_name='羽落术', spell_level=payment['slot_level_number'])])
    state.pop('pending_attack_reaction')
    state['pending_defense_cast'] = {'counterspell_id': identity}
    save_turn_state(combat, caster_id, state)
    save(session, window)
    return window


async def stage(db, *, session, combat, caster, req, pending, target=None, payment=None, snapshot=None):
    from services.combat_fall_move_service import validate_move_fall

    owner = pending['movement_owner_id']
    event, frame = validate_move_fall(combat, req, pending)
    parent = {'parent_kind': KIND, 'movement_owner_id': owner,
        'movement_request_stamp': combat_command_fingerprint(frame['request'])}
    if snapshot is None:
        window = await begin_nested_fall_spell(db, session, combat, caster, req, pending, event, target, parent=parent)
    else:
        window = begin_paid_window(session, combat, caster, req, pending, payment, snapshot, parent=parent)
    frame['fall_wait'] = window.pending_spell_id
    save_movement_frame(combat, owner, frame)
    await advance(db, session, combat, window)
    return window


def _parent(combat, window):
    from api.combat.schemas import ReactionRequest
    from services.combat_fall_move_service import GROUP, PRIVATE, validate_move_fall
    from services.feather_fall_service import FeatherFallError

    cast = window.cast_state
    pending = window.pending_snapshot
    payload = (cast.get('origin') or {}).get('payload') or {}
    owner = cast.get('movement_owner_id')
    root_spell = window.stack[0]
    if (combat is None or window.engine != 'defense' or cast.get('parent_kind') != KIND
            or owner != pending.get('movement_owner_id') or pending.get('reactor_character_id') != window.caster_id
            or payload.get('character_id') != window.caster_id or payload.get('reaction_type') != 'feather_fall'
            or window.combat_id != str(combat.id) or window.turn_token != turn_token(combat)
            or root_spell.caster_id != window.caster_id or root_spell.side != 'party' or root_spell.spell_name != '羽落术'
            or root_spell.spell_level != (cast.get('payment') or {}).get('slot_level_number')):
        return None
    snapshot = cast.get('fall_snapshot') or {}
    try:
        req = ReactionRequest(**payload)
        event, frame = validate_move_fall(combat, req, pending, wait_id=window.pending_spell_id)
        if (event != snapshot.get('event')
                or cast.get('movement_request_stamp') != combat_command_fingerprint(frame['request'])):
            return None
        if marker := pending.get(GROUP):
            if (snapshot.get('version') != 2 or snapshot.get('events') != pending[PRIVATE]['events']
                    or snapshot.get('fall_id') != marker['id']
                    or snapshot.get('cast_id') != f"{marker['id']}:{req.pending_reaction_id}"
                    or group_feather_selection(req, pending) != cast['payment']['target_ids']):
                return None
        elif snapshot.get('version') != 1:
            return None
    except (FeatherFallError, HTTPException, KeyError, TypeError, ValueError):
        return None
    return event, frame


def parent_matches(combat, window):
    if window.cast_state.get('automatic_enemy'):
        from services.enemy_move_feather_fall_service import enemy_parent_matches
        return enemy_parent_matches(combat, window)
    return _parent(combat, window) is not None


def owns_counter_request(session, state, req):
    pending = state.get('pending_spell_reaction') or {}
    if pending.get('pending_reaction_id') != req.pending_reaction_id or not pending.get(FLAG):
        return False
    window = windows(session).get(pending.get('instant_spell_id'))
    return bool(window and window.cast_state.get('parent_kind') == KIND)


def require_waiting_receipt(session, window, key, actor_id, payload, *, waiting='pending_movement'):
    row = combat_receipt(session, key)
    if (not row or not row.response or row.combat_id != window.combat_id or row.actor_character_id != actor_id
            or row.fingerprint != combat_command_fingerprint(payload) or not row.response.get(waiting)
            or (row.response.get('reaction_prompt') or {}).get('instant_spell_id') != window.pending_spell_id):
        raise HTTPException(409, '原羽落术或移动回执已缺失或改变，请刷新。')
    return row


def require_origin_receipt(session, window, *, combat):
    if window.cast_state.get('automatic_enemy'):
        from services.enemy_move_feather_fall_service import require_enemy_fall_origin
        return require_enemy_fall_origin(session, combat, window)

    from api.combat.schemas import MoveRequest
    from services.combat_ai_move_continuation_service import require_ai_move_fall_parent
    from services.combat_evasive_service import move_command_payload
    from services.combat_feather_fall_service import require_combat_feather_fall_payment
    from services.feather_fall_service import FeatherFallError

    parent = _parent(combat, window)
    if parent is None:
        raise HTTPException(409, '原坠落位置、回合或移动已改变，请刷新。')
    _, frame = parent
    cast = window.cast_state
    owner = str(cast['movement_owner_id'])
    origin = cast['origin']
    if origin['receipt_key'] != f"reaction:{window.pending_snapshot['pending_reaction_id']}":
        raise HTTPException(409, '原羽落术反应身份已改变，请刷新。')
    paid = require_waiting_receipt(session, window, origin['receipt_key'], window.caster_id, origin['payload'])
    request = MoveRequest(**frame['request'])
    if request.request_id:
        require_waiting_receipt(session, window, f'move:{request.request_id}', owner, move_command_payload(request))
    require_ai_move_fall_parent(session, combat, owner, frame)
    try:
        snapshot, payment = cast['fall_snapshot'], cast['payment']
        cast_id, selected = nested_feather_payment_identity(snapshot, payment)
        slip = require_combat_feather_fall_payment(session, combat, cast_id, window.caster_id,
            snapshot, selected, payment)
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    if slip.get('outcome') is not None:
        raise HTTPException(409, '原羽落术已经结算，请刷新。')
    return paid


async def counter_prompt(db, session, combat, window):
    actor = await db.get(Character, window.reactor_id)
    if not actor:
        raise HTTPException(409, '原反制角色已缺失，请刷新。')
    return await project(db, session, combat, actor, prompt(window, actor))


def finish_window(db, session, combat, window):
    state = get_turn_state(combat, window.caster_id)
    if (state.get('pending_defense_cast') or {}).get('counterspell_id') == window.pending_spell_id:
        state.pop('pending_defense_cast')
        save_turn_state(combat, window.caster_id, state)
    save(session, window, remove=True)
    record_resolution(db, session, window)


async def _cancel(db, session, combat, window):
    from api.combat.schemas import MoveRequest
    from services.combat_ai_move_continuation_service import (
        record_ai_move_result, remember_ai_move_fall_progress, require_ai_move_fall_parent,
    )
    from services.combat_evasive_service import move_command_payload
    from services.combat_feather_fall_service import cancel_combat_feather_fall_payment, feather_fall_payment_summary
    from services.feather_fall_service import FeatherFallError

    cast = window.cast_state
    owner, snapshot = cast['movement_owner_id'], cast['fall_snapshot']
    payment = cast['payment']
    frame = movement_frame(combat, owner, 0)
    owns_frame = bool(frame and frame.get('fall_wait') == window.pending_spell_id)
    ai_parent = require_ai_move_fall_parent(session, combat, owner, frame) if owns_frame else None
    closed = bool(cast.get('closing_combat') or not session.combat_active)
    include_movement = closed or ai_parent is not None or bool(cast.get('drag_origin'))
    try:
        cast_id, selected = nested_feather_payment_identity(snapshot, payment)
        cancel_combat_feather_fall_payment(session, combat, cast_id, window.caster_id, snapshot, selected, payment)
    except (FeatherFallError, KeyError, TypeError) as exc:
        raise HTTPException(409, '原羽落术费用或目标已改变，请刷新。') from exc
    window.outcome = 'cancelled'
    finish_window(db, session, combat, window)
    moved = None
    if owns_frame:
        take_movement_frame(combat, owner, 0)
        request = MoveRequest(**frame['request'])
        key = f'move:{request.request_id}'
        row = combat_receipt(session, key) if request.request_id else None
        payload = move_command_payload(request)
        if (row and row.response and row.combat_id == window.combat_id and row.actor_character_id == owner
                and row.fingerprint == combat_command_fingerprint(payload)):
            moved = {**row.response, 'reaction_prompt': None, 'pending_movement': False,
                'pending_counterspell': False, 'pending_defense': False, 'pending_damage': False, 'combat': None}
            if include_movement:
                moved.update(cancelled=True, pending_save=False, pending_concentration=False,
                    combat_over=closed)
            if closed:
                stop = {'reason': 'combat_ended', 'to': frame['origin']}
                moved.update(movement_stop=stop, narration='战斗已结束，保留已完成的移动。')
                for field in ('movement', 'dice_result', 'special_action'):
                    detail = moved.get(field) or {}
                    if detail.get('type') == 'movement' and detail.get('pending'):
                        moved[field] = {**detail, 'pending': False, 'movement_stop': stop}
            remember_combat_response(session, key=key, combat_id=window.combat_id, actor_id=owner,
                payload=payload, response=moved)
            if ai_parent:
                if not closed:
                    record_ai_move_result(combat, owner, request, moved)
                await remember_ai_move_fall_progress(db, session, combat, owner, request, moved)
    response = {'action': 'reaction', 'reaction_type': 'feather_fall', 'reaction_resolved': True,
        'pending_reaction_id': window.pending_snapshot.get('pending_reaction_id'), 'actor_id': window.caster_id,
        'target_id': snapshot['event']['target_id'],
        'reaction_prompt': None, 'pending_counterspell': False, 'pending_movement': False,
        'pending_damage': False, 'pending_defense': False,
        'cancelled': True, 'narration': '原羽落术已失效，保留已支付的法术位和反应。'}
    if snapshot['version'] == 2 or ai_parent or cast.get('drag_origin'):
        fields = ('target_ids', 'target_names') if snapshot['version'] == 2 else ()
        response['reaction_effect'] = {**feather_fall_payment_summary(payment, *fields),
            'outcome': 'cancelled', 'feather_fall_descents': []}
        if cast.get('automatic_enemy') and (snapshot['version'] == 2 or response['target_id'] != window.caster_id):
            response['reaction_effect'].update(caster_id=window.caster_id, target_ids=selected)
    if include_movement and moved is not None:
        response.update(combat_over=closed, pending_save=False, pending_concentration=False, combat=None,
            movement_result=moved)
        if closed:
            _close_child_receipts(session, window, frame, moved)
    return response


def _close_child_receipts(session, window, frame, moved):
    flags = {key: moved[key] for key in ('reaction_prompt', 'pending_movement', 'pending_counterspell',
        'pending_defense', 'pending_damage', 'pending_save', 'pending_concentration', 'combat_over', 'combat')}
    paid_key = (window.cast_state.get('origin') or {}).get('receipt_key')
    for child in frame.get('child_receipts') or []:
        if child['key'] == paid_key:
            continue
        row = combat_receipt(session, child['key'])
        if not row or not row.response:
            continue
        if (row.combat_id != window.combat_id or row.actor_character_id != child['actor_id']
                or row.fingerprint != combat_command_fingerprint(child['payload'])):
            raise HTTPException(409, '原坠落反应回执已改变，请刷新。')
        answer = {**row.response, **flags, 'movement_result': deepcopy(moved)}
        effect = answer.get('reaction_effect') or {}
        if (window.cast_state.get('drag_origin') and effect.get('type') == 'feather_fall'
                and effect.get('outcome') == 'countered'):
            answer['narration'] = f"羽落术已被反制。{moved['narration']}"
        remember_combat_response(session, key=child['key'], combat_id=window.combat_id,
            actor_id=child['actor_id'], payload=child['payload'], response=answer,
            follow_spell_receipt=row.follow_spell_receipt)



def discard_spent_move_counter_prompts(response, window):
    """Keep consumed choices out of ordinary Feather Fall receipt snapshots."""
    if window.cast_state.get('parent_kind') != KIND or window.cast_state.get('automatic_enemy'):
        return
    spent_choices = {(choice['event_id'], choice['actor_id']) for choice in window.choices}
    if not spent_choices:
        return

    def spent(prompt):
        return (isinstance(prompt, dict) and prompt.get('instant_spell_id') == window.pending_spell_id
            and (prompt.get('pending_reaction_id'), prompt.get('reactor_character_id')) in spent_choices)

    def clear_turn_state(state):
        if isinstance(state, dict) and spent(state.get('pending_spell_reaction')):
            state.pop('pending_spell_reaction')

    for view in (response, response.get('movement_result') or {}):
        clear_turn_state(view.get('turn_state'))
        clear_turn_state(view.get('caster_turn_state'))
        board = view.get('combat')
        if isinstance(board, dict):
            if spent(board.get('reaction_prompt')):
                board.update(reaction_prompt=None, player_can_react=False)
            for state in (board.get('turn_states') or {}).values():
                clear_turn_state(state)


def refresh_replayed_move_counter_prompts(session, combat_id, response):
    """Clean old saved snapshots on read while the original stack is still active."""
    prompt = response.get('reaction_prompt') or (response.get('movement_result') or {}).get('reaction_prompt') or {}
    if not prompt.get(FLAG):
        return
    window = windows(session).get(prompt.get('instant_spell_id'))
    if window and window.combat_id == combat_id:
        discard_spent_move_counter_prompts(response, window)


async def continue_cast(db, session, combat, window):
    if window.cast_state.get('automatic_enemy'):
        from services.enemy_move_feather_fall_service import continue_enemy_fall
        with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
            return await continue_enemy_fall(db, session, combat, window)

    from api.combat.schemas import ReactionRequest
    from services.character_control_service import character_operator
    from services.combat_fall_move_service import complete_paid_fall
    from services.combat_move_continuation_service import (
        finish_movement_reaction, refresh_ordinary_move_counter_receipts,
    )

    cast = window.cast_state
    origin = cast['origin']
    caster = await db.get(Character, window.caster_id)
    if window.reactor_id:
        public = await counter_prompt(db, session, combat, window)
        await refresh_ordinary_move_counter_receipts(db, session, combat, window, public, cast['movement_owner_id'])
        response = deepcopy(combat_receipt(session, origin['receipt_key']).response)
    elif not caster or not matches(session, combat, window) or cast.get('closing_combat'):
        response = await _cancel(db, session, combat, window)
    else:
        request = ReactionRequest(**origin['payload'])

        async def resume(_session_id, _request, _db, _user_id):
            return await complete_paid_fall(db, session, combat, caster, request, window)

        operator = await character_operator(db, session, caster)
        with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
            await finish_movement_reaction(db, session_id=str(session.id), req=request,
                user_id=operator or session.host_user_id or session.user_id, resolve_reaction=resume,
                saved_defense_owner=cast['movement_owner_id'])
        # The movement wrapper returns a primary viewer's projection. The saved
        # parent still has the actual next choice for its own authorized reactor.
        response = deepcopy(combat_receipt(session, origin['receipt_key']).response)
    remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
        actor_id=window.caster_id, payload=origin['payload'], response=response)
    return response, CombatUpdate(**response)


def group_feather_selection(req, pending):
    """Older client requests use the first eligible member of the offered group."""
    from services.feather_fall_service import FeatherFallError

    offered = [row['id'] for row in pending.get('falling_targets', [])]
    selected = req.feather_fall_target_ids if req.feather_fall_target_ids is not None else offered[:1]
    if not selected or not set(selected).issubset(offered):
        raise FeatherFallError('请选择原羽落反应中可选的坠落者。')
    return selected


async def begin_nested_fall_spell(db, session, combat, caster, req, pending, fall, target, *, parent):
    """Pay the new reaction before the caller binds and advances its parent."""
    from services.combat_fall_move_service import group_fall_snapshot, group_fall_targets
    from services.combat_feather_fall_service import begin_combat_feather_fall, prepare_combat_feather_fall
    from services.combat_reaction_spell_timing_service import record_reaction_spell, require_reaction_spell_timing
    from services.feather_fall_service import FeatherFallError
    from services.spell_component_service import session_component_others

    caster_id = str(caster.id)
    require_reaction_spell_timing(combat, caster_id, get_turn_state(combat, caster_id))
    try:
        if pending.get('boss_fall_group'):
            targets = await group_fall_targets(db, session, pending)
            snapshot = group_fall_snapshot(session, combat, pending, targets)
            selected = group_feather_selection(req, pending)
            cast_id = snapshot['cast_id']
        else:
            targets = [target]
            snapshot = prepare_combat_feather_fall(session, combat, fall, targets)
            selected, cast_id = [fall['target_id']], fall['id']
        payment = begin_combat_feather_fall(session, combat, caster, snapshot, selected,
            cast_id=cast_id, target_entities=targets,
            component_others=await session_component_others(db, session), metamagic=getattr(req, 'metamagic', None),
            feather_fall_source=getattr(req, 'feather_fall_source', None),
            spell_slot_level=getattr(req, 'spell_slot_level', None))
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    state = get_turn_state(combat, caster_id)
    record_reaction_spell(combat, caster_id, state)
    save_turn_state(combat, caster_id, state)
    return begin_paid_window(session, combat, caster, req, pending, payment, snapshot, parent=parent)


def finish_nested_fall_spell(db, session, combat, caster, window, fall, target, *, targets=None):
    """Settle the already paid spell after the parent has validated the drop."""
    from services.combat_feather_fall_service import (cancel_combat_feather_fall_payment,
        feather_fall_payment_summary, finish_combat_feather_fall)
    from services.feather_fall_service import FeatherFallError

    snapshot, payment = window.cast_state['fall_snapshot'], window.cast_state['payment']
    cast_id, selected = nested_feather_payment_identity(snapshot, payment)
    try:
        if snapshot.get('event') != fall:
            raise FeatherFallError('原羽落事件已改变，请刷新。')
        if window.outcome == 'cancelled':
            cancel_combat_feather_fall_payment(session, combat, cast_id, window.caster_id,
                snapshot, selected, payment)
            effect = {'outcome': 'cancelled', 'feather_fall_descents': [],
                **feather_fall_payment_summary(payment)}
        else:
            effect = finish_combat_feather_fall(session, combat, caster, snapshot, selected,
                cast_id=cast_id, target_entities=targets if targets is not None else [target],
                payment=payment, countered=window.outcome == 'countered')
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    finish_window(db, session, combat, window)
    if window.events or window.choices:
        effect.update(outcome=window.outcome, counterspell_events=deepcopy(window.events))
    return effect
