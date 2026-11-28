"""Resolve Counterspell while a paid movement-hit push is paused mid-fall."""
from contextlib import nullcontext
from copy import deepcopy

from fastapi import HTTPException

from models import Character, CombatState
from schemas.ws_events import CombatUpdate
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_movement_frame_service import movement_frame, save_movement_frame, take_movement_frame
from services.enemy_feather_fall_counterspell_service import (
    begin_enemy_fall_window, enemy_fall_window_matches, finish_enemy_fall_spell,
    open_enemy_fall_counter, require_enemy_fall_payment,
)
from services.instant_counterspell_service import advance, matches, save, windows
from services.move_feather_fall_counterspell_service import (
    begin_paid_window, counter_prompt as project_counter_prompt, finish_window, require_waiting_receipt,
)
from services.state_revision_service import COMBAT_BATCH_KEY, atomic_combat_batch


KIND = 'linked_pushing_feather_fall'
FLAG = 'linked_pushing_feather_fall_counterspell'
counter_prompt = project_counter_prompt
_BOUND = 'enemy_fall_linked_receipts'
_AI_BOUND = 'enemy_fall_linked_ai_opening'
_STALE = '原反应攻击、推离或坠落回执已改变，请刷新。'


def _step_stamp(frame):
    attack, progress = frame['pending'], frame['progress']
    return combat_command_fingerprint({
        'source': frame['source'], 'plan': progress['plan'], 'cursor': progress['cursor'],
        'origin': frame['origin'], 'attack_roll': attack['attack_roll'],
        'maneuver': attack['maneuver'], 'maneuver_damage': attack['maneuver_damage'],
    })


def _save_wait(combat, owner, frame, window, prompt=None):
    frame['progress']['fall_wait'] = window.pending_spell_id
    if prompt is not None:
        frame['prompt'] = deepcopy(prompt)
    save_movement_frame(combat, owner, frame)


async def stage(db, *, session, combat, caster, req, pending, payment, snapshot):
    from services.combat_linked_pushing_fall_service import require_linked_pushing_fall

    _, frame = require_linked_pushing_fall(combat, pending)
    owner = pending['movement_owner_id']
    window = begin_paid_window(session, combat, caster, req, pending, payment, snapshot, parent={
        'parent_kind': KIND, 'movement_owner_id': owner, 'step_stamp': _step_stamp(frame),
    })
    _save_wait(combat, owner, frame, window)
    await advance(db, session, combat, window)
    if window.reactor_id:
        _, frame = require_linked_pushing_fall(combat, pending, wait_id=window.pending_spell_id)
        _save_wait(combat, owner, frame, window, await counter_prompt(db, session, combat, window))
    return window


async def _begin_enemy_linked_window(db, session, combat, target, event, *, attack_id, depth,
        countered_casters=(), prior_receipts=()):
    owner = event['target_id']
    return await begin_enemy_fall_window(db, session, combat, target, event,
        pending={'movement_owner_id': owner, 'target_id': owner}, parent={
            'parent_kind': KIND, 'movement_owner_id': owner, 'movement_depth': depth,
            'attack_id': attack_id, 'opening': True, 'movement_family': 'linked_pushing',
            'countered_casters': list(countered_casters), 'previous_fall_receipts': deepcopy(list(prior_receipts))},
        allow_ally=True, declined=countered_casters)


def _fall_choice_receipts(window):
    receipts = {entry['key']: entry for entry in window.cast_state.get('previous_fall_receipts', ())}
    for choice in window.choices:
        key = f"reaction:{choice['event_id']}"
        receipts[key] = {'key': key, 'actor_id': choice['actor_id'], 'payload': deepcopy(choice['payload'])}
    return list(receipts.values())


async def _retry_countered_enemy_fall(db, session, combat, target, event, frame, window, effect):
    owner = event['target_id']
    last_effect = effect
    while window.outcome == 'countered':
        cast = window.cast_state
        countered = (*cast.get('countered_casters', ()), window.caster_id)
        backup = await _begin_enemy_linked_window(db, session, combat, target, event,
            attack_id=cast['attack_id'], depth=cast['movement_depth'], countered_casters=countered,
            prior_receipts=_fall_choice_receipts(window))
        if backup is None:
            break
        backup.cast_state['step_stamp'] = _step_stamp(frame)
        _save_wait(combat, owner, frame, backup)
        settled, prompt = await open_enemy_fall_counter(db, session, combat, target, backup)
        if prompt:
            _save_wait(combat, owner, frame, backup, prompt)
            return last_effect, prompt
        last_effect, window = settled, backup
    return last_effect, None


async def stage_enemy_linked_fall(db, session, combat, pending, progress, target, event):
    from services.combat_linked_pushing_hazard_service import linked_ai_push_parent
    from services.combat_pushing_move_continuation_service import pause_pushing

    attack = pending.get('attack_origin') or {}
    if linked_ai_push_parent(combat, pending, borrowed=True) is None:
        return None, None
    owner = event['target_id']
    depth = attack['movement_depth'] + 1
    window = await _begin_enemy_linked_window(db, session, combat, target, event,
        attack_id=pending['pending_attack_id'], depth=depth)
    if window is None:
        return None, None
    previously_pending = progress['result'].get('pending_movement', False)
    progress.update(fall_event=deepcopy(event), fall_wait=window.pending_spell_id)
    progress['result']['pending_movement'] = True
    pause_pushing(combat, pending, progress, {'instant_spell_id': window.pending_spell_id})
    frame = movement_frame(combat, owner, depth)
    window.cast_state['step_stamp'] = _step_stamp(frame)
    effect, prompt = await open_enemy_fall_counter(db, session, combat, target, window)
    if not prompt and effect['outcome'] == 'countered':
        effect, prompt = await _retry_countered_enemy_fall(db, session, combat, target, event, frame, window, effect)
    if prompt is None:
        take_movement_frame(combat, owner, depth)
        progress.pop('fall_event')
        progress.pop('fall_wait')
        progress['result']['pending_movement'] = previously_pending
    return effect, prompt


def _enemy_parent(combat, window):
    from services.combat_fall_move_service import _matches_drop
    from services.combat_linked_pushing_fall_service import require_enemy_linked_fall
    from services.combat_linked_pushing_hazard_service import linked_ai_push_parent

    cast = window.cast_state
    owner, depth = cast.get('movement_owner_id'), cast.get('movement_depth')
    event = (cast.get('fall_snapshot') or {}).get('event') or {}
    if (cast.get('parent_kind') != KIND or depth != 1 or not owner or event.get('target_id') != owner
            or window.pending_snapshot != {'movement_owner_id': owner, 'target_id': owner}
            or not enemy_fall_window_matches(combat, window, event, allow_ally=True)):
        return None
    opening = cast.get('opening') is True
    try:
        if opening:
            frame = movement_frame(combat, owner, depth)
            if (not frame or frame['progress'].get('fall_wait') != window.pending_spell_id
                    or frame['progress'].get('fall_event') != event
                    or (combat.entity_positions or {}).get(owner) != event['position']
                    or not _matches_drop(combat, event)):
                return None
        else:
            saved, frame = require_enemy_linked_fall(combat, owner, depth, window.pending_spell_id)
            if saved != event:
                return None
        root = linked_ai_push_parent(combat, frame['pending'], borrowed=opening)
        if (root is None or frame['source']['pending_attack_id'] != cast.get('attack_id')
                or _step_stamp(frame) != cast.get('step_stamp')):
            return None
    except (HTTPException, KeyError, TypeError, ValueError):
        return None
    return event, (frame, *root)


def _parent(combat, window):
    from services.combat_linked_pushing_fall_service import require_linked_pushing_fall

    cast, pending = window.cast_state, window.pending_snapshot
    payload = (cast.get('origin') or {}).get('payload') or {}
    spell = window.stack[0]
    if (combat is None or window.engine != 'defense' or cast.get('parent_kind') != KIND
            or window.combat_id != str(combat.id) or pending.get('movement_owner_id') != cast.get('movement_owner_id')
            or pending.get('reactor_character_id') != window.caster_id
            or payload.get('reaction_type') != 'feather_fall' or payload.get('character_id') != window.caster_id
            or payload.get('pending_reaction_id') != pending.get('pending_reaction_id')
            or spell.caster_id != window.caster_id or spell.side != 'party' or spell.spell_name != '羽落术'
            or spell.spell_level != (cast.get('payment') or {}).get('slot_level_number')):
        return None
    try:
        event, frame = require_linked_pushing_fall(combat, pending, wait_id=window.pending_spell_id)
        stamp = _step_stamp(frame)
    except (HTTPException, KeyError, ValueError):
        return None
    if (event != (cast.get('fall_snapshot') or {}).get('event') or frame['turn_token'] != window.turn_token
            or stamp != cast.get('step_stamp')):
        return None
    return event, frame


def parent_matches(combat, window):
    if window.cast_state.get('automatic_enemy'):
        return _enemy_parent(combat, window) is not None
    return _parent(combat, window) is not None


def owns_counter_request(session, state, req):
    pending = state.get('pending_spell_reaction') or {}
    if not pending.get(FLAG) or pending.get('pending_reaction_id') != req.pending_reaction_id:
        return False
    window = windows(session).get(pending.get('instant_spell_id'))
    return bool(window and window.cast_state.get('parent_kind') == KIND)


def is_bound_enemy_fall_wait(combat, owner, prompt):
    frame = movement_frame(combat, owner, 1) or {}
    progress = frame.get('progress') or {}
    return (prompt.get('movement_owner_id') == owner and bool(progress.get(_BOUND))
        and progress.get('fall_wait') == prompt.get('instant_spell_id'))


def bind_linked_enemy_fall(session, combat, prompt):
    from services.combat_linked_pushing_hazard_service import linked_push_ai_opening_digest, linked_push_origin_records

    window = windows(session).get((prompt or {}).get('instant_spell_id'))
    if not (window and window.cast_state.get('parent_kind') == KIND and window.cast_state.get('automatic_enemy')):
        return
    saved = _enemy_parent(combat, window)
    if saved is None:
        raise HTTPException(409, _STALE)
    _, parent = saved
    origins, digest = linked_push_origin_records(session, combat, window, parent, bound=False,
        stamp_key=_BOUND, bind_ready_declaration=True)
    if window.caster_id != window.cast_state['movement_owner_id']:
        keys = [origin['key'] for origin in origins if not origin['key'].startswith('ready:')]
        if window.cast_state.setdefault('linked_wait_receipt_keys', keys) != keys:
            raise HTTPException(409, _STALE)
        save(session, window)
    ai = linked_push_ai_opening_digest(session, combat, window, parent)
    frame = parent[0]
    progress = frame['progress']
    if progress.setdefault(_BOUND, digest) != digest or progress.setdefault(_AI_BOUND, ai) != ai:
        raise HTTPException(409, _STALE)
    save_movement_frame(combat, window.cast_state['movement_owner_id'], frame)


async def require_origin_receipt(db, session, window, *, combat):
    from api.combat.schemas import MoveRequest, ReactionRequest
    from services.combat_evasive_service import move_command_payload
    from services.combat_feather_fall_service import require_combat_feather_fall_payment
    from services.combat_reaction_command_service import reaction_command_payload
    from services.combat_linked_pushing_fall_service import require_linked_pushing_parent
    from services.feather_fall_service import FeatherFallError

    if window.cast_state.get('automatic_enemy'):
        from services.combat_linked_pushing_hazard_service import linked_push_ai_opening_digest, linked_push_origin_records
        from services.ready_weapon_shield_counterspell_service import _require_movement_receipts

        saved = _enemy_parent(combat, window)
        if saved is None or window.cast_state.get('opening'):
            raise HTTPException(409, _STALE)
        _, linked = saved
        frame = linked[0]
        origins, _ = linked_push_origin_records(session, combat, window, linked,
            stamp_key=_BOUND, bind_ready_declaration=True)
        if window.caster_id != window.cast_state['movement_owner_id']:
            from services.combat_ai_move_continuation_service import require_ai_move_fall_parent

            keys = [origin['key'] for origin in origins if not origin['key'].startswith('ready:')]
            owner = window.cast_state['movement_owner_id']
            if (window.cast_state.get('linked_wait_receipt_keys') != keys
                    or require_ai_move_fall_parent(session, combat, owner, linked[1]) is None):
                raise HTTPException(409, _STALE)
        if frame['progress'].get(_AI_BOUND) != linked_push_ai_opening_digest(session, combat, window, linked):
            raise HTTPException(409, _STALE)
        source = await db.get(Character, frame['source']['owner_id'])
        if source is None or str(source.session_id) != str(session.id):
            raise HTTPException(409, _STALE)
        _require_movement_receipts(session, window.combat_id, window.cast_state.get('previous_fall_receipts', ()))
        require_enemy_fall_payment(session, combat, window)
        return
    parent = _parent(combat, window)
    if parent is None:
        raise HTTPException(409, '原反应攻击推离的位置或回合已改变，请刷新。')
    event, frame = parent
    cast = window.cast_state
    origin = cast['origin']
    if origin['receipt_key'] != f"reaction:{window.pending_snapshot['pending_reaction_id']}":
        raise HTTPException(409, '原反应攻击推离的羽落术反应已改变，请刷新。')
    require_waiting_receipt(session, window, origin['receipt_key'], window.caster_id, origin['payload'])
    chain = await require_linked_pushing_parent(db, session, combat, cast['movement_owner_id'], frame)
    root_owner, root = chain[-1]
    paid_id = frame['pending']['attack_origin'].get('_paid_pushing_reaction_id')
    if paid_id:
        paid = combat_receipt(session, f'reaction:{paid_id}')
        if (paid.response.get('reaction_prompt') or {}).get('instant_spell_id') != window.pending_spell_id:
            raise HTTPException(409, '原反应攻击的反制回执已经改变，请刷新。')
    source = root.get('source') or {}
    if source.get('kind') == 'maneuver':
        request = ReactionRequest(**source['request'])
        require_waiting_receipt(session, window, f'reaction:{request.pending_reaction_id}',
            root_owner, reaction_command_payload(request))
        attack = source['prompt']['pending_attack_id']
        if combat_receipt(session, f'damage:{attack}'):
            require_waiting_receipt(session, window, f'damage:{attack}', source['prompt']['source_id'],
                {'pending_attack_id': attack})
    elif root.get('kind') == 'normal':
        request = MoveRequest(**root['request'])
        if request.request_id:
            require_waiting_receipt(session, window, f'move:{request.request_id}', root_owner, move_command_payload(request))
    try:
        payment = require_combat_feather_fall_payment(session, combat, event['id'], window.caster_id,
            cast['fall_snapshot'], [event['target_id']], cast['payment'])
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    if payment.get('outcome') is not None:
        raise HTTPException(409, '原羽落术费用已结算，请刷新。')


async def require_waiting_ally_linked_replay(db, session, key, response):
    prompt = response.get('reaction_prompt') or {}
    wait_id = prompt.get('instant_spell_id')
    active = windows(session)
    window = next((candidate for candidate in active.values()
        if candidate.cast_state.get('parent_kind') == KIND and candidate.cast_state.get('automatic_enemy')
        and (candidate.cast_state.get('ally_caster_position')
            or candidate.caster_id != candidate.pending_snapshot.get('target_id'))
        and (key in (candidate.cast_state.get('linked_wait_receipt_keys') or [])
            or candidate.pending_spell_id == wait_id)), None)
    if window:
        if not prompt.get(FLAG) or wait_id != window.pending_spell_id:
            raise HTTPException(409, _STALE)
        combat = await db.get(CombatState, window.combat_id)
        await require_origin_receipt(db, session, window, combat=combat)
    elif prompt.get(FLAG) and wait_id not in active:
        raise HTTPException(409, _STALE)


async def _continue_enemy(db, session, combat, window):
    from api.combat.schemas import ReactionRequest
    from services.character_control_service import character_operator
    from services.combat_ai_exit_receipt_service import remember_ai_exit
    from services.combat_ai_move_continuation_service import finish_ai_move_fall_turn, paused_ai_move
    from services.combat_linked_pushing_fall_service import finish_enemy_linked_fall
    from services.combat_linked_pushing_hazard_service import close_linked_push_wait
    from services.combat_movement_actor_service import load_movement_actor
    from services.combat_move_continuation_service import refresh_ordinary_move_counter_receipts
    from services.combat_reaction_move_continuation_service import finish_reaction_move_child
    from services.state_revision_service import combat_revision_after_commit

    owner = window.cast_state['movement_owner_id']
    target = await load_movement_actor(db, session, owner)
    response = {'action': 'reaction', 'actor_id': window.caster_id, 'target_id': owner, 'combat_id': window.combat_id,
        'combat_revision': combat_revision_after_commit(db, session), 'attack_roll_resumed': True}
    if window.cast_state.get('closing_combat'):
        saved = _enemy_parent(combat, window)
        window.outcome = 'cancelled'
        effect = finish_enemy_fall_spell(db, session, combat, window, None)
        response.update(reaction_effect=effect, narration='原反应攻击的羽落术已失效，保留已支付费用。')
        response = close_linked_push_wait(session, combat, window, response, owner_id=owner, wait_key='fall_wait')
        if saved and isinstance(target, dict):
            move = combat_receipt(session, f'move:{saved[1][2].request_id}')
            if move and move.response and move.combat_id == window.combat_id and move.actor_character_id == owner:
                terminal = paused_ai_move(combat, target,
                    {**move.response, 'combat_over': True, 'cancelled': True, 'reaction_prompt': None})
                finish_ai_move_fall_turn(session, combat, owner, window.turn_token, terminal)
                remember_ai_exit(session, combat, owner, window.turn_token, terminal)
        return response
    saved = _enemy_parent(combat, window)
    if not saved or not matches(session, combat, window):
        raise HTTPException(409, _STALE)
    event, (frame, _, _) = saved
    if window.reactor_id:
        prompt = await counter_prompt(db, session, combat, window)
        _save_wait(combat, owner, frame, window, prompt)
        await refresh_ordinary_move_counter_receipts(db, session, combat, window, prompt, owner)
        return {**response, 'reaction_prompt': prompt, 'pending_movement': True, 'pending_counterspell': True,
            'pending_defense': True, 'pending_damage': True, 'entity_positions': deepcopy(combat.entity_positions),
            'narration': '敌方已支付羽落术费用，等待反制。'}
    if not window.choices:
        raise HTTPException(409, _STALE)
    req = ReactionRequest.model_validate(window.choices[-1]['payload'])
    observer = await db.get(Character, req.character_id)
    if observer is None or str(observer.session_id) != str(session.id):
        raise HTTPException(409, _STALE)
    if window.outcome != 'cancelled' and not isinstance(target, dict):
        raise HTTPException(409, _STALE)
    effect = finish_enemy_fall_spell(db, session, combat, window, target)
    effective, prompt = await _retry_countered_enemy_fall(db, session, combat, target, event, frame, window, effect)
    if prompt:
        await refresh_ordinary_move_counter_receipts(db, session, combat, window, prompt, owner)
        bind_linked_enemy_fall(session, combat, prompt)
        return {**response, 'reaction_effect': effect, 'reaction_prompt': prompt,
            'pending_movement': True, 'pending_counterspell': True, 'pending_defense': True, 'pending_damage': True,
            'entity_positions': deepcopy(combat.entity_positions),
            'narration': '原羽落术被反制，等待下一位施法者的羽落术结算。'}
    receipts = {item['key']: item for item in [*frame.get('bound_parent_receipts', ()), *_fall_choice_receipts(window)]}
    frame['bound_parent_receipts'] = list(receipts.values())

    async def settle(_session_id, _req, _db, _user_id):
        return await finish_enemy_linked_fall(db, session, combat, event, frame, effect=effective,
            previous_effect=effect if effective is not effect else None)

    settled = await finish_reaction_move_child(db, session=session, combat=combat, frame=frame,
        owner_id=owner, req=req, user_id=await character_operator(db, session, observer) or str(session.user_id),
        resolve_reaction=settle, saved_defense=True, publish=False)
    if settled.get('combat_over') and isinstance(target, dict):
        remember_ai_exit(session, combat, owner, window.turn_token,
            paused_ai_move(combat, target, settled['movement_result']))
    return settled


async def continue_cast(db, session, combat, window):
    if window.cast_state.get('automatic_enemy'):
        response = await _continue_enemy(db, session, combat, window)
        return response, CombatUpdate(**response)

    from api.combat.schemas import ReactionRequest
    from services.character_control_service import character_operator
    from services.combat_feather_fall_service import cancel_combat_feather_fall_payment
    from services.combat_move_continuation_service import finish_movement_reaction
    from services.combat_linked_pushing_fall_service import complete_paid_linked_pushing_fall
    from services.hazard_absorb_counterspell_service import refresh_waiting_receipts

    cast = window.cast_state
    origin = cast['origin']
    caster = await db.get(Character, window.caster_id)
    if not caster or not matches(session, combat, window) or cast.get('closing_combat'):
        snapshot = cast['fall_snapshot']
        event = snapshot['event']
        window.outcome = 'cancelled'
        cancel_combat_feather_fall_payment(session, combat, event['id'], window.caster_id,
            snapshot, [event['target_id']], cast['payment'])
        finish_window(db, session, combat, window)
        response = {**deepcopy(combat_receipt(session, origin['receipt_key']).response),
            'reaction_prompt': None, 'pending_counterspell': False, 'pending_defense': False,
            'pending_damage': False, 'pending_movement': False, 'cancelled': True,
            'narration': '原反应攻击推离的羽落术已失效，保留已支付的法术位和反应。'}
    elif window.reactor_id:
        _, frame = _parent(combat, window)
        prompt = await counter_prompt(db, session, combat, window)
        _save_wait(combat, cast['movement_owner_id'], frame, window, prompt)
        refresh_waiting_receipts(session, window, prompt)
        response = deepcopy(combat_receipt(session, origin['receipt_key']).response)
    else:
        request = ReactionRequest(**origin['payload'])

        async def resume(_session_id, _request, _db, _user_id):
            return await complete_paid_linked_pushing_fall(db, session=session, combat=combat,
                caster=caster, req=request, window=window)

        operator = await character_operator(db, session, caster)
        with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
            await finish_movement_reaction(db, session_id=str(session.id), req=request,
                user_id=operator or session.host_user_id or session.user_id, resolve_reaction=resume,
                saved_defense_owner=cast['movement_owner_id'])
        response = deepcopy(combat_receipt(session, origin['receipt_key']).response)
    remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
        actor_id=window.caster_id, payload=origin['payload'], response=response)
    return response, CombatUpdate(**response)
