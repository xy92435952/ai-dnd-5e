"""Authenticate the Ready declaration, its release, and the original trigger move."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_movement_frame_service import movement_frame, movement_origin_matches
from services.combat_turn_state_service import get_turn_state
from services.move_feather_fall_counterspell_service import require_waiting_receipt
from services.ready_weapon_shield_counterspell_service import _require_movement_receipts


STALE = '原准备移动的声明、触发路线或回执已改变，请刷新。'
_STEP = ('from', 'to', 'path', 'distance_ft', 'cost_ft')
_ROOT = ('request', 'movement_start', 'origin', 'ready_triggers', 'ready_trigger_index',
    'moved_distance', 'movement_cost', 'turn_token')


def _root_stamp(frame):
    from services.enemy_move_feather_fall_service import drag_route_stamp

    return combat_command_fingerprint({**{key: frame.get(key) for key in _ROOT},
        'route': drag_route_stamp(frame['route'])})


def _declaration(session, combat, declaration, carrier):
    _require_movement_receipts(session, str(combat.id), [declaration])
    response = combat_receipt(session, declaration['key']).response
    payload = declaration['payload']
    history = response.get('ready_action') or {}
    if (response.get('action') != 'ready_action' or not (response.get('turn_state') or {}).get('action_used')
            or history.get('action_type') != 'move' or history.get('actor_id') != carrier
            or history.get('target_id') != payload.get('target_id')
            or history.get('ready_declaration_origin') != {key: declaration[key] for key in ('key', 'payload')}
            or history.get('move_to') != {'x': payload.get('move_to_x'), 'y': payload.get('move_to_y')}):
        raise HTTPException(409, STALE)
    return history


def capture_ready_move_parent(session, combat, character, ready, req, frame, *, release):
    from api.combat.schemas import MoveRequest
    from services.combat_ai_move_continuation_service import require_ai_move_fall_parent
    from services.combat_evasive_service import move_command_payload

    declaration = ready.get('ready_declaration_origin')
    if (not declaration or frame.get('kind') is not None or frame.get('phase') != 'ready'
            or not frame.get('route') or ready.get('_movement_depth', 0) != 0):
        return None
    owner, carrier = ready['_movement_owner_id'], str(character.id)
    order, index = combat.turn_order or [], combat.current_turn_index or 0
    if not 0 <= index < len(order) or str(order[index]['character_id']) != owner:
        return None
    request = MoveRequest.model_validate(frame['request'])
    if not request.request_id or request.entity_id != owner:
        return None
    ai_parent = require_ai_move_fall_parent(session, combat, owner, frame)
    requires_ai_turn = bool(order[index].get('is_enemy'))
    if requires_ai_turn and ai_parent is None:
        return None
    declaration = {**deepcopy(declaration), 'actor_id': carrier}
    history = _declaration(session, combat, declaration, carrier)
    if any(history.get(key) != ready.get(key) for key in ('target_id', 'move_from', 'move_to', 'trigger_match')):
        raise HTTPException(409, STALE)
    root = {'key': f'move:{request.request_id}', 'actor_id': owner, 'payload': move_command_payload(request)}
    _require_movement_receipts(session, str(combat.id), [root])
    response = combat_receipt(session, root['key']).response
    if (not response.get('pending_movement') or response.get('entity_id') != owner
            or (response.get('reaction_prompt') or {}).get('pending_reaction_id') != req.pending_reaction_id
            or (response.get('reaction_prompt') or {}).get('reactor_character_id') != carrier):
        raise HTTPException(409, STALE)
    return {'declaration': declaration, 'release': release, 'root': root, 'root_stamp': _root_stamp(frame),
        'root_movement_used': get_turn_state(combat, owner)['movement_used'],
        'root_cost': response.get('movement_cost'), 'requires_ai_turn': requires_ai_turn}


def ready_parent_frame(combat, frame):
    source = frame.get('source') or {}
    saved = source.get('ready_move_origin') or {}
    origin = saved.get('root') or {}
    owner = origin.get('actor_id')
    parent = movement_frame(combat, owner, 0) if owner else None
    if (not parent or parent.get('kind') is not None or parent.get('phase') != 'ready'
            or source.get('parent_owner_id') != owner or source.get('parent_depth') != 0
            or parent.get('turn_token') != frame.get('turn_token') or not movement_origin_matches(combat, owner, parent)
            or get_turn_state(combat, owner).get('movement_used') != saved.get('root_movement_used')):
        return None
    try:
        if _root_stamp(parent) != saved['root_stamp']:
            return None
    except (KeyError, TypeError, ValueError):
        return None
    return parent


def require_ready_move_origins(session, combat, window, carrier, frame):
    from services.combat_ai_move_continuation_service import require_ai_move_fall_parent

    parent = ready_parent_frame(combat, frame)
    if parent is None:
        raise HTTPException(409, STALE)
    saved = frame['source']['ready_move_origin']
    declaration, root, release = (saved[key] for key in ('declaration', 'root', 'release'))
    ai_parent = require_ai_move_fall_parent(session, combat, root['actor_id'], parent)
    if saved.get('requires_ai_turn') and ai_parent is None:
        raise HTTPException(409, STALE)
    history = _declaration(session, combat, declaration, carrier)
    if (declaration['actor_id'] != carrier or release['actor_id'] != carrier
            or release['key'] != f"reaction:{window.cast_state['movement_request_id']}"
            or release['payload'].get('reaction_type') != 'ready_move'
            or release['payload'].get('target_id') not in (None, history['target_id'])
            or release['payload'].get('character_id') != carrier
            or {axis: frame['plan']['to'][axis] for axis in ('x', 'y')} != history['move_to']):
        raise HTTPException(409, STALE)
    root_response, release_response = [require_waiting_receipt(session, window,
        origin['key'], origin['actor_id'], origin['payload']).response for origin in (root, release)]
    for receipt in (root_response, release_response):
        prompt = receipt['reaction_prompt']
        if (prompt.get('pending_reaction_id') != window.reaction_id
                or prompt.get('reactor_character_id') != window.reactor_id):
            raise HTTPException(409, STALE)
    nested = release_response.get('movement_result') or {}
    current = frame['result']
    if (root_response.get('entity_id') != root['actor_id'] or release_response.get('actor_id') != carrier
            or root_response.get('movement_cost') != saved['root_cost']
            or root_response.get('movement_used') != saved['root_movement_used']):
        raise HTTPException(409, STALE)
    snapshot = window.cast_state['fall_snapshot']
    events = snapshot['events'] if snapshot.get('version') == 2 else [snapshot['event']]
    expected = [(root['actor_id'], parent['origin']), (carrier, frame['origin'])]
    expected.extend((event['target_id'], event['position']) for event in events)
    for receipt in (root_response, release_response, nested):
        positions = receipt.get('entity_positions') or {}
        if any(positions.get(identity) != position for identity, position in expected):
            raise HTTPException(409, STALE)
    for entries in (parent.get('ready_actions', []), root_response.get('ready_action_results', []),
            nested.get('ready_action_results', [])):
        child = next((entry for entry in reversed(entries)
            if entry.get('actor_id') == carrier and entry.get('action_type') == 'move'), None)
        if (not child or not child.get('reaction_used') or not child.get('pending_movement')
                or child.get('target_id') != history['target_id']
                or any(child.get(key) != current.get(key) for key in _STEP)):
            raise HTTPException(409, STALE)
    return root_response
