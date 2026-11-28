"""AI spell templates use the same geometry as player spell targeting."""
from fastapi import HTTPException

from services.combat_area_cast_service import is_fireball, is_shatter
from services.combat_spell_aoe_geometry_service import filter_spell_aoe_targets
from services.combat_spell_cover_service import parse_grid_position
from services.combat_tactical_service import get_cover_analysis


def planned_area_targets(spell, actor_id, target_id, hostiles, friends, positions, grid_data, *, spell_level=None):
    from services.combat_banishment_service import is_banished
    if any(str(e['id']) == str(actor_id) and is_banished(e) for e in hostiles + friends):
        return []
    hostiles = [e for e in hostiles if not is_banished(e)]
    friends = [e for e in friends if not is_banished(e)]
    center = positions.get(str(target_id))
    origin = positions.get(str(actor_id))
    if not center or not origin:
        return []
    all_entities = hostiles + friends
    if is_fireball(spell):
        from services.combat_fireball_target_service import (
            FIREBALL_SPREAD_LIMITS, FIREBALL_SPREAD_RULE, fireball_affected_cells,
        )
        if FIREBALL_SPREAD_RULE in FIREBALL_SPREAD_LIMITS:
            try:
                _, cells = fireball_affected_cells(origin, center, grid_data,
                    max_spread_steps=FIREBALL_SPREAD_LIMITS[FIREBALL_SPREAD_RULE])
            except HTTPException:
                return []
            affected = set()
            for entity in all_entities:
                key = str(entity['id'])
                point = parse_grid_position(positions.get(key))
                if point and (point['x'], point['y']) in cells:
                    affected.add(key)
            return _hostile_area_targets(affected, hostiles, friends)

    from services.combat_area_cast_service import is_supported_area_spell
    from services.combat_confusion_cast_service import (
        confusion_affects, confusion_center, confusion_radius, is_confusion,
    )
    from services.combat_slow_cast_service import is_slow
    if is_slow(spell):
        return planned_slow_targets(origin, center, target_id, hostiles, positions, grid_data)
    from services.combat_core_spell_service import is_sleep
    if is_sleep(spell):
        from services.combat_area_target_service import sphere_affects, spell_sphere_center
        try:
            center = spell_sphere_center(origin, center, grid_data, '睡眠术')
        except HTTPException:
            return []
        affected = {str(row['id']) for row in all_entities
            if sphere_affects(center, positions.get(str(row['id'])), grid_data, 20)}
    elif is_confusion(spell):
        try:
            center = confusion_center(origin, center, grid_data)
        except HTTPException:
            return []
        radius = confusion_radius(spell_level or spell['level'])
        affected = {str(row['id']) for row in all_entities
            if confusion_affects(center, positions.get(str(row['id'])), grid_data, radius)}
    elif is_shatter(spell):
        from services.combat_area_target_service import area_point, shatter_affects, shatter_center

        try:
            center = shatter_center(origin, center, grid_data)
            affected = set()
            for entity in all_entities:
                identity = str(entity['id'])
                if identity in positions and shatter_affects(center, area_point(positions[identity]), grid_data):
                    affected.add(identity)
        except HTTPException:
            return []
    elif spell.get('name_en') == 'Ice Storm' and is_supported_area_spell(spell):
        from services.combat_ice_storm_target_service import (
            ice_storm_cylinder_contains, ice_storm_terrain_cells, resolve_ice_storm_center,
        )
        try:
            center = resolve_ice_storm_center(origin, {'x': center.get('x'), 'y': center.get('y')}, grid_data or {})
        except HTTPException:
            return []
        cells = set(ice_storm_terrain_cells(center, grid_data or {}))
        affected = set()
        for entity in all_entities:
            identity = str(entity['id'])
            point = positions.get(identity)
            if ice_storm_cylinder_contains(center, point) and f"{point['x']}_{point['y']}" in cells:
                affected.add(identity)
    elif spell.get('name_en') == 'Thunderwave' and is_supported_area_spell(spell):
        from services.combat_area_target_service import shatter_path_blocked
        from services.combat_thunderwave_target_service import (
            thunderwave_aim_direction, thunderwave_member, valid_thunderwave_position,
        )
        if not valid_thunderwave_position(origin):
            return []
        try:
            direction = thunderwave_aim_direction(origin, center)
        except HTTPException:
            return []
        affected = set()
        for entity in all_entities:
            identity = str(entity['id'])
            point = positions.get(identity)
            if (valid_thunderwave_position(point) and thunderwave_member(origin, direction, point)
                    and not shatter_path_blocked(grid_data or {}, origin, point)):
                affected.add(identity)
        if str(target_id) not in affected:
            return []
    elif spell.get('name_en') == 'Lightning Bolt' and is_supported_area_spell(spell):
        from services.combat_area_target_service import area_point
        from services.combat_lightning_bolt_geometry import lightning_bolt_cells
        from services.combat_lightning_bolt_target_service import lightning_bolt_direction
        try:
            start = area_point(origin)
            direction = lightning_bolt_direction(None, origin=start, center=center)
        except HTTPException:
            return []
        cells = lightning_bolt_cells(start, direction, grid_data or {})
        affected = set()
        for entity in all_entities:
            identity = str(entity['id'])
            position = parse_grid_position(positions.get(identity))
            if position and (position['x'], position['y']) in cells:
                affected.add(identity)
    else:
        area = filter_spell_aoe_targets(spell=spell, target_ids=[str(e['id']) for e in all_entities],
            positions=positions, caster_id=str(actor_id), aoe_center=center)
        if not area.geometry_applied:
            return []
        affected = {key for key in area.target_ids
            if not get_cover_analysis(grid_data or {}, origin, positions.get(key))['blocks_target']}
    return _hostile_area_targets(affected, hostiles, friends)



def _hostile_area_targets(affected, hostiles, friends):
    # Do not choose friendly fire. The engine still settles actual saves/damage.
    if affected & {str(e['id']) for e in friends}:
        return []
    return [str(e['id']) for e in hostiles if str(e['id']) in affected and e.get('hp_current', 0) > 0]


def planned_slow_targets(start, center, target_id, hostiles, positions, grid, *,
        include_origin=True, require_primary=True):
    """Select eligible enemies; allied occupants never occupy a Slow target slot."""
    from services.combat_banishment_service import is_banished
    from services.combat_slow_cast_service import SLOW_MAX_TARGETS, slow_member, slow_origin, slow_placement

    try:
        requested, face = slow_placement(center)
        origin = slow_origin(start, requested, grid)
    except HTTPException:
        return []
    eligible = [str(actor['id']) for actor in hostiles
        if actor.get('hp_current', 0) > 0 and not is_banished(actor) and actor.get('present', True)
        and 'slowed' not in (actor.get('conditions') or [])
        and slow_member(origin, face, positions.get(str(actor['id'])), grid, include_origin=include_origin)]
    primary = str(target_id)
    if primary not in eligible:
        return [] if require_primary else eligible[:SLOW_MAX_TARGETS]
    return [primary, *(identity for identity in eligible if identity != primary)][:SLOW_MAX_TARGETS]
