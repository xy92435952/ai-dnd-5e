"""Ready actions on the actual entered square of an ordinary Shove."""
from copy import deepcopy

from fastapi import HTTPException

from api.combat.schemas import GrappleShoveRequest
from services.combat_command_service import combat_receipt, remember_combat_response, replay_combat_response
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame, save_movement_frame, take_movement_frame
from services.combat_turn_command_service import turn_command_key, turn_command_payload


KIND = 'shove'
TURN_COMMAND = 'grapple_shove'


def _frozen_shove_origin(combat, frame):
    source = frame.get('source') or {}
    original = frame.get('result') or {}
    actor_id = source.get('owner_id')
    try:
        request = GrappleShoveRequest.model_validate(source.get('request'))
    except ValueError:
        return None
    steps = frame.get('ready_triggers') or []
    if (frame.get('kind') != source.get('kind') or frame.get('kind') != KIND
            or frame.get('depth', 0) != 0 or frame.get('phase') != 'ready'
            or source.get('combat_id') != request.combat_id or request.combat_id != str(combat.id)
            or request.expected_turn_token != frame.get('turn_token')
            or request.action_type != 'shove' or request.shove_type != 'push'
            or source.get('receipt_key') != turn_command_key(request) or source.get('request') != request.model_dump()
            or not actor_id or actor_id != original.get('actor_id') or actor_id == request.target_id
            or original.get('action') != 'shove' or original.get('success') is not True
            or original.get('target_id') != request.target_id
            or (original.get('condition_result') or {}).get('applied') is not True
            or frame.get('ready_trigger_index') != 0 or len(steps) != 1):
        return None
    step = steps[0]
    origin, dest = step.get('from'), step.get('to')
    if (step.get('target_id') != request.target_id or not origin or not dest or origin.get('z') != dest.get('z')
            or any(type(point.get(axis)) is not int for point in (origin, dest) for axis in ('x', 'y'))
            or dest != (original.get('target_state') or {}).get('position')
            or max(abs(origin['x'] - dest['x']), abs(origin['y'] - dest['y'])) != 1):
        return None
    return {'key': source['receipt_key'], 'actor_id': actor_id, 'payload': turn_command_payload(request, TURN_COMMAND)}


def is_shove_ready_parent(combat, frame):
    """An actual current Shove deposited this creature on the frozen square."""
    origin = _frozen_shove_origin(combat, frame)
    if not origin or frame.get('turn_token') != turn_token(combat):
        return False
    target_id = origin['payload']['target_id']
    order = combat.turn_order or []
    index = combat.current_turn_index or 0
    return bool(0 <= index < len(order) and not order[index].get('is_enemy')
        and str(order[index].get('character_id')) == origin['actor_id']
        and (combat.entity_positions or {}).get(target_id) == frame.get('origin') == frame['ready_triggers'][0]['to'])


def shove_ready_origin(session, combat, frame, *, allow_unwritten=False):
    """Verify the exact original shove independently of a later target departure."""
    origin = _frozen_shove_origin(combat, frame)
    if not origin:
        raise HTTPException(409, '原推撞的请求或实际位移已改变，请刷新。')
    record = combat_receipt(session, origin['key'])
    if record is None and allow_unwritten:
        return origin
    if record is None or record.combat_id != str(combat.id) or record.actor_character_id != origin['actor_id']:
        raise HTTPException(409, '原推撞行动回执已改变，请刷新。')
    stored = replay_combat_response(record, origin['payload'])
    original = frame['result']
    if (stored.get('request_id') != origin['payload']['request_id']
            or any(stored.get(key) != original.get(key) for key in (
                'action', 'actor_id', 'target_id', 'success', 'attacker_roll', 'target_roll', 'condition_result',
                'dice_result'))):
        raise HTTPException(409, '原推撞行动回执已改变，请刷新。')
    return origin


async def publish_shove_ready_result(db, session, combat, owner_id, frame, prompt):
    """Combine the immutable contest with the current physical and Ready results."""
    from api.combat._shared import svc
    from services.combat_active_aftermath_service import live_target_state, public_state
    from services.combat_movement_actor_service import load_movement_actor, movement_value
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.combat_reaction_command_service import strip_nested_ready_prompts
    from services.ready_enemy_spell_shield_counterspell_service import FLAG as SPELL_SHIELD
    from services.ready_enemy_weapon_shield_service import FLAG as ENEMY_WEAPON_SHIELD
    from services.ready_weapon_shield_counterspell_service import FLAG as WEAPON_SHIELD

    result = deepcopy(frame['result'])
    ready = deepcopy(frame.get('ready_actions') or [])
    for entry in ready:
        entry.pop('reaction_prompt', None)
        strip_nested_ready_prompts(entry)
    prompt = deepcopy(prompt) if prompt else None
    owner = frame['source']['owner_id']
    positions = dict(combat.entity_positions or {})
    target = await load_movement_actor(db, session, owner_id)
    if target is not None:
        result.update(target_state={**result['target_state'], **live_target_state(target),
            'position': positions.get(owner_id)}, target_new_hp=movement_value(target, 'hp_current', None))
    latest = ready[-1] if prompt and ready else {}
    trigger = (prompt or {}).get('trigger')
    shield_wait = any((prompt or {}).get(flag) for flag in (SPELL_SHIELD, ENEMY_WEAPON_SHIELD, WEAPON_SHIELD))
    fall_counter = bool((prompt or {}).get('reaction_move_feather_fall_counterspell'))
    request = frame['source']['request']
    result.update(ready_action_results=ready, entity_positions=positions, turn_state=public_state(combat, owner),
        combat_id=str(combat.id), request_id=request['request_id'],
        pending_movement=bool(prompt), reaction_prompt=prompt,
        pending_counterspell=fall_counter or shield_wait or bool(latest.get('pending_counterspell')),
        pending_defense=fall_counter or shield_wait or bool(latest.get('pending_defense')),
        pending_save=shield_wait or bool(latest.get('pending_save')) or trigger in {
            'spell_save', 'failed_saving_throw', 'reaction_saving_throw', 'maneuver_saving_throw'},
        pending_concentration=bool(latest.get('pending_concentration')),
        pending_after_damage=bool(latest.get('pending_after_damage')),
        pending_damage=fall_counter or bool(latest.get('pending_damage')))
    if prompt:
        frame.update(prompt=prompt, wait_id=prompt['pending_reaction_id'])
        save_movement_frame(combat, owner_id, frame)
    else:
        if (movement_frame(combat, owner_id, 0) or {}).get('source') == frame['source']:
            take_movement_frame(combat, owner_id, 0)
        if any(entry.get('applied') for entry in ready):
            over, outcome = await check_and_cleanup_combat_outcome(db, session=session, session_id=str(session.id),
                enemies=list((session.game_state or {}).get('enemies') or []), check_combat_over=svc.check_combat_over)
            result.update(combat_over=over, outcome=outcome)
    return result


async def resume_shove_ready(db, session, combat, owner_id, frame):
    """Resolve remaining eligible Ready actions without moving the target again."""
    from api.combat._shared import svc, _has_ally_adjacent_to, _resolve_opportunity_attacks
    from services.combat_movement_protection_service import clear_unavailable_movement_attacks
    from services.combat_ready_action_service import resolve_ready_actions_for_movement
    from services.ready_enemy_weapon_shield_service import resuming_ready_movement

    step = frame['ready_triggers'][0]
    displaced = (combat.entity_positions or {}).get(owner_id) != step['to']
    with resuming_ready_movement(session, combat, owner_id, 0):
        rows = await resolve_ready_actions_for_movement(db=db, session=session, combat=combat,
            moving_id=owner_id, old_pos=step['from'], new_pos=step['to'], released_only=displaced,
            combat_service=svc, has_ally_adjacent_to=_has_ally_adjacent_to,
            resolve_opportunity_attacks=_resolve_opportunity_attacks, allow_incoming_reactions=True,
            movement_owner_id=owner_id)
    clear_unavailable_movement_attacks(db, session, combat, owner_id, source='ready')
    prompt = next((entry['reaction_prompt'] for entry in rows if entry.get('reaction_prompt')), None)
    completed = [entry for entry in frame.get('ready_actions') or []
        if not (entry.get('awaiting_attack') or entry.get('awaiting_damage') or entry.get('awaiting_return'))]
    frame['ready_actions'] = [*completed, *rows]
    return await publish_shove_ready_result(db, session, combat, owner_id, frame, prompt), prompt


async def start_shove_ready(db, session, combat, req, *, actor_id, result, origin, destination):
    """Enter Ready only after the native contest has already displaced the target."""
    from services.combat_ready_action_service import matching_ready_action_actor_ids_for_movement
    from services.combat_shove_ready_continuation_service import shove_ready_shield_binder
    from services.state_revision_service import atomic_combat_batch, combat_revision_after_commit

    target_id = req.target_id
    if not matching_ready_action_actor_ids_for_movement(
            combat, moving_id=target_id, old_pos=origin, new_pos=destination):
        return False
    frame = {'kind': KIND, 'depth': 0, 'phase': 'ready', 'turn_token': turn_token(combat),
        'origin': deepcopy(destination), 'ready_trigger_index': 0, 'ready_actions': [], 'opportunities': [],
        'ready_triggers': [{'target_id': target_id, 'from': deepcopy(origin), 'to': deepcopy(destination)}],
        'source': {'kind': KIND, 'owner_id': actor_id, 'combat_id': str(combat.id), 'request': req.model_dump(),
            'receipt_key': turn_command_key(req)},
        'result': deepcopy(result), 'child_receipts': []}
    if not is_shove_ready_parent(combat, frame) or movement_frame(combat, target_id, 0):
        raise HTTPException(409, '原推撞的实际位移或后续动作已改变，请刷新。')
    with atomic_combat_batch(db):
        result.update(combat_id=str(combat.id), request_id=req.request_id,
            combat_revision=combat_revision_after_commit(db, session))
        key, payload = turn_command_key(req), turn_command_payload(req, TURN_COMMAND)
        remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=actor_id,
            payload=payload, response=result)
        save_movement_frame(combat, target_id, frame)
        settled, prompt = await resume_shove_ready(db, session, combat, target_id, frame)
        result.update(settled, combat_revision=combat_revision_after_commit(db, session))
        remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=actor_id,
            payload=payload, response=result)
        bind = shove_ready_shield_binder(prompt)
        if bind:
            bind(session, combat, prompt)
    return True
