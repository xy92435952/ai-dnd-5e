"""Connect legendary and lair displacement to their paid boss save frame."""
from fastapi import HTTPException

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
validate_boss_fall = _parent.validate_fall
save_boss_fall_wait = _parent.save_wait
cancel_boss_fall = _parent.cancel_wait
require_boss_fall_concentration = _parent.require_concentration


async def advance_boss_displacement(db, session, combat, frame, event, target, *, direction, steps):
    movement, prompt = await _parent.advance_displacement(db, session, combat, frame, event, target,
        direction=direction, steps=steps)
    if movement and 'reason' in movement:
        # Historic boss no-move results omit the requested distance.
        movement.pop('requested_distance_ft', None)
    return movement, prompt


async def settle_boss_fall(db, session, combat, caster, req, pending, fall, frame, event, *, effect=None, user_id=None):
    from services.combat_boss_save_damage_service import resume

    reaction = await _parent.settle_fall(db, session, combat, caster, pending, fall, frame, event, effect=effect)
    result = await resume(db, session, combat, user_id=user_id)
    return {**result, 'reaction_effect': reaction}


async def resume_boss_fall_concentration(db, *, session, combat, character, req, continuation, save, user_id=None):
    from services.combat_boss_save_damage_service import resume

    hazard = _parent.finish_concentration(db, session, combat, character, req, continuation)
    # Extend the reaction response without modifying the persisted parent action receipt.
    result = dict(await resume(db, session, combat, user_id=user_id))
    return add_fall_concentration_result(result, hazard, save)
