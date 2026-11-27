"""Connect legendary and lair displacement to their paid boss save frame."""
from copy import deepcopy

from fastapi import HTTPException

from services import combat_boss_fall_group_service as groups
from services.combat_boss_save_damage_service import require_boss_frame, save_boss_frame
from services.combat_forced_fall_service import (
    ForcedFallContinuation, add_fall_concentration_result,
)


MARKER = 'boss_fall'
SOURCE = 'boss_fall_damage'
PROGRESS = 'boss_displacement'
STALE = '原传奇或巢穴位移、坠落或反应已改变，请刷新。'
OBSTACLES = frozenset({'wall', 'total_cover', 'blocked', 'impassable'})


def _boss_cell_kind(value):
    if isinstance(value, dict):
        value = value.get('terrain') or value.get('type')
    return str(value or '').lower()


async def _project_paid_prompt(db, session, combat, window):
    from services.combat_boss_feather_fall_counterspell_service import counter_prompt, parent_matches

    if not window.reactor_id or not parent_matches(combat, window):
        raise HTTPException(409, STALE)
    return await counter_prompt(db, session, combat, window)


_parent = ForcedFallContinuation(MARKER, SOURCE, PROGRESS, STALE, OBSTACLES, 'blocked_terrain',
    require_boss_frame, save_boss_frame, _project_paid_prompt, block_corners=False, cell_kind=_boss_cell_kind)
def validate_boss_fall(combat, req, pending, *, wait_id=None):
    if pending.get(groups.GROUP):
        return groups.validate_group(combat, req, pending, _parent, wait_id=wait_id)
    fall, frame, event = _parent.validate_fall(combat, req, pending, wait_id=wait_id)
    selected = getattr(req, 'feather_fall_target_ids', None)
    if selected is not None and (req.reaction_type != 'feather_fall' or selected != [fall['target_id']]):
        raise HTTPException(409, STALE)
    return fall, frame, event


def save_boss_fall_wait(combat, frame, event, wait_id):
    if frame.get(groups.GROUP):
        groups.save_group_wait(combat, frame, _parent, wait_id)
    else:
        _parent.save_wait(combat, frame, event, wait_id)


def cancel_boss_fall(combat, frame, event, *, wait_id):
    if frame.get(groups.GROUP):
        return groups.cancel_group(combat, frame, _parent, wait_id)
    return _parent.cancel_wait(combat, frame, event, wait_id=wait_id)


def require_boss_fall_concentration(combat, character, req, continuation):
    member_index = groups.concentration_member_index(combat, continuation, _parent)
    return _parent.require_concentration(combat, character, req, continuation, member_index=member_index)


async def prepare_boss_group_displacement(db, session, combat, frame, *, direction, steps, prepare_target):
    group = frame.get(groups.GROUP)
    if group and group['stage'] != 'preparing':
        return None
    if group is None:
        plans = await groups.preview_group(db, session, combat, frame, _parent, direction=direction, steps=steps)
        if not plans:
            return None
        group = frame[groups.GROUP] = {'stage': 'preparing',
            'indexes': list(range(frame['target_index'], plans[-1][0] + 1)), 'cursor': 0}
        save_boss_frame(combat, frame)

    # Finish each candidate's original damage consequences before its drop is
    # real. A concentration choice still points to that candidate's action index.
    while group['cursor'] < len(group['indexes']):
        frame['target_index'] = group['indexes'][group['cursor']]
        _, prompt = await prepare_target(db, session, combat, frame)
        if prompt:
            return prompt
        group['cursor'] += 1
        save_boss_frame(combat, frame)

    frame['target_index'] = group['indexes'][0]
    frame.pop(groups.GROUP)
    save_boss_frame(combat, frame)
    plans = await groups.preview_group(db, session, combat, frame, _parent, direction=direction, steps=steps,
        indexes=group['indexes'])
    if plans:
        return await groups.stage_group(db, session, combat, frame, _parent, plans)
    return None


async def advance_boss_displacement(db, session, combat, frame, event, target, *, direction, steps):
    if frame.get(groups.GROUP):
        prompt = await groups.advance_group(db, session, combat, frame, _parent)
        return deepcopy(event[PROGRESS]['movement']), prompt
    movement, prompt = await _parent.advance_displacement(db, session, combat, frame, event, target,
        direction=direction, steps=steps)
    if movement and 'reason' in movement:
        # Historic boss no-move results omit the requested distance.
        movement.pop('requested_distance_ft', None)
    return movement, prompt


async def settle_boss_fall(db, session, combat, caster, req, pending, fall, frame, event, *, effect=None, user_id=None):
    from services.combat_boss_save_damage_service import resume

    if pending.get(groups.GROUP):
        reaction = await groups.settle_group(db, session, combat, frame, _parent, caster, effect=effect)
    else:
        reaction = await _parent.settle_fall(db, session, combat, caster, pending, fall, frame, event, effect=effect)
    result = await resume(db, session, combat, user_id=user_id)
    return {**result, 'reaction_effect': reaction}


async def resume_boss_fall_concentration(db, *, session, combat, character, req, continuation, save, user_id=None):
    from services.combat_boss_save_damage_service import resume

    member_index = groups.concentration_member_index(combat, continuation, _parent)
    hazard = _parent.finish_concentration(db, session, combat, character, req, continuation, member_index=member_index)
    # Extend the reaction response without modifying the persisted parent action receipt.
    result = dict(await resume(db, session, combat, user_id=user_id))
    return add_fall_concentration_result(result, hazard, save)
