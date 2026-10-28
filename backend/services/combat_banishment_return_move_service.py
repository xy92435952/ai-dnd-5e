"""Suspend an ordinary paid route while its actual arrivals are resolved."""
from contextvars import ContextVar
from copy import deepcopy
from functools import wraps

from models import Character
from services.combat_banishment_return_hazard_service import has_unfinished_returns
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_movement_frame_service import movement_frame, save_movement_frame, take_movement_frame
from services.combat_turn_state_service import get_turn_state, save_turn_state

AFTER = '_movement_return_after'
_ordinary_owner = ContextVar('ordinary_return_owner', default=None)


def ordinary_return_scope(execute):
    @wraps(execute)
    async def scoped(session_id, req, *args, **kwargs):
        token = _ordinary_owner.set(str(req.entity_id) if req.request_id else None)
        try:
            return await execute(session_id, req, *args, **kwargs)
        finally:
            _ordinary_owner.reset(token)
    return scoped


def ordinary_return_due(combat, req=None):
    from services.combat_banishment_return_command_service import command_frame
    return bool((req is None or req.request_id) and has_unfinished_returns(combat) and not command_frame(combat))


def moving_hit_return_pending(combat, owner):
    from services.combat_banishment_return_reaction_move_service import reaction_returns_pending
    return reaction_returns_pending(combat) and bool(get_turn_state(combat, owner).get(AFTER))


async def defer_moving_hit_return(db, session, combat, character, pending, damage, *, receipts=()):
    owner = pending.get('movement_owner_id')
    frame = movement_frame(combat, owner) if owner else None
    ordinary = bool(owner and ((frame and not frame.get('kind') and frame.get('route'))
        or (not frame and _ordinary_owner.get() == str(owner))))
    if not ordinary or not ordinary_return_due(combat):
        return False
    state = get_turn_state(combat, owner)
    state[AFTER] = {'target_id': str(character.id), 'pending_hit': deepcopy(pending), 'damage': damage,
        'receipts': [deepcopy(item) for item in receipts if item]}
    save_turn_state(combat, owner, state)
    return True


def stage_move_return(session, combat, req, **frame_args):
    from services.combat_move_continuation_service import save_paused_move
    from services.combat_ready_move_continuation_service import paused_normal_move
    save_paused_move(combat, req, **frame_args)
    frame = movement_frame(combat, req.entity_id, 0)
    frame['return_checkpoint'] = True
    save_movement_frame(combat, req.entity_id, frame)
    # This marker stays inside the atomic route executor, never a user choice.
    return paused_normal_move(session, combat, req.entity_id, frame, {'trigger': 'return_checkpoint'})


async def begin_move_return(db, session, combat, owner_id, frame, response):
    from services.combat_banishment_return_command_service import start_return_command, save_command_frame, finish_return_command
    from services.combat_evasive_service import move_command_payload, stop_evasive
    from api.combat.schemas import MoveRequest
    req = MoveRequest(**frame['request'])
    if not req.request_id or not ordinary_return_due(combat, req):
        return response
    key = f'move:{req.request_id}'
    old = combat_receipt(session, key)
    # Return consequences are outside this route's AC window. Resuming the
    # saved leg restores its paid die, independently of HTTP pause timing.
    from services.combat_banishment_return_nested_move_service import capture_nested_return
    nested, nested_receipts = await capture_nested_return(db, session, combat, owner_id)
    stop_evasive(owner_id)
    take_movement_frame(combat, owner_id, frame.get('depth', 0))
    frame = deepcopy(frame)
    frame.pop('return_checkpoint', None)
    saved = start_return_command(combat, kind='ordinary_move', actor_id=owner_id, key=key,
        payload=move_command_payload(req), response={**deepcopy(response), 'return_movement': True})
    saved['movement_frame'] = frame
    if nested:
        saved['nested_frames'] = nested
    saved['previous_returns'] = deepcopy((old.response or {}).get('banishment_return') or {}) if old else {}
    saved['movement_receipts'] = deepcopy([*frame.get('protection_receipts', []), *frame.get('child_receipts', []),
        *((get_turn_state(combat, owner_id).get(AFTER) or {}).get('receipts') or []), *nested_receipts])
    save_command_frame(combat, saved)
    return await finish_return_command(db, session=session, combat=combat)


async def link_move_return_receipts(db, session, combat, frame, response):
    from services.combat_banishment_return_attack_service import return_attack_fields
    from services.combat_banishment_return_command_service import refresh_return_command_receipts
    for item in frame.get('movement_receipts', []):
        record = combat_receipt(session, item['key'])
        if record and record.response:
            remember_combat_response(session, key=item['key'], combat_id=str(combat.id),
                actor_id=str(record.actor_character_id), payload=item['payload'],
                response={**deepcopy(record.response), **return_attack_fields(response)})
    await refresh_return_command_receipts(db, session, combat, frame['id'], response)


async def register_move_return_children(db, session, combat, response, receipts):
    """A resumed hit may create the return before its outer handler saves receipts."""
    from services.combat_banishment_return_command_service import command_frame, save_command_frame
    identity = response['banishment_return']['command_id']
    frame = command_frame(combat)
    if frame and frame['id'] == identity and frame['kind'] == 'ordinary_move':
        frame['movement_receipts'] = list({row['key']: deepcopy(row)
            for row in [*frame.get('movement_receipts', []), *receipts]}.values())
        save_command_frame(combat, frame)
    await link_move_return_receipts(db, session, combat,
        {'id': identity, 'movement_receipts': receipts}, response)


async def resume_move_after_return(db, session, combat, frame, response):
    from api.combat.movement import _execute_combat_move
    from api.combat.schemas import MoveRequest
    from services.character_control_service import character_operator
    from services.combat_ai_control_service import ai_combat_driver_user_id
    from services.combat_incoming_attack_service import offer_after_incoming_damage
    from services.combat_ready_move_continuation_service import paused_normal_move
    owner = frame['actor_id']
    parent = deepcopy(frame['movement_frame'])
    req = MoveRequest(**parent['request'])
    if frame.get('nested_frames'):
        from services.combat_banishment_return_nested_move_service import resume_nested_return
        moved = await resume_nested_return(db, session, combat, frame)
        return await finish_move_return_result(db, session, combat, req, moved)
    if parent.get('terminal_return'):
        from services.combat_move_route_service import _finish_route
        moved = await _finish_route(db, session, combat, req, response, record_log=False)
        return await finish_move_return_result(db, session, combat, req, moved)
    position = (combat.entity_positions or {}).get(owner)
    if position and position != parent['origin']:
        parent['return_displaced'] = True
        parent['origin'] = deepcopy(position)
    save_movement_frame(combat, owner, parent)
    state = get_turn_state(combat, owner)
    after = state.pop(AFTER, None)
    save_turn_state(combat, owner, state)
    prompt = None
    if after:
        target = await db.get(Character, after['target_id'])
        if target:
            prompt = await offer_after_incoming_damage(db, session, combat, target, after['pending_hit'], after['damage'])
    if prompt:
        moved = paused_normal_move(session, combat, owner, parent, prompt)
    else:
        actor = await db.get(Character, owner)
        operator = await character_operator(db, session, actor) if actor else await ai_combat_driver_user_id(db, session)
        take_movement_frame(combat, owner, parent.get('depth', 0))
        moved = await _execute_combat_move(str(session.id), MoveRequest(**parent['request']), db, operator, continuation=parent)
    return await finish_move_return_result(db, session, combat, MoveRequest(**parent['request']), moved)


async def stop_displaced_return_route(db, session, combat, req, parent):
    from services.combat_ready_move_continuation_service import paused_normal_move
    from services.combat_move_route_service import _finish_route
    from services.combat_evasive_service import stop_evasive
    moved = paused_normal_move(session, combat, req.entity_id, parent, {})
    stop_evasive(req.entity_id)
    stop = {'reason': 'displaced', 'to': deepcopy((combat.entity_positions or {}).get(req.entity_id))}
    moved.update(pending_movement=False, pending_save=False, reaction_prompt=None, movement_stop=stop)
    moved['narration'] = '返场触发的行动改变了位置，原移动路线已停止；仅保留已经走过的距离。'
    moved['movement'].update(pending=False, movement_stop=stop)
    if moved['movement'].get('evasive_footwork'):
        moved['movement']['evasive_footwork']['ended'] = True
    moved['dice_result'] = deepcopy(moved['movement'])
    moved['special_action'] = deepcopy(moved['movement'])
    return await _finish_route(db, session, combat, req, moved)


async def finish_move_return_result(db, session, combat, req, response):
    from services.combat_banishment_return_command_service import refresh_return_command_receipts
    from services.combat_evasive_service import move_command_payload
    from api.combat._shared import _build_combat_snapshot
    from services.state_revision_service import combat_revision_after_commit
    key = f'move:{req.request_id}'
    old = combat_receipt(session, key) if req.request_id else None
    if not old or not (old.response or {}).get('return_movement'):
        return response
    result = {'reaction_prompt': None, 'pending_save': False, 'pending_movement': False,
        'pending_return_placement': False, 'player_can_react': False, 'awaiting_attack': False,
        **deepcopy(response), 'return_movement': True,
        'banishment_return': deepcopy(response.get('banishment_return') or old.response['banishment_return']),
        'combat_revision': combat_revision_after_commit(db, session),
        'combat': None if response.get('combat_over') else await _build_combat_snapshot(db, session, combat, viewer_character_id=req.entity_id)}
    from schemas.combat_responses import MoveResult
    result.pop('movement_result', None)
    result['entity_positions'] = deepcopy(combat.entity_positions)
    position = (combat.entity_positions or {}).get(req.entity_id)
    if position:
        result.update(x=position['x'], y=position['y'])
        result['movement'] = {**(result.get('movement') or {}), 'to': deepcopy(position), 'position': deepcopy(position)}
    result = MoveResult.model_validate(result).model_dump(mode='json')
    from services.combat_ai_move_continuation_service import record_ai_move_result
    from services.character_control_service import is_ai_controlled
    actor = await db.get(Character, req.entity_id)
    record_ai_move_result(combat, req.entity_id, req, result, continue_attack=not actor or is_ai_controlled(session, actor))
    remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=req.entity_id,
        payload=move_command_payload(req), response=result)
    await refresh_return_command_receipts(db, session, combat, result['banishment_return']['command_id'], result)
    return result
