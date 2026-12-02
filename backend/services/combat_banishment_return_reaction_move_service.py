"""Actual arrivals suspend a paid Maneuvering Attack reaction route."""
from contextvars import ContextVar
from copy import deepcopy
from functools import wraps

from models import Character
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_movement_frame_service import movement_frame, save_movement_frame, take_movement_frame
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.combat_banishment_return_move_service import ordinary_return_due, AFTER

_owner = ContextVar('return_reaction_route', default=None)


def reaction_returns_pending(combat):
    from services.combat_banishment_return_owned_move_service import owned_return_pending
    owned = owned_return_pending(combat)
    if owned is not None:
        return owned
    from services.combat_banishment_return_command_service import command_frame
    from services.combat_banishment_return_hazard_service import has_unfinished_returns
    frame = command_frame(combat) or {}
    # A paid push resumes inside its existing return command. A second arrival
    # must suspend the nested route again, without starting a competing command.
    pushing = frame.get('kind') in {'active_attack', 'ai_attack'} and (frame.get('attack_aftermath') or {}).get('pushing')
    return ordinary_return_due(combat) or bool(pushing and has_unfinished_returns(combat))


def reaction_return_due(combat, source):
    from services.combat_banishment_return_nested_move_service import ready_return_source
    return bool(((source or {}).get('kind') == 'maneuver' or ready_return_source(combat, source))
        and reaction_returns_pending(combat))


def reaction_return_scope(execute):
    @wraps(execute)
    async def scoped(db, *, actor, source=None, continuation=None, **kwargs):
        actual = (continuation or {}).get('source') or source or {}
        identity = actor.get('id') if isinstance(actor, dict) else actor.id
        from services.combat_banishment_return_nested_move_service import ready_return_source, _return_route_frames
        supported = actual.get('kind') == 'maneuver' or ready_return_source(kwargs['combat'], actual)
        nested_token = _return_route_frames.set(_return_route_frames.get() | {(str(identity), actual.get('depth', 0))}
            if supported else _return_route_frames.get())
        token = _owner.set(str(identity) if supported else None)
        try:
            return await execute(db, actor=actor, source=source, continuation=continuation, **kwargs)
        finally:
            _owner.reset(token)
            _return_route_frames.reset(nested_token)
    return scoped


async def defer_reaction_move_return(db, session, combat, character, pending, damage, *, receipts=()):
    owner = pending.get('movement_owner_id')
    frame = movement_frame(combat, owner) if owner else None
    from services.combat_banishment_return_nested_move_service import ready_return_source
    eligible = bool(owner and ((frame and frame.get('kind') == 'reaction'
        and ((frame.get('source') or {}).get('kind') == 'maneuver' or ready_return_source(combat, frame['source'])))
        or (not frame and _owner.get() == str(owner))))
    if not eligible or not reaction_returns_pending(combat):
        return False
    state = get_turn_state(combat, owner)
    state[AFTER] = {'target_id': str(character.id), 'pending_hit': deepcopy(pending), 'damage': damage,
        'receipts': [deepcopy(item) for item in receipts if item]}
    save_turn_state(combat, owner, state)
    return True


def reaction_return_fields(root):
    from services.combat_banishment_return_attack_service import RETURN_FIELDS
    return {**{key: deepcopy(root.get(key)) for key in RETURN_FIELDS if key != 'return_attack'},
        'return_reaction_movement': True, 'pending_after_damage': bool(root.get('pending_after_damage')),
        'reaction_movement_result': deepcopy(root.get('reaction_movement_result') or root.get('reaction_effect')),
        **({'ai_turn_resumable': root['ai_turn_resumable']} if 'ai_turn_resumable' in root else {})}


async def begin_reaction_move_return(db, session, combat, character, req, prompt, result):
    from services.combat_banishment_return_command_service import start_return_command, save_command_frame, finish_return_command
    from services.combat_reaction_command_service import reaction_command_payload
    from services.combat_evasive_service import stop_evasive
    from services.combat_banishment_return_nested_move_service import capture_nested_return
    nested, nested_receipts = await capture_nested_return(db, session, combat, character.id, root_kind='reaction')
    parent = nested[-1]['frame'] if nested else take_movement_frame(combat, character.id, 0)
    if not parent:
        parent = {'terminal_return': True, 'source': {'kind': 'maneuver', 'request': req.model_dump(), 'prompt': deepcopy(prompt)}}
    parent.pop('return_checkpoint', None)
    attack = combat_receipt(session, f"damage:{prompt['pending_attack_id']}")
    prior_returns = deepcopy(result.get('banishment_return') or ((attack.response or {}).get('banishment_return') if attack else {}) or {})
    parent['return_parent_command_id'] = prior_returns.get('command_id')
    stop_evasive(character.id)
    saved = start_return_command(combat, kind='reaction_move', actor_id=character.id,
        key=f'reaction:{req.pending_reaction_id}', payload=reaction_command_payload(req),
        response={**deepcopy(result), 'return_reaction_movement': True})
    saved['movement_frame'] = parent
    if nested:
        saved['nested_frames'] = nested
    saved['previous_returns'] = prior_returns
    saved['movement_receipts'] = [*nested_receipts, *deepcopy(parent.get('child_receipts') or []),
        *deepcopy(parent.get('protection_receipts') or []),
        *deepcopy((get_turn_state(combat, character.id).get(AFTER) or {}).get('receipts') or [])]
    save_command_frame(combat, saved)
    return await finish_return_command(db, session=session, combat=combat)


async def sync_reaction_return(db, session, combat, parent, result, *, receipts=()):
    from services.combat_banishment_return_command_service import refresh_return_command_receipts
    source = parent['source']
    prompt = source['prompt']
    root_key = f"damage:{prompt['pending_attack_id']}"
    record = combat_receipt(session, root_key)
    if record and record.response:
        response = {**deepcopy(record.response), **reaction_return_fields(result)}
        if response.get('maneuver_effect'):
            response['maneuver_effect'] = {**response['maneuver_effect'],
                'pending_movement': result['pending_movement'], 'movement': deepcopy(result.get('reaction_effect'))}
        response['can_smite'] = bool(not result['pending_movement'] and not result['combat_over']
            and get_turn_state(combat, prompt['source_id']).get('pending_smite'))
        remember_combat_response(session, key=root_key, combat_id=str(combat.id), actor_id=prompt['source_id'],
            payload={'pending_attack_id': prompt['pending_attack_id']}, response=response)
    for item in receipts:
        previous = combat_receipt(session, item['key'])
        if previous and previous.response:
            remember_combat_response(session, key=item['key'], combat_id=str(combat.id),
                actor_id=str(previous.actor_character_id), payload=item['payload'],
                response={**deepcopy(previous.response), **reaction_return_fields(result)})
    prior = parent.get('return_parent_command_id')
    if prior and prior != result['banishment_return']['command_id']:
        await refresh_return_command_receipts(db, session, combat, prior, result)
    await refresh_return_command_receipts(db, session, combat, result['banishment_return']['command_id'], result)


async def finish_reaction_return_result(db, session, combat, character, req, prompt, result, previous):
    from api.combat._shared import _build_combat_snapshot
    from services.combat_reaction_command_service import reaction_command_payload
    from schemas.combat_responses import CombatActionResult
    result = CombatActionResult.model_validate({**deepcopy(result), 'return_reaction_movement': True,
        'pending_return_placement': False, 'player_can_react': bool(result.get('reaction_prompt')),
        'can_smite': bool(not result['pending_movement'] and not result['combat_over']
            and get_turn_state(combat, prompt['source_id']).get('pending_smite')),
        'banishment_return': deepcopy(previous['banishment_return']),
        'combat': None if result['combat_over'] else await _build_combat_snapshot(db, session, combat,
            viewer_character_id=str(character.id))}).model_dump(mode='json')
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=result)
    await sync_reaction_return(db, session, combat, {'source': {'prompt': prompt}}, result)
    return result


async def resume_reaction_move_after_return(db, session, combat, frame, response):
    from api.combat.schemas import ReactionRequest
    from services.combat_reaction_movement_service import execute_reaction_movement
    from services.combat_maneuvering_service import finish_maneuver_movement
    from services.combat_incoming_attack_service import offer_after_incoming_damage
    parent = deepcopy(frame['movement_frame'])
    source = parent['source']
    character = await db.get(Character, frame['actor_id'])
    req = ReactionRequest(**source['request'])
    if frame.get('nested_frames'):
        from services.combat_banishment_return_nested_move_service import resume_nested_return
        moved = await resume_nested_return(db, session, combat, frame)
    elif parent.get('terminal_return'):
        moved = deepcopy(response.get('reaction_effect'))
        if moved:
            moved.update(pending_movement=False, reaction_prompt=None)
    else:
        save_movement_frame(combat, character.id, parent)
        state = get_turn_state(combat, character.id)
        after = state.pop(AFTER, None)
        save_turn_state(combat, character.id, state)
        waiting = None
        if after:
            target = await db.get(Character, after['target_id'])
            if target:
                waiting = await offer_after_incoming_damage(db, session, combat, target, after['pending_hit'], after['damage'])
        if waiting:
            moved = {**deepcopy(parent['result']), 'pending_movement': True, 'reaction_prompt': waiting}
        else:
            take_movement_frame(combat, character.id, 0)
            moved = await execute_reaction_movement(db, session=session, combat=combat, actor=character,
                path=parent['plan']['path'], protected_target_id=parent['protected_target_id'], continuation=parent)
    result = await finish_maneuver_movement(db, session=session, combat=combat, character=character,
        req=req, prompt=source['prompt'], movement=moved)
    return await finish_reaction_return_result(db, session, combat, character, req, source['prompt'], result,
        result if result.get('banishment_return') else response)
