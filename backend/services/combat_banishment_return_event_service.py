"""Durable arrival facts for Banishment; no damage, reaction payment or commits.

Captured inside the lifecycle transaction, after all targets in that return batch
have been placed. B2 consumes these facts; GET and retries must never rebuild them.
"""
from copy import deepcopy
from hashlib import sha256
import json

from services.combat_action_rules_service import can_take_reaction
from services.combat_core_spell_service import field
from services.combat_fear_service import can_see_fear_source
from services.combat_hazard_service import describe_movement_hazard
from services.combat_spell_cover_service import parse_grid_position
from services.weapon_bond_service import plane_of


def return_event_id(combat_id, cast_id, target_id):
    identity = json.dumps([str(combat_id), str(cast_id), str(target_id)], separators=(',', ':'))
    return 'banishment-return:' + sha256(identity.encode()).hexdigest()


def landing_position(fall):
    return {**fall['position'], 'z': fall['landing_z_ft']}


def arrival_position(event):
    return (event.get('fall_result') or {}).get('position') or event['position']


def ready_matches_return(ready, *, actor_id, target_id, actor_position, position):
    """Project ruling: visible arrival matches enters reach or the fixed square.

    Existing Ready reach templates use five feet, not the held weapon's reach.
    Absence has no old board square; the pre-banishment square is not an origin.
    """
    if (ready.get('action_type') not in {'attack', 'spell', 'move'}
            or ready.get('trigger') != 'target_moves'
            or str(actor_id) == str(target_id)
            or str(ready.get('target_id')) != str(target_id)):
        return False
    if actor_position is None or position is None:
        return False
    from services.combat_ready_action_service import at_ready_square, normalize_ready_trigger_match, ready_grid_distance
    match = normalize_ready_trigger_match(ready.get('trigger_match'))
    if match == 'any_movement':
        return True
    if match == 'enters_reach':
        distance = ready_grid_distance(actor_position, position,
            include_elevation=bool(ready.get('ready_illusion_cast')))
        return distance is not None and distance <= 1
    return match == 'enters_square' and at_ready_square(position, ready.get('trigger_square'))


def _ready_candidates(combat, session, actors, target_id, position, expired_actor_id):
    target = actors[target_id]
    positions = combat.entity_positions or {}
    states = combat.turn_states or {}
    order = [str(row.get('character_id') or row.get('id') or '') for row in combat.turn_order or []]
    candidates = []
    # Initiative order is stable, including actors absent from an old turn order.
    for actor_id in dict.fromkeys([*order, *sorted(states)]):
        actor = actors.get(actor_id)
        state = states.get(actor_id) or {}
        ready = state.get('ready_action') or {}
        raw_position = positions.get(actor_id)
        actor_position = parse_grid_position(raw_position)
        if actor_position is not None and isinstance(raw_position, dict) and 'z' in raw_position:
            actor_position['z'] = raw_position['z']
        if (actor_id == expired_actor_id or actor is None or not ready or state.get('reaction_used')
                or field(actor, 'hp_current', 0) <= 0 or not can_take_reaction(actor)
                or plane_of(actor, session).casefold() != plane_of(target, session).casefold()
                or not ready_matches_return(ready, actor_id=actor_id, target_id=target_id,
                    actor_position=actor_position, position=position)):
            continue
        if not can_see_fear_source(actor, target, actor_position, position, combat.grid_data or {}):
            continue
        candidates.append({'actor_id': actor_id, 'ready_action': deepcopy(ready),
            'actor_position': deepcopy(actor_position)})
    return candidates


def capture_return_events(combat, *, session, ledger, actors, returned, at_turn_start=False):
    """Capture only new placements supplied by the lifecycle, never legacy rows.

    The caller saves this same ledger and owns its transaction. No synthetic
    movement frame, dice, resources, action reset, visibility projection or logs.
    """
    if not returned:
        return
    sequence = max(((record.get('return_event') or {}).get('sequence', 0)
        for cast in ledger['casts'].values() for record in cast['targets'].values()), default=0)
    order = combat.turn_order or []
    index = combat.current_turn_index or 0
    turn = order[index] if 0 <= index < len(order) else {}
    current_actor = str(turn.get('character_id') or turn.get('id') or '')
    for cast_id, target_id in returned:
        record = ledger['casts'][cast_id]['targets'][target_id]
        if record['status'] != 'returned' or record.get('return_event') is not None:
            continue
        position = deepcopy(record['returned_position'])
        ready = _ready_candidates(combat, session, actors, target_id, position,
            expired_actor_id=current_actor if at_turn_start else None)
        from services.banishment_reentry_geometry_service import combat_return_frame
        from services.combat_fall_move_service import capture_fall
        frame = combat_return_frame(session, combat, ledger['casts'][cast_id])
        fall = capture_fall(combat, target_id=target_id, position=position)
        contact = landing_position(fall) if fall else position
        hazard = describe_movement_hazard(frame['grid_data'], contact)
        sequence += 1
        record['return_event'] = {
            'version': 1, 'id': return_event_id(combat.id, cast_id, target_id),
            'sequence': sequence, 'target_id': target_id, 'position': position,
            'at_turn': {'round': combat.round_number or 1, 'index': index,
                'actor_id': current_actor},
            'timing': 'turn_start' if at_turn_start else 'command',
            'status': 'queued' if ready or hazard or fall else 'complete',
            'ready_candidates': ready, 'ready_index': 0, 'hazard': None if fall else hazard,
            **({'fall': fall, 'landing_hazard': hazard} if fall else {}),
        }
