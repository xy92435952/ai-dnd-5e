"""Suspend Ready frames under supported movement roots during actual arrivals."""
from copy import deepcopy
from contextvars import ContextVar

from models import Character
from services.combat_movement_frame_service import _frames, movement_frame, save_movement_frame, take_movement_frame
from services.combat_turn_state_service import get_turn_state, save_turn_state

_return_route_frames = ContextVar('ready_return_route_frames', default=frozenset())


def ready_return_source(combat, source):
    from services.combat_banishment_return_move_service import _ordinary_owner
    if (source or {}).get('kind') not in {'ready', 'movement_hit'}:
        return False
    if _ordinary_owner.get():
        return True
    if source.get('parent_owner_id') is None or source.get('parent_depth') is None:
        return False
    if (source['parent_owner_id'], source['parent_depth']) in _return_route_frames.get():
        return True
    seen = set()
    while source.get('kind') in {'ready', 'movement_hit'}:
        owner, depth = source.get('parent_owner_id'), source.get('parent_depth')
        if owner is None or depth is None:
            return False
        if (owner, depth) in seen:
            return False
        seen.add((owner, depth))
        parent = movement_frame(combat, owner, depth)
        if not parent:
            return False
        if parent.get('kind') == 'banishment_return':
            return True
        if not parent.get('kind'):
            return bool(parent.get('route') and (parent.get('request') or {}).get('request_id'))
        source = parent.get('source') or {}
        if parent.get('kind') == 'reaction' and source.get('kind') == 'maneuver':
            return True
        if parent.get('kind') == 'pushing' and source.get('kind') == 'pushing':
            return True
    return False


async def nested_return_chain(db, session, combat, root_owner, *, root_kind=None):
    from services.combat_ready_move_continuation_service import parent_frames
    candidates = [(str(owner), frame) for owner, state in (combat.turn_states or {}).items()
        for frame in _frames(state) if frame.get('return_checkpoint') and frame.get('depth', 0) > 0]
    for owner, frame in sorted(candidates, key=lambda item: item[1]['depth'], reverse=True):
        chain = await parent_frames(db, session, combat, owner, frame)
        if chain[-1][0] == str(root_owner) and chain[-1][1].get('kind') == root_kind:
            return chain
    return []


async def capture_nested_return(db, session, combat, root_owner, *, root_kind=None):
    from services.combat_banishment_return_move_service import AFTER
    from services.combat_evasive_service import stop_evasive
    chain = await nested_return_chain(db, session, combat, root_owner, root_kind=root_kind)
    saved, receipts = [], []
    for owner, frame in chain:
        stop_evasive(owner)
        take_movement_frame(combat, owner, frame.get('depth', 0))
        state = get_turn_state(combat, owner)
        after = state.pop(AFTER, None)
        save_turn_state(combat, owner, state)
        frame = deepcopy(frame)
        frame.pop('return_checkpoint', None)
        saved.append({'owner_id': owner, 'frame': frame, 'after_damage': after})
        receipts.extend(deepcopy([*frame.get('child_receipts', []), *frame.get('protection_receipts', []),
            *((after or {}).get('receipts') or [])]))
    return saved, receipts


async def resume_nested_return(db, session, combat, frame, *, return_chain=False):
    from services.combat_incoming_attack_service import offer_after_incoming_damage
    from services.combat_ready_move_continuation_service import advance_movement_chain
    from services.character_control_service import character_operator
    from services.combat_ai_control_service import ai_combat_driver_user_id
    saved = deepcopy(frame['nested_frames'])
    # Restore shallow frames first, including two depths owned by one creature.
    for item in reversed(saved):
        parent, owner = item['frame'], item['owner_id']
        position = (combat.entity_positions or {}).get(owner)
        if position and parent['origin'] != position:
            parent['origin'] = deepcopy(position)
            if not parent.get('kind'):
                parent['return_displaced'] = True
        save_movement_frame(combat, owner, parent)
    deepest = saved[0]
    after = deepest.get('after_damage')
    waiting = None
    if after:
        target = await db.get(Character, after['target_id'])
        if target:
            waiting = await offer_after_incoming_damage(db, session, combat, target, after['pending_hit'], after['damage'])
    actor = await db.get(Character, frame['actor_id'])
    operator = await character_operator(db, session, actor) if actor else await ai_combat_driver_user_id(db, session)
    chain = await advance_movement_chain(db, session=session, combat=combat,
        owner_id=deepest['owner_id'], frame=deepest['frame'], waiting=waiting, user_id=operator)
    return chain if return_chain else chain[2]
