"""Connect charged push and pull actions to the shared mapped fall sequence."""
from fastapi import HTTPException

from services.combat_forced_fall_service import (
    ForcedFallContinuation, add_fall_concentration_result, plan_forced_displacement,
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
validate_recharge_fall = _parent.validate_fall
save_recharge_fall_wait = _parent.save_wait
cancel_recharge_fall = _parent.cancel_wait
require_recharge_fall_concentration = _parent.require_concentration


def plan_recharge_displacement(combat, *, actor_id, target_id, target_name, ability, save_detail,
        protected=False):
    direction, steps = _direction_and_steps(ability)
    return plan_forced_displacement(combat, actor_id=actor_id, target_id=target_id,
        target_name=target_name, direction=direction, steps=steps, save_detail=save_detail,
        protected=protected, obstacles=OBSTACLES, obstacle_reason='obstacle')


async def advance_recharge_displacement(db, session, combat, frame, event, target):
    direction, steps = _direction_and_steps(frame['ability'])
    return await _parent.advance_displacement(db, session, combat, frame, event, target,
        direction=direction, steps=steps)


async def settle_recharge_fall(db, session, combat, caster, req, pending, fall, frame, event, *, effect=None):
    from api.combat.ai_turn_special import resume

    reaction = await _parent.settle_fall(db, session, combat, caster, pending, fall, frame, event, effect=effect)
    result = await resume(db, session, combat)
    result['reaction_effect'] = reaction
    return result


async def resume_recharge_fall_concentration(db, *, session, combat, character, req, continuation, save):
    from api.combat.ai_turn_special import resume

    hazard = _parent.finish_concentration(db, session, combat, character, req, continuation)
    result = await resume(db, session, combat)
    return add_fall_concentration_result(result, hazard, save)
