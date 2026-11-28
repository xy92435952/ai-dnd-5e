"""A held spell on a paid Ready weapon's linked Pushing Attack."""
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy

from fastapi import HTTPException

from api.combat.schemas import MoveRequest
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame, save_movement_frame
from services.combat_turn_state_service import get_turn_state


_resuming_root = ContextVar('linked_pushing_ready_root', default=None)


@contextmanager
def resuming_linked_pushing_root(combat, owner_id, frame):
    """Retain the actual root while its ordinary executor holds the taken frame."""
    reset = _resuming_root.set((str(combat.id), owner_id, deepcopy(frame)))
    try:
        yield
    finally:
        _resuming_root.reset(reset)


def _borrowed_root(combat, owner_id):
    current = _resuming_root.get()
    if current and current[:2] == (str(combat.id), owner_id):
        return current[2]
    return None


def _linked_ready_parent(combat, pending, progress, *, root=None):
    from services.combat_fall_move_service import authored_drop_at

    identity = str(pending.get('target_id'))
    attack = pending.get('attack_origin') or {}
    maneuver = pending.get('maneuver') or {}
    choice = attack.get('pushing_choice_origin') or {}
    order, index = combat.turn_order or [], combat.current_turn_index or 0
    if (attack.get('kind') != 'movement_attack' or attack.get('movement_depth') != 0
            or attack.get('movement_owner_id') != identity or not choice
            or not pending.get('target_is_enemy') or not pending.get('hit') or not pending.get('pending_attack_id')
            or pending.get('turn_token') != turn_token(combat)
            or maneuver.get('name') != 'pushing' or maneuver.get('spent') is not True
            or (maneuver.get('save_result') or {}).get('success') is not False
            or not 0 <= index < len(order) or not order[index].get('is_enemy')
            or str(order[index].get('character_id')) != identity):
        return None
    root = root if root is not None else movement_frame(combat, identity, 0)
    if not root:
        return None
    movement = (get_turn_state(combat, identity).get('ai_attack_continuation') or {}).get('movement') or {}
    try:
        request = MoveRequest.model_validate(root.get('request'))
    except ValueError:
        return None
    if (root.get('kind') is not None or root.get('phase') != 'ready' or not root.get('route')
            or root.get('turn_token') != pending['turn_token'] or not request.request_id
            or request.request_id != movement.get('request_id') or movement.get('completed')
            or request.entity_id != identity or request.combat_id != str(combat.id)
            or request.expected_turn_token != root['turn_token'] or root['request'] != request.model_dump()):
        return None
    result = progress.get('result') or {}
    plan = progress.get('plan') or {}
    path, cursor = plan.get('path') or [], progress.get('cursor')
    point = progress.get('position')
    if (progress.get('phase') != 'ready' or progress.get('drop_entered') or result.get('hazards')
            or type(cursor) is not int or not 0 <= cursor < len(path) or not point
            or point != path[cursor] or result.get('path') != path[:cursor + 1]
            or result.get('distance_ft') != 5 * (cursor + 1)
            or progress.get('old_position') != (path[cursor - 1] if cursor else plan.get('from'))
            or authored_drop_at(combat, point)):
        return None
    triggers = root.get('ready_triggers') or []
    index = root.get('ready_trigger_index')
    if (type(index) is not int or not 0 <= index < len(triggers)
            or triggers[index].get('target_id') != identity or triggers[index].get('to') != plan.get('from')):
        return None
    actor = maneuver.get('source_id')
    weapons = [row for row in root.get('ready_actions') or []
        if row.get('actor_id') == actor and row.get('action_type') == 'attack' and row.get('target_id') == identity]
    releases = [entry for entry in root.get('child_receipts') or [] if entry.get('actor_id') == actor
        and _is_reaction(entry, combat, identity, 'ready_attack')]
    if not actor or len(weapons) != 1 or len(releases) != 1:
        return None
    if (choice.get('actor_id') != actor or not _is_reaction(choice, combat, identity, 'pushing_attack')
            or choice['payload'].get('pending_reaction_id') != attack.get('_paid_pushing_reaction_id')
            or choice['payload'].get('maneuver_distance_ft') != maneuver.get('distance_ft')):
        return None
    return request, releases[0], choice


def _is_reaction(entry, combat, target, reaction_type):
    payload = entry.get('payload') or {}
    pending_id = payload.get('pending_reaction_id')
    return bool(pending_id and entry.get('key') == f'reaction:{pending_id}'
        and payload.get('combat_id') == str(combat.id) and payload.get('character_id') == entry.get('actor_id')
        and payload.get('reaction_type') == reaction_type and payload.get('target_id') in {None, target})


def linked_pushing_ready_step(combat, pending, progress):
    owner = str(pending.get('target_id'))
    root = movement_frame(combat, owner, 0) or _borrowed_root(combat, owner)
    return bool(root and _linked_ready_parent(combat, pending, progress, root=root)
        and (combat.entity_positions or {}).get(owner) == progress['position'])


def provision_linked_pushing_ready_root(combat, owner_id, position):
    """Let first-step automatic Ready use its actual temporarily-taken parent."""
    borrowed = _borrowed_root(combat, owner_id)
    if borrowed is None or movement_frame(combat, owner_id, 0):
        return None
    root = deepcopy(borrowed)
    root['origin'] = deepcopy(position)
    for trigger in root.get('ready_triggers') or []:
        if trigger.get('target_id') == owner_id:
            trigger['displaced_to'] = deepcopy(position)
    save_movement_frame(combat, owner_id, root)
    return root


def _linked_frame(combat, frame):
    source, pending, progress = (frame.get(key) or {} for key in ('source', 'pending', 'progress'))
    identity, maneuver = str(pending.get('target_id')), pending.get('maneuver') or {}
    if (frame.get('kind') != 'pushing' or source.get('kind') != 'movement_hit'
            or frame.get('depth') != 1 or source.get('parent_depth') != 0 or source.get('parent_owner_id') != identity
            or source.get('owner_id') != maneuver.get('source_id') or source.get('pending_attack_id') != pending.get('pending_attack_id')
            or frame.get('phase') != 'ready' or frame.get('turn_token') != pending.get('turn_token')
            or frame.get('origin') != progress.get('position')):
        return None
    return _linked_ready_parent(combat, pending, progress)


def linked_pushing_ready_spell(combat, ready):
    """Require the current physical step and the genuine normal AI movement parent."""
    from services.combat_ready_trigger_service import held_ordinary_ready_area, shield_ready_spell

    owner = ready.get('_movement_owner_id')
    if (not owner or ready.get('target_id') != owner or ready.get('_movement_depth') != 1
            or not (shield_ready_spell(ready) or held_ordinary_ready_area(ready))):
        return False
    frame = movement_frame(combat, owner, 1) or {}
    return bool(_linked_frame(combat, frame) and (combat.entity_positions or {}).get(owner) == frame['origin'])


def linked_pushing_ready_origins(session, combat, frame):
    """Return and verify the actual paid movement and weapon command origins."""
    from services.combat_command_service import combat_receipt
    from services.combat_evasive_service import move_command_payload
    from services.ready_weapon_shield_counterspell_service import _require_movement_receipts

    linked = _linked_frame(combat, frame)
    if not linked:
        raise HTTPException(409, '准备法术的原移动或推离攻击已经改变，请刷新。')
    request, release, choice = linked
    movement = {'key': f'move:{request.request_id}', 'actor_id': request.entity_id, 'payload': move_command_payload(request)}
    origins = [movement, release, choice]
    declaration = frame['pending']['attack_origin'].get('weapon_declaration_origin')
    if declaration:
        payload = declaration.get('payload') or {}
        if (declaration.get('actor_id') != release['actor_id'] or not payload.get('request_id')
                or declaration.get('key') != f"ready:{payload['request_id']}"
                or payload.get('combat_id') != str(combat.id) or payload.get('entity_id') != declaration['actor_id']
                or payload.get('action_type') != 'attack' or payload.get('target_id') not in {None, request.entity_id}):
            raise HTTPException(409, '原准备武器声明已经改变，请刷新。')
        origins.append(declaration)
    ai = {'key': f'ai-enemy-ready-spell-origin:{combat.id}:{request.expected_turn_token}', 'actor_id': request.entity_id,
        'payload': {'combat_id': str(combat.id), 'expected_turn_token': request.expected_turn_token}}
    if combat_receipt(session, ai['key']) is not None:
        origins.append(ai)
    _require_movement_receipts(session, str(combat.id), origins)
    move, weapon, push = (combat_receipt(session, origin['key']).response for origin in origins[:3])
    weapon_effect = weapon.get('reaction_effect') or {}
    push_effect = push.get('reaction_effect') or {}
    saved_maneuver = push_effect.get('maneuver') or {}
    if (move.get('entity_id') != request.entity_id or move.get('pending_movement') is not True
            or weapon.get('pending_reaction_id') != release['payload']['pending_reaction_id']
            or weapon_effect.get('type') != 'ready_trigger' or weapon_effect.get('accepted') is not True
            or weapon_effect.get('target_id') != request.entity_id
            or push.get('pending_reaction_id') != choice['payload']['pending_reaction_id']
            or push_effect.get('type') != 'hit_maneuver' or push_effect.get('accepted') is not True
            or push_effect.get('target_id') != request.entity_id
            or any(saved_maneuver.get(key) != frame['pending']['maneuver'].get(key)
                for key in ('name', 'source_id', 'distance_ft', 'save_result'))):
        raise HTTPException(409, '准备法术的原移动或推离攻击回执已经改变，请刷新。')
    return origins


def linked_ready_move_push_parent(combat, child):
    """Find the paid weapon push that triggered this Ready movement."""
    ready = child.get('source') or {}
    owner = ready.get('parent_owner_id')
    if (child.get('kind') != 'reaction' or ready.get('kind') != 'ready'
            or ready.get('parent_depth') != 1 or child.get('depth') != 2 or not owner
            or (ready.get('summary') or {}).get('target_id') != owner):
        return None
    push = movement_frame(combat, owner, 1) or {}
    root = movement_frame(combat, owner, 0) or {}
    source = push.get('source') or {}
    pending = push.get('pending') or {}
    attack = pending.get('attack_origin') or {}
    maneuver = pending.get('maneuver') or {}
    token = turn_token(combat)
    if (push.get('kind') != 'pushing' or source.get('kind') != 'movement_hit'
            or source.get('parent_owner_id') != owner or source.get('parent_depth') != 0
            or source.get('pending_attack_id') != pending.get('pending_attack_id')
            or source.get('owner_id') != maneuver.get('source_id')
            or push.get('phase') != 'ready' or root.get('kind') is not None
            or root.get('phase') not in {'opportunity', 'ready'}
            or attack.get('pushing_weapon_source') != root['phase']
            or attack.get('kind') != 'movement_attack' or attack.get('movement_owner_id') != owner
            or attack.get('movement_depth') != 0 or not pending.get('pending_attack_id')
            or str(pending.get('target_id')) != owner or pending.get('hit') is not True
            or maneuver.get('name') != 'pushing' or maneuver.get('spent') is not True
            or (maneuver.get('save_result') or {}).get('success') is not False
            or any(frame.get('turn_token') != token for frame in (push, root, child, pending))):
        return None
    try:
        request = MoveRequest.model_validate(root.get('request'))
    except ValueError:
        return None
    if (not request.request_id or request.entity_id != owner or request.combat_id != str(combat.id)
            or request.expected_turn_token not in {None, token}):
        return None
    return push, root, request


def require_linked_ready_fall_origins(session, combat, window, child, *, current_prompt=True):
    from services.combat_linked_pushing_hazard_service import linked_push_origin_records

    linked = linked_ready_move_push_parent(combat, child)
    if linked is None:
        raise HTTPException(409, '准备移动的原武器推离已改变，请刷新。')
    origins, _ = linked_push_origin_records(session, combat, window, linked, bound=False,
        current_prompt=current_prompt)
    return linked, origins


async def close_linked_ready_fall_movement(db, session, combat, window, chain, response):
    """Finish the paid fall's original Move and linked weapon replies."""
    from services.combat_ai_move_continuation_service import (
        is_pending_ai_move, remember_ai_move_fall_progress, require_ai_move_fall_parent,
    )
    from services.combat_command_service import combat_receipt, remember_combat_response
    from services.combat_movement_frame_service import take_movement_frame
    from services.combat_ready_move_continuation_service import (
        READY_MOVE_ENDED, _closed_ready_fall_move, close_ready_move_progress,
        closed_ready_move_state, ready_fall_receipt,
    )

    owner, child = chain[0]
    (push, parent, request), origins = require_linked_ready_fall_origins(
        session, combat, window, child, current_prompt=False)
    move_origin = origins[0]
    previous_move = combat_receipt(session, move_origin['key'])
    ai = require_ai_move_fall_parent(session, combat, request.entity_id, parent)
    if not ai and is_pending_ai_move(combat, request.entity_id, request.request_id):
        # A saved battle from before the linked Ready wait was bound can still
        # use the exact, already-paid move to populate its final AI receipt.
        await remember_ai_move_fall_progress(db, session, combat, request.entity_id,
            request, previous_move.response)

    choices = list(origins[1:3])
    for identity, saved in chain:
        take_movement_frame(combat, identity, saved.get('depth', 0))
        for field in ('child_receipts', 'protection_receipts', 'bound_parent_receipts'):
            choices.extend(saved.get(field, []))

    end = {**dict.fromkeys(('pending_counterspell', 'pending_defense', 'pending_damage', 'pending_save',
        'pending_concentration', 'pending_after_damage', 'pending_pushing', 'pending_movement',
        'awaiting_attack', 'player_can_react', 'ai_turn_resumable'), False),
        'combat_over': True, 'combat': None, 'reaction_prompt': None, 'cancelled': True,
        'combat_revision': response['combat_revision'], 'entity_positions': response['entity_positions']}
    target = child['source']['summary']['target_id']
    ready_rows = close_ready_move_progress(combat, owner, target, push['ready_actions'])
    movement = _closed_ready_fall_move(previous_move.response, end, parent['origin'])
    field = 'ready_action_results' if parent['phase'] == 'ready' else 'opportunity_attacks'
    source = push['source']['owner_id']
    hits = []
    for row in movement[field]:
        effect = row.get('maneuver_effect') or {}
        if row.get('actor_id') == source and row.get('target_id') == target and effect.get('name') == 'pushing':
            effect = {**effect, 'pending_movement': False, 'reaction_prompt': None, 'blocked_by': 'combat_ended',
                'ready_action_results': ready_rows}
            row = {**row, 'maneuver_effect': effect, 'reaction_prompt': None, 'pending_movement': False}
        hits.append(row)
    movement[field] = hits
    remember_combat_response(session, combat_id=window.combat_id, response=movement,
        follow_spell_receipt=previous_move.follow_spell_receipt, **move_origin)
    await remember_ai_move_fall_progress(db, session, combat, request.entity_id, request, movement)

    shared = {**end, 'movement_result': movement}
    for key, origin in {item['key']: item for item in choices if item['key'].startswith('reaction:')}.items():
        if key == window.cast_state['origin']['receipt_key']:
            continue
        previous = ready_fall_receipt(session, window.combat_id, origin)
        if previous is None:
            continue
        result = {**previous.response, **shared}
        if 'turn_state' in result:
            result['turn_state'] = closed_ready_move_state(result['turn_state'], owner, target)
        if result.get('reaction_type') == 'ready_move':
            result.update(narration=READY_MOVE_ENDED, reaction_resolved=True)
        remember_combat_response(session, combat_id=window.combat_id, response=result,
            follow_spell_receipt=previous.follow_spell_receipt, **{key: origin[key] for key in ('key', 'actor_id', 'payload')})
    return {**response, **shared}
