"""Rebuild a delayed automatic area cast using live positions and the original spell."""
from fastapi import HTTPException

from services.combat_ai_area_targets import planned_slow_targets
from services.combat_area_target_service import prepare_area_spell
from services.combat_core_spell_service import field, validate_core_spell
from services.combat_slow_cast_service import is_slow


def area_cell_choice(point, plan):
    """Preserve the old cube face or cylinder height when choosing a different cell."""
    if not isinstance(point, dict) or any(type(point.get(axis)) is not int for axis in ('x', 'y')):
        return None
    cell = f"{point['x']}_{point['y']}"
    height = (plan.get('requested_center') or plan.get('center') or {}).get('z', 0)
    if 'face' in plan:
        return f"{cell}_{height}:{plan['face']}"
    if plan.get('kind') in {'ice_storm', 'confusion', 'sleep'}:
        return f"{cell}_{height}"
    return cell


async def choose_live_area_aim(db, *, session, combat, caster, spell, spell_level, area, requested_center,
        primary, enemies, hostiles, allies):
    """Keep a valid aim that catches a hostile. Try other hostile locations when needed."""
    positions, grid = combat.entity_positions or {}, combat.grid_data or {}
    caster_id = str(field(caster, 'id'))
    include_origin = bool(area.get('include_origin'))
    caster_point = positions.get(caster_id)
    sleep = spell.get('name_en') == 'Sleep'
    if requested_center is None:
        saved_point = area.get('requested_center') or area.get('center')
        requested_center = area_cell_choice(saved_point, area)
    live_hostiles = {str(actor['id']): actor for actor in hostiles
        if actor.get('hp_current', 0) > 0 and actor.get('present', True) is not False}
    friendly_ids = {str(actor['id']) for actor in allies}
    if include_origin:
        friendly_ids.discard(caster_id)

    options = [(requested_center, area.get('direction'), primary, True)]
    for identity in live_hostiles:
        position = positions.get(identity)
        center = area_cell_choice(position, {'kind':'sleep', 'requested_center':position} if sleep else area)
        if center is not None:
            options.append((center, None, identity, False))

    fallback = None
    for center, direction, focus, original in options:
        selected_ids = None
        if is_slow(spell):
            selected_ids = planned_slow_targets(caster_point, center, focus, list(live_hostiles.values()),
                positions, grid, include_origin=include_origin, require_primary=False)
            if not selected_ids:
                continue
        try:
            if sleep:
                targets = await validate_core_spell(db, session=session, name='Sleep', spell=spell, caster=caster,
                    caster_id=caster_id, positions=positions, grid=grid, enemies=enemies, target_ids=[],
                    aoe_center=center, spell_level=spell_level, check_casting=False)
                plan = {'creature_ids': targets}
            else:
                plan = await prepare_area_spell(db, session=session, combat=combat, caster=caster, caster_id=caster_id,
                    spell=spell, spell_level=spell_level, center=center, direction=direction,
                    include_origin=include_origin, face_offset_ft=area.get('face_offset_ft'),
                    selected_ids=selected_ids, enemies=enemies)
        except HTTPException as exc:
            if exc.status_code != 400:
                raise
            continue

        affected = set(plan['creature_ids'])
        affected_hostiles = affected.intersection(live_hostiles)
        chosen_focus = focus if focus in affected_hostiles else next(
            (identity for identity in plan['creature_ids'] if identity in affected_hostiles), None)
        aim = {'completion_target_ids': selected_ids} if selected_ids is not None else {}
        if not original:
            aim['completion_aoe_center'] = center
        selection = (plan, chosen_focus, aim)
        if affected_hostiles and (original or not affected & friendly_ids):
            return selection
        if original and not affected & friendly_ids:
            fallback = selection  # A valid empty area can still affect terrain or objects.
    return fallback
