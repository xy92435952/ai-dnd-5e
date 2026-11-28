"""AI movement uses ordinary routes and resumes its saved action decision."""
from copy import deepcopy
from uuid import uuid4
from fastapi import HTTPException

from services.combat_command_service import (
    combat_command_fingerprint, combat_receipt, remember_combat_response, replay_combat_response,
)
from services.combat_death_save_service import turn_token
from services.combat_evasive_service import move_command_payload
from services.combat_movement_actor_service import movement_value
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state, save_turn_state


_FALL_BINDING = 'ordinary_fall_receipt'
_FALL_HANDOFF = 'ordinary_fall_handoff'
_STALE_FALL = '原AI移动的坠落等待或回执已改变，请刷新。'


def ai_move_fall_receipt_key(combat_id, token):
    return f'ai-move-fall:{combat_id}:{token}'


def _turn_payload(combat_id, token):
    return {'combat_id': str(combat_id), 'expected_turn_token': token}


def _same_prompt(left, right):
    return bool(left and right and left.get('pending_reaction_id') and all(
        left.get(key) == right.get(key) for key in ('pending_reaction_id', 'reactor_character_id',
            'trigger', 'instant_spell_id')))


def ready_wave_fall_wait(combat, owner_id, prompt):
    if not prompt.get('area_push_feather_fall_counterspell'):
        return False
    target = prompt.get('movement_owner_id')
    child = movement_frame(combat, target, 1) if target else None
    if (not child or child.get('kind') != 'area_push' or child.get('phase') != 'hazard'
            or (child.get('source') or {}).get('family') != 'area_ready'
            or not _same_prompt(child.get('prompt'), prompt)):
        return False
    ready = child['cast_state']['origin']['ready_action']
    return ready.get('_movement_owner_id') == owner_id and ready.get('_movement_depth') == 0


def _held_ready_move(combat, owner_id, frame, prompt):
    from services.combat_ready_trigger_service import FRAME, PROMPT

    if prompt.get('trigger') != 'readied_move' or prompt.get('movement_owner_id') != owner_id:
        return False
    reactor = prompt.get('reactor_character_id')
    state = get_turn_state(combat, reactor)
    decision = state.get(FRAME) or {}
    context = decision.get('context') or {}
    ready = context.get('ready') or {}
    entries = frame.get('ready_actions') or []
    entry = entries[-1] if entries else {}
    return bool(frame.get('route') and entry.get('awaiting_attack') and entry.get('actor_id') == reactor
        and _same_prompt(state.get(PROMPT), prompt) and decision.get('pending_reaction_id') == prompt['pending_reaction_id']
        and context.get('turn_token') == frame.get('turn_token')
        and ready.get('action_type') == 'move' and ready.get('ready_declaration_origin')
        and ready.get('_movement_owner_id') == owner_id and ready.get('_movement_depth') == 0)


def is_pending_ai_move(combat, owner_id, request_id):
    state = get_turn_state(combat, owner_id)
    movement = (state.get('ai_attack_continuation') or {}).get('movement') or {}
    return bool(request_id and movement.get('request_id') == request_id and movement.get('completed') is False)


def _linked_ready_fall_wait(combat, owner_id, prompt):
    if not prompt.get('reaction_move_feather_fall_counterspell'):
        return False
    from services.combat_linked_pushing_ready_service import linked_ready_move_push_parent

    carrier = prompt.get('movement_owner_id')
    child = movement_frame(combat, carrier, 2) if carrier else None
    if not child or child.get('fall_wait') != prompt.get('instant_spell_id'):
        return False
    linked = linked_ready_move_push_parent(combat, child)
    return bool(linked and linked[2].entity_id == owner_id)


def _fall_wait(combat, owner_id, req, prompt):
    """Identify the authored fall or Ready release holding the original movement."""
    frame = movement_frame(combat, owner_id, 0) or {}
    if (not prompt or frame.get('kind') is not None
            or (frame.get('request') or {}).get('request_id') != req.request_id):
        return False
    if _linked_ready_fall_wait(combat, owner_id, prompt):
        return True
    if frame.get('phase') in {'ready', 'opportunity'} and prompt.get('linked_pushing_feather_fall_counterspell'):
        from services.linked_pushing_feather_fall_counterspell_service import is_bound_enemy_fall_wait

        return is_bound_enemy_fall_wait(combat, owner_id, prompt)
    if frame.get('phase') == 'ready':
        return ready_wave_fall_wait(combat, owner_id, prompt) or _held_ready_move(combat, owner_id, frame, prompt)
    if frame.get('phase') != 'hazard':
        return False
    wait_id = frame.get('fall_wait')
    if prompt.get('trigger') == 'fall_damage':
        return bool(prompt.get('movement_owner_id') == owner_id and wait_id
            and wait_id == prompt.get('pending_reaction_id'))
    if prompt.get('move_feather_fall_counterspell'):
        return bool(prompt.get('movement_owner_id') == owner_id and wait_id
            and wait_id == prompt.get('instant_spell_id'))
    pending = get_turn_state(combat, prompt.get('reactor_character_id')).get('pending_indomitable') or {}
    hazard = pending.get('continuation') or {}
    return bool(pending.get('pending_reaction_id') == prompt.get('pending_reaction_id')
        and hazard.get('source') == 'ordinary_move' and hazard.get('hazard_concentration')
        and hazard.get('movement_owner_id') == owner_id and hazard.get('movement_request_id') == req.request_id
        and (hazard.get('completed_hazard') or {}).get('trigger') == 'fall_damage')


def _move_receipt(session, combat, owner_id, req):
    record = combat_receipt(session, f'move:{req.request_id}')
    if (not record or not record.response or record.actor_character_id != owner_id
            or record.combat_id != str(combat.id) or req.entity_id != owner_id
            or req.combat_id != str(combat.id)
            or record.fingerprint != combat_command_fingerprint(move_command_payload(req))):
        raise HTTPException(409, _STALE_FALL)
    return record


def require_ai_move_fall_parent(session, combat, owner_id, frame, *, require_frame_stamp=False):
    """Verify the paid AI turn and original movement before resolving a child."""
    from api.combat.schemas import MoveRequest

    state = get_turn_state(combat, owner_id)
    ai_move = (state.get('ai_attack_continuation') or {}).get('movement') or {}
    binding = ai_move.get(_FALL_BINDING)
    combat_id, token = str(combat.id), turn_token(combat)
    record = combat_receipt(session, ai_move_fall_receipt_key(combat_id, token))
    if not binding and (not record or (record.response or {}).get('ai_counter_complete')):
        return None
    request = frame.get('request') or {}
    if (not binding or not record or not record.response or record.actor_character_id != owner_id
            or record.combat_id != combat_id or frame.get('kind') is not None or frame.get('turn_token') != token
            or request.get('expected_turn_token') != token or request.get('request_id') != ai_move.get('request_id')
            or not request.get('request_id') or record.response.get('actor_id') != owner_id
            or not record.response.get('pending_movement')):
        raise HTTPException(409, _STALE_FALL)
    replay_combat_response(record, _turn_payload(combat_id, token))
    move_record = _move_receipt(session, combat, owner_id, MoveRequest(**request))
    if (require_frame_stamp and binding.get('move_frame') != combat_command_fingerprint(frame)
            or binding.get('ai_response') != combat_command_fingerprint(record.response)
            or binding.get('movement_payload') != move_record.fingerprint
            or binding.get('movement_response') != combat_command_fingerprint(move_record.response)
            or not move_record.response.get('pending_movement')
            or not _same_prompt(move_record.response.get('reaction_prompt'), record.response.get('reaction_prompt'))):
        raise HTTPException(409, _STALE_FALL)
    return record


def _remember_fall_turn(session, combat, owner_id, token, result, *, move_record=None, complete=False):
    response = {**result, 'ai_counter_complete': complete}
    combat_id = str(combat.id)
    remember_combat_response(session, key=ai_move_fall_receipt_key(combat_id, token), combat_id=combat_id,
        actor_id=owner_id, payload=_turn_payload(combat_id, token), response=response)
    if move_record is not None:
        state = get_turn_state(combat, owner_id)
        binding = {
            'ai_response': combat_command_fingerprint(response),
            'movement_payload': move_record.fingerprint,
            'movement_response': combat_command_fingerprint(move_record.response),
        }
        prompt = move_record.response.get('reaction_prompt') or {}
        if prompt.get('move_feather_fall_counterspell'):
            binding['move_frame'] = combat_command_fingerprint(movement_frame(combat, owner_id, 0))
        state['ai_attack_continuation']['movement'][_FALL_BINDING] = binding
        save_turn_state(combat, owner_id, state)
    return response


def waiting_ai_move_fall(combat, owner_id, result):
    from api.combat.schemas import MoveRequest

    if not result.get('pending_movement'):
        return None
    owner_id = str(owner_id)
    frame = movement_frame(combat, owner_id, 0) or {}
    request = frame.get('request') or {}
    if request.get('request_id'):
        req = MoveRequest(**request)
        if _fall_wait(combat, owner_id, req, result.get('reaction_prompt')):
            return req
    return None


def finish_ai_move_fall_turn(session, combat, owner_id, token, result, *, waiting_move=None):
    """Bind the first wait or the terminal response of this authored-fall turn."""
    owner_id = str(owner_id)
    if waiting_move:
        move_record = _move_receipt(session, combat, owner_id, waiting_move)
        if not _same_prompt(move_record.response.get('reaction_prompt'), result.get('reaction_prompt')):
            raise HTTPException(409, _STALE_FALL)
        return _remember_fall_turn(session, combat, owner_id, token, result, move_record=move_record)
    if result.get('combat_over') or not session.combat_active or turn_token(combat) != token:
        record = combat_receipt(session, ai_move_fall_receipt_key(str(combat.id), token))
        if record:
            paid_move = ai_move_summary(record.response or {})
            result = {**{key: value for key, value in paid_move.items() if value is not None}, **result}
            result.setdefault('pending_movement', False)
            return _remember_fall_turn(session, combat, owner_id, token, result, complete=True)
    return result


def _settled_enemy_linked_fall(moved, owner_id):
    for hit in (*(moved.get('opportunity_attacks') or []), *(moved.get('ready_action_results') or [])):
        for hazard in (hit.get('maneuver_effect') or {}).get('hazards') or []:
            effect = hazard.get('feather_fall') or {}
            targets = effect.get('target_ids') or (effect.get('caster_id'),)
            if (hazard.get('trigger') == 'fall_damage' and hazard.get('target_id') == owner_id
                    and owner_id in targets and effect.get('reaction_spent')):
                return True
    return False


def _settled_ready_wave_fall(moved):
    return any(hazard.get('trigger') == 'fall_damage' and hazard.get('target_id') == target.get('target_id')
        for action in moved.get('ready_action_results') or [] if action.get('action_type') == 'spell'
        for target in action.get('target_results') or []
        for hazard in (target.get('forced_movement') or {}).get('hazards') or [])


def _settled_dragged_fall(moved, owner_id):
    drag = moved.get('grapple_drag') or {}
    targets = {row['target_id'] for row in drag.get('targets') or [] if row.get('applied') and not row.get('rescue')}
    return drag.get('actor_id') == owner_id and any(
        row.get('trigger') == 'fall_damage' and row.get('target_id') in targets
        for row in moved.get('hazard_results') or [moved.get('hazard_result') or {}])


async def remember_ai_move_fall_progress(db, session, combat, owner_id, req, moved):
    """Follow the same paid AI movement through reaction and concentration waits."""
    owner_id = str(owner_id)
    state = get_turn_state(combat, owner_id)
    parent = state.get('ai_attack_continuation') or {}
    movement = parent.get('movement') or {}
    if movement.get('request_id') != req.request_id or not req.request_id:
        return
    record = combat_receipt(session, ai_move_fall_receipt_key(str(combat.id), req.expected_turn_token))
    if not (movement.get(_FALL_BINDING) or _fall_wait(combat, owner_id, req, moved.get('reaction_prompt'))
            or _settled_enemy_linked_fall(moved, owner_id) or _settled_ready_wave_fall(moved)
            or _settled_dragged_fall(moved, owner_id)):
        return
    move_record = _move_receipt(session, combat, owner_id, req)
    move = move_record.response
    previous = record.response if record else {}
    if movement.get(_FALL_BINDING) and (not previous or record.actor_character_id != owner_id
            or record.combat_id != str(combat.id)
            or movement[_FALL_BINDING]['ai_response'] != combat_command_fingerprint(previous)):
        raise HTTPException(409, _STALE_FALL)
    actor = {'id': owner_id, 'name': previous.get('actor_name') or (move.get('movement') or {}).get('entity_name')}
    result = {**previous, **paused_ai_move(combat, actor, move)}
    for key in ('damage', 'target_id', 'target_state', 'target_new_hp', 'attack_result'):
        if key in previous:
            result[key] = previous[key]
        elif key in (parent.get('post_attack') or {}):
            result[key] = deepcopy(parent['post_attack'][key])
    pending = bool(move.get('pending_movement'))
    handoff = bool(movement.get(_FALL_HANDOFF))
    complete = handoff or bool(moved.get('combat_over')) or not session.combat_active
    result.update(pending_movement=pending, ai_turn_resumable=not (pending or complete))
    for flag in ('pending_counterspell', 'pending_defense', 'pending_damage', 'pending_save', 'pending_concentration'):
        result[flag] = bool(move.get(flag))
    prompt = move.get('reaction_prompt') or {}
    if pending and prompt.get('trigger') == 'failed_saving_throw' and _fall_wait(combat, owner_id, req, prompt):
        result.update(pending_save=True, pending_concentration=True)
    if result['ai_turn_resumable']:
        result.update(reaction_prompt=None, player_can_react=False)
    _remember_fall_turn(session, combat, owner_id, req.expected_turn_token, result,
        move_record=None if complete else move_record, complete=complete)
    if complete:
        state.pop('ai_attack_continuation', None)
        save_turn_state(combat, owner_id, state)
    return result['ai_turn_resumable']


async def recover_legacy_ready_move(db, session, combat, owner_id, frame, prompt):
    """Restore the missing receipts of an already-entered delegated Ready step."""
    from api.combat._shared import _build_combat_snapshot
    from api.combat.schemas import MoveRequest
    from services.character_roster import CharacterRoster
    from services.combat_ai_budget_service import merge_action_results
    from services.combat_ready_move_continuation_service import paused_normal_move
    from services.combat_ready_trigger_service import FRAME
    from services.enemy_ready_drag_feather_fall_service import _declaration

    if not frame or frame.get('kind') is not None or frame.get('phase') != 'ready' or not prompt:
        return None
    state = get_turn_state(combat, owner_id)
    parent = state.get('ai_attack_continuation') or {}
    saved = parent.get('movement') or {}
    request_id = saved.get('request_id')
    if not request_id or saved.get('completed') is not False or _FALL_BINDING in saved:
        return None
    token = turn_token(combat)
    key = f'move:{request_id}'
    if (combat_receipt(session, key) is not None
            or combat_receipt(session, ai_move_fall_receipt_key(combat.id, token)) is not None):
        return None
    if not _held_ready_move(combat, owner_id, frame, prompt):
        return None

    position = (combat.entity_positions or {}).get(owner_id)
    request = MoveRequest.model_validate(frame['request'])
    if (not session.combat_active or owner_id != token.split(':', 2)[-1]
            or frame.get('turn_token') != token or frame.get('origin') != position
            or request.combat_id != str(combat.id) or request.expected_turn_token != token
            or request.entity_id != owner_id or request.request_id != request_id):
        raise HTTPException(409, _STALE_FALL)
    actor = next((character for character in await CharacterRoster(db, session).party()
        if str(character.id) == owner_id), None)
    if actor is None:
        return None

    carrier = prompt['reactor_character_id']
    held = get_turn_state(combat, carrier)[FRAME]['context']['ready']
    history = _declaration(session, combat, {**held['ready_declaration_origin'], 'actor_id': carrier}, carrier)
    if any(history.get(field) != held.get(field) for field in ('target_id', 'move_from', 'move_to', 'trigger_match')):
        raise HTTPException(409, _STALE_FALL)
    summary = saved.get('result') or {}
    original = summary.get('movement') or {}
    moved = paused_normal_move(session, combat, owner_id, frame, prompt)
    if (summary.get('entity_positions') != combat.entity_positions or not original.get('pending')
            or any(original.get(field) != moved['movement'].get(field) for field in (
                'entity_id', 'from', 'to', 'attempted_to', 'movement_path', 'movement_cost', 'movement_used'))
            or summary.get('ready_action_results') != moved['ready_action_results']):
        raise HTTPException(409, _STALE_FALL)

    moved.update({name: deepcopy(value) for name, value in summary.items() if value is not None})
    moved.update(dice_result=moved['movement'], special_action=moved['movement'],
        combat=await _build_combat_snapshot(db, session, combat, viewer_character_id=owner_id),
        combat_revision=int(session.combat_revision or 0), session_revision=int(session.session_revision or 0),
        narration=f'{actor.name} 已进入当前格，等待准备动作结算。')
    result = merge_action_results([*(parent.get('return_prefix') or []), paused_ai_move(combat, actor, moved)])
    remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=owner_id,
        payload=move_command_payload(request), response=moved)
    return _remember_fall_turn(session, combat, owner_id, token, result,
        move_record=_move_receipt(session, combat, owner_id, request))


async def replay_ai_move_fall_turn(db, session, combat, req, user_id):
    combat_id = req.combat_id or (str(combat.id) if combat else None)
    token = req.expected_turn_token or (turn_token(combat) if combat and combat.turn_order else None)
    if not combat_id or not token:
        return None
    record = combat_receipt(session, ai_move_fall_receipt_key(combat_id, token))
    index = (combat.current_turn_index or 0) if combat else 0
    order = (combat.turn_order or []) if combat else []
    active = bool(session.combat_active and 0 <= index < len(order) and str(combat.id) == combat_id
        and turn_token(combat) == token)
    actor_id = str(order[index]['character_id']) if active else None
    saved = (get_turn_state(combat, actor_id).get('ai_attack_continuation') or {}) if actor_id else {}
    movement = saved.get('movement') or {}
    binding = movement.get(_FALL_BINDING)
    if not record and not binding:
        if not actor_id or movement.get('completed') is not False:
            return None
        from api.deps import assert_can_act
        from services.combat_move_continuation_service import movement_waiting_prompt

        frame = movement_frame(combat, actor_id, 0)
        prompt = movement_waiting_prompt(combat.turn_states or {}, actor_id, combat=combat)
        if not frame or not prompt or not _held_ready_move(combat, actor_id, frame, prompt):
            return None
        await assert_can_act(session, user_id, actor_id, db, require_current_turn=False, allow_incapacitated=True)
        restored = await recover_legacy_ready_move(db, session, combat, actor_id, frame, prompt)
        if restored is not None:
            await db.commit()
        return restored
    if (not record or record.combat_id != str(combat_id)
            or record.actor_character_id != token.split(':', 2)[-1]):
        raise HTTPException(409, _STALE_FALL)
    response = replay_combat_response(record, _turn_payload(combat_id, token))
    if response.get('actor_id') != record.actor_character_id:
        raise HTTPException(409, _STALE_FALL)
    from api.deps import assert_can_act

    await assert_can_act(session, user_id, record.actor_character_id, db,
        require_current_turn=False, allow_incapacitated=True)
    if response.get('ai_counter_complete'):
        return response
    if not active or actor_id != record.actor_character_id:
        raise HTTPException(409, _STALE_FALL)
    if response.get('ai_turn_resumable'):
        move_id = movement.get('request_id')
        move_record = combat_receipt(session, f'move:{move_id}') if move_id else None
        if (not binding or not movement.get('completed') or not move_record or not move_record.response
                or move_record.actor_character_id != actor_id or move_record.combat_id != str(combat_id)
                or move_record.response.get('pending_movement')
                or binding.get('movement_payload') != move_record.fingerprint
                or binding.get('movement_response') != combat_command_fingerprint(move_record.response)
                or binding.get('ai_response') != combat_command_fingerprint(response)):
            raise HTTPException(409, _STALE_FALL)
        return None
    frame = movement_frame(combat, actor_id, 0) or {}
    require_ai_move_fall_parent(session, combat, actor_id, frame)
    from services.combat_move_continuation_service import movement_waiting_prompt

    prompt = response.get('reaction_prompt')
    current = movement_waiting_prompt(combat.turn_states or {}, actor_id, combat=combat)
    if not _same_prompt(prompt, current):
        raise HTTPException(409, _STALE_FALL)
    if prompt.get('move_feather_fall_counterspell'):
        from services.instant_counterspell_service import windows
        from services.move_feather_fall_counterspell_service import require_origin_receipt

        window = windows(session).get(prompt.get('instant_spell_id'))
        if window is None:
            raise HTTPException(409, _STALE_FALL)
        require_origin_receipt(session, window, combat=combat)
    if prompt.get('linked_pushing_feather_fall_counterspell'):
        from services.instant_counterspell_service import windows
        from services.linked_pushing_feather_fall_counterspell_service import require_origin_receipt

        window = windows(session).get(prompt.get('instant_spell_id'))
        if window is None:
            raise HTTPException(409, _STALE_FALL)
        await require_origin_receipt(db, session, window, combat=combat)
    if _linked_ready_fall_wait(combat, actor_id, prompt):
        from services.instant_counterspell_service import windows
        from services.reaction_move_feather_fall_counterspell_service import require_origin_receipt

        window = windows(session).get(prompt.get('instant_spell_id'))
        if (not window or window.reaction_id != prompt.get('pending_reaction_id')
                or window.reactor_id != prompt.get('reactor_character_id')):
            raise HTTPException(409, _STALE_FALL)
        await require_origin_receipt(db, session, window, combat=combat)
    elif (frame.get('phase') == 'ready' and prompt.get('reaction_move_feather_fall_counterspell')
            and any(entry.get('action_type') == 'move' and entry.get('pending_movement')
                for entry in frame.get('ready_actions') or [])):
        from services.enemy_reaction_move_feather_fall_service import require_origin_receipt
        from services.instant_counterspell_service import windows

        window = windows(session).get(prompt.get('instant_spell_id'))
        if (window is None or not window.cast_state.get('ready_move')
                or window.cast_state.get('root_move_receipt_key') != f"move:{frame['request']['request_id']}"):
            raise HTTPException(409, _STALE_FALL)
        await require_origin_receipt(db, session, combat, window)
    if prompt.get('area_push_feather_fall_counterspell'):
        from services.area_push_feather_fall_counterspell_service import require_origin_receipt
        from services.instant_counterspell_service import windows

        window = windows(session).get(prompt.get('instant_spell_id'))
        if window is None or not ready_wave_fall_wait(combat, actor_id, prompt):
            raise HTTPException(409, _STALE_FALL)
        await require_origin_receipt(db, session, window, combat=combat)
    return response


def record_ai_move_result(combat, actor_id, req, result, *, continue_attack=True):
    state = get_turn_state(combat, actor_id)
    parent = deepcopy(state.get('ai_attack_continuation') or {})
    movement = parent.get('movement') or {}
    if not movement.get('request_id') or movement['request_id'] != req.request_id:
        return
    if not result.get('pending_movement') and not continue_attack:
        if not movement.get(_FALL_BINDING):
            state.pop('ai_attack_continuation', None)
            save_turn_state(combat, actor_id, state)
            return
        movement[_FALL_HANDOFF] = True
    movement.update(completed=not result.get('pending_movement'), result=ai_move_summary(result))
    parent['movement'] = movement
    save_turn_state(combat, actor_id, {**state, 'ai_attack_continuation': parent})


def ai_move_summary(result):
    return deepcopy({key: result.get(key) for key in ('movement', 'movement_stop',
        'ready_action_results', 'opportunity_attacks', 'entity_positions', 'hazard_result', 'hazard_results', 'grapple_drag')})


async def move_before_ai_attack(db, *, session, combat, actor, destination, user_id,
        target_id, decision, reason, attacks_completed, total_attacks):
    return await move_for_ai_action(db, session=session, combat=combat, actor=actor,
        destination=destination, user_id=user_id, continuation={
            'target_id': target_id, 'decision': decision, 'reason': reason,
            'attacks_completed': attacks_completed, 'total_attacks': total_attacks})


async def move_for_ai_action(db, *, session, combat, actor, destination, user_id, continuation):
    from api.combat.movement import _execute_combat_move
    from api.combat.schemas import MoveRequest
    request = MoveRequest(entity_id=str(movement_value(actor, "id")), to_x=destination['x'], to_y=destination['y'],
        combat_id=str(combat.id), expected_turn_token=turn_token(combat), request_id=str(uuid4()))
    # The old AI destination picker is less strict than the shared movement
    # rules. Reject its proposal before staging any trigger, without stranding
    # an autonomous turn on an inadmissible route (fear, corners, dragging).
    from services.combat_move_route_service import _plan
    try:
        route = await _plan(db, session, combat, request, actor)
    except HTTPException as exc:
        if exc.status_code != 400:
            raise
        return {'entity_positions': deepcopy(combat.entity_positions),
            'movement_stop': {'reason': 'route_unavailable'},
            'narration': f'{movement_value(actor, "name")}无法沿计划路线移动：{exc.detail}'}
    from services.combat_ai_reaction_policy_service import use_evasive_for_ai_route
    if use_evasive_for_ai_route(session, combat, actor, route):
        request.evasive_footwork = True
    state = get_turn_state(combat, movement_value(actor, "id"))
    # Keep the existing private storage key for saved games. action_type
    # distinguishes a paid simple action from an attack still to execute.
    state['ai_attack_continuation'] = {**deepcopy(continuation),
        'movement': {'request_id': request.request_id, 'completed': False}}
    save_turn_state(combat, movement_value(actor, "id"), state)
    moved = await _execute_combat_move(str(session.id), request, db, user_id, ai_controlled=True)
    owner_id = str(movement_value(actor, 'id'))
    pending = moved.get('pending_movement')
    hazards = moved.get('hazard_results') or [moved.get('hazard_result') or {}]
    if (pending and _fall_wait(combat, owner_id, request, moved.get('reaction_prompt'))
            or not pending and any(hazard.get('trigger') == 'fall_damage' for hazard in hazards)):
        remember_combat_response(session, key=f'move:{request.request_id}', combat_id=str(combat.id),
            actor_id=owner_id, payload=move_command_payload(request), response=moved)
        if not pending:
            # This is also the movement source when no reaction was available.
            # The outer AI turn replaces it with the terminal action response.
            _remember_fall_turn(session, combat, owner_id, request.expected_turn_token,
                paused_ai_move(combat, actor, moved), complete=bool(moved.get('combat_over')))
    if not moved.get('combat_over'):
        record_ai_move_result(combat, owner_id, request, moved)
    return moved


def paused_ai_move(combat, actor, moved):
    return {**moved, 'actor_id': str(movement_value(actor, "id")), 'actor_name': movement_value(actor, "name"), 'damage': 0,
        'next_turn_index': combat.current_turn_index, 'round_number': combat.round_number,
        'player_targeted': True, 'player_can_react': bool(moved.get('reaction_prompt')),
        'narration': moved.get('narration') or f'{movement_value(actor, "name")}等待移动中的反应结算。'}
