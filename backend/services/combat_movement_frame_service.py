"""Private movement frames, including a creature re-entering a nested Ready chain."""
from copy import deepcopy

from services.combat_turn_state_service import get_turn_state, save_turn_state

PENDING_MOVE = 'pending_movement_continuation'


def _frames(state):
    top = deepcopy(state.get(PENDING_MOVE))
    if not top:
        return []
    return [*top.pop('outer_frames', []), top]


def movement_frame(combat, actor_id, depth=None):
    frames = _frames(get_turn_state(combat, actor_id))
    return next((frame for frame in reversed(frames)
        if depth is None or frame.get('depth', 0) == depth), None)


def save_movement_frame(combat, actor_id, frame):
    state = get_turn_state(combat, actor_id)
    frames = [entry for entry in _frames(state) if entry.get('depth', 0) != frame.get('depth', 0)]
    frame = deepcopy(frame)
    frame.pop('outer_frames', None)
    frames.append(frame)
    _save(combat, actor_id, state, frames)
    return get_turn_state(combat, actor_id)


def take_movement_frame(combat, actor_id, depth=None):
    state = get_turn_state(combat, actor_id)
    frame = movement_frame(combat, actor_id, depth)
    if frame is not None:
        _save(combat, actor_id, state, [entry for entry in _frames(state)
            if entry.get('depth', 0) != frame.get('depth', 0)])
    return frame


def _save(combat, actor_id, state, frames):
    state.pop(PENDING_MOVE, None)
    if frames:
        frames.sort(key=lambda frame: frame.get('depth', 0))
        top = frames.pop()
        if frames:
            top['outer_frames'] = frames
        state[PENDING_MOVE] = top
    save_turn_state(combat, actor_id, state)


def movement_origin_matches(combat, owner_id, frame):
    position = (combat.entity_positions or {}).get(owner_id)
    return (frame['origin'] == position or (position is None
        and frame.get('phase') == 'ready' and frame.get('banished_during_ready') is True))
