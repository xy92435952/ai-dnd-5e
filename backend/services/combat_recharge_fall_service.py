"""Connect charged push and pull actions to the shared mapped fall sequence."""
from copy import deepcopy

from fastapi import HTTPException

from services import combat_forced_fall_group_service as groups
from services.combat_forced_fall_service import (
    ForcedFallContinuation, add_fall_save_result, plan_forced_displacement,
)
from services.combat_recharge_sequence_service import require_recharge_frame, save_recharge_frame
from services.combat_tactical_service import TOTAL_COVER_TERRAIN, WALL_TERRAIN

MARKER = 'recharge_fall'
SOURCE = 'ai_recharge_fall'
PROGRESS = 'recharge_displacement'
STALE = '原充能位移、坠落或反应已改变，请刷新。'


def _tiles(ability, direction):
    try:
        feet = int(ability.get(f'{direction}_distance_ft') or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(1, feet // 5) if feet > 0 else 0


def _direction_and_steps(ability):
    steps = _tiles(ability, 'push')
    return ('push', steps) if steps else ('pull', _tiles(ability, 'pull'))


OBSTACLES = frozenset(WALL_TERRAIN | TOTAL_COVER_TERRAIN)


async def _project_paid_prompt(db, session, combat, window):
    from services.combat_recharge_feather_fall_counterspell_service import counter_prompt, parent_matches

    if not window.reactor_id or not parent_matches(combat, window):
        raise HTTPException(409, STALE)
    return await counter_prompt(db, session, combat, window)


_parent = ForcedFallContinuation(MARKER, SOURCE, PROGRESS, STALE, OBSTACLES, 'obstacle',
    require_recharge_frame, save_recharge_frame, _project_paid_prompt)


def validate_recharge_fall(combat, req, pending, *, wait_id=None):
    if pending.get(groups.GROUP):
        return groups.validate_group(combat, req, pending, _parent, wait_id=wait_id)
    return _parent.validate_fall(combat, req, pending, wait_id=wait_id)


def save_recharge_fall_wait(combat, frame, event, wait_id):
    if frame.get(groups.GROUP):
        groups.save_group_wait(combat, frame, _parent, wait_id)
    else:
        _parent.save_wait(combat, frame, event, wait_id)


def cancel_recharge_fall(combat, frame, event, *, wait_id):
    if frame.get(groups.GROUP):
        return groups.cancel_group(combat, frame, _parent, wait_id)
    return _parent.cancel_wait(combat, frame, event, wait_id=wait_id)


def require_recharge_fall_concentration(combat, character, req, continuation):
    member_index = groups.concentration_member_index(combat, continuation, _parent)
    return _parent.require_concentration(combat, character, req, continuation, member_index=member_index)


def plan_recharge_displacement(combat, *, actor_id, target_id, target_name, ability, save_detail,
        protected=False):
    direction, steps = _direction_and_steps(ability)
    return plan_forced_displacement(combat, actor_id=actor_id, target_id=target_id,
        target_name=target_name, direction=direction, steps=steps, save_detail=save_detail,
        protected=protected, obstacles=OBSTACLES, obstacle_reason='obstacle')


async def advance_recharge_displacement(db, session, combat, frame, event, target):
    if frame.get(groups.GROUP):
        prompt = await groups.advance_group(db, session, combat, frame, _parent)
        return deepcopy(event[PROGRESS]['movement']), prompt
    direction, steps = _direction_and_steps(frame['ability'])
    return await _parent.advance_displacement(db, session, combat, frame, event, target,
        direction=direction, steps=steps)


async def prepare_recharge_group_displacement(db, session, combat, frame, *, prepare_target):
    direction, steps = _direction_and_steps(frame['ability'])
    return await groups.prepare_group_displacement(db, session, combat, frame, _parent,
        direction=direction, steps=steps, prepare_target=prepare_target)


def recharge_group_landing_targets(frame):
    group = frame.get(groups.GROUP) or {}
    if group.get('stage') != 'landing':
        return ()
    return (frame['targets'][i] for i in group['indexes']
        if frame['targets'][i][PROGRESS]['movement'].get('fall'))


async def settle_recharge_fall(db, session, combat, caster, req, pending, fall, frame, event, *, effect=None):
    from api.combat.ai_turn_special import resume

    if pending.get(groups.GROUP):
        reaction = await groups.settle_group(db, session, combat, frame, _parent, caster, effect=effect)
    else:
        reaction = await _parent.settle_fall(db, session, combat, caster, pending, fall, frame, event, effect=effect)
    result = await resume(db, session, combat)
    result['reaction_effect'] = reaction
    return result


async def resume_recharge_fall_concentration(db, *, session, combat, character, req, continuation, save):
    from api.combat.ai_turn_special import resume

    member_index = groups.concentration_member_index(combat, continuation, _parent)
    hazard = await _parent.finish_landing_save(db, session, combat, character, req, continuation, save,
        member_index=member_index)
    result = await resume(db, session, combat)
    return add_fall_save_result(result, hazard, save,
        control_damage='hazard_control_checkpoint' in continuation)
