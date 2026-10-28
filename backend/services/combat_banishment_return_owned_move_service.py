"""Suspend an arrival's Ready route while its newly created arrivals settle."""
from copy import deepcopy
from contextlib import nullcontext

from services.combat_banishment_return_hazard_service import _events
from services.combat_movement_frame_service import _frames, save_movement_frame


def owned_return_pending(combat):
    frames = [frame for state in (combat.turn_states or {}).values()
        for frame in _frames(state) if frame.get('kind') == 'banishment_return']
    frames.extend(item['frame'] for event in _events(combat)
        for item in (event.get('ready_movement') or {}).get('nested_frames', [])
        if item['frame'].get('kind') == 'banishment_return')
    if not frames:
        return None
    # Sibling arrivals already queued when Ready started are not new interrupts.
    owned = {identity for frame in frames
        for identity in [frame['return_event_id'], *frame.get('known_return_ids', [])]}
    return any(event['status'] != 'complete' and event['id'] not in owned for event in _events(combat))


async def suspend_return_move(db, session, combat, owner_id, frame):
    from services.combat_banishment_return_nested_move_service import capture_nested_return
    from services.combat_banishment_return_ready_service import save_return_ready
    save_movement_frame(combat, owner_id, frame)
    nested, receipts = await capture_nested_return(db, session, combat, owner_id, root_kind='banishment_return')
    if not nested and any(row.get('awaiting_return') for row in frame['ready_actions']):
        from services.combat_movement_frame_service import take_movement_frame
        take_movement_frame(combat, owner_id, frame['depth'])
        nested = [{'owner_id': owner_id, 'frame': deepcopy(frame), 'after_damage': None}]
    if not nested:
        from fastapi import HTTPException
        raise HTTPException(409, '返场准备移动的恢复记录缺失，请刷新。')
    save_return_ready(combat, frame['return_event_id'], ready_wait=None,
        ready_index=frame['ready_index'], ready_results=frame['ready_actions'],
        ready_movement={'actor_id': frame['turn_start_owner_id'], 'nested_frames': nested,
            'movement_receipts': receipts})
    return {'reaction_prompt': None}


async def resume_return_move(db, session, combat, event):
    from services.combat_banishment_return_nested_move_service import resume_nested_return
    from services.combat_banishment_return_ready_service import save_return_ready
    from services.state_revision_service import atomic_combat_batch, COMBAT_BATCH_KEY
    saved = deepcopy(event['ready_movement'])
    save_return_ready(combat, event['id'], ready_movement=None)
    # Child execution may flush, but the caller owns the whole parent commit.
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        return await resume_nested_return(db, session, combat, saved)
