"""Resolve Fireball's point of origin and reachability inside its radius."""
from collections import deque

from fastapi import HTTPException

from services.combat_area_target_service import SOLID_AREA_TERRAIN, area_point
from services.combat_core_spell_service import field, resolve_target
from services.combat_grid_service import chebyshev_distance
from services.combat_movement_cost_service import build_movement_path_cells
from services.combat_tactical_service import terrain_kind


# Project ruling 16 (2026-11-22): keep a reachable path within the 20-foot
# straight-line radius; the detour does not consume an additional path budget.
FIREBALL_SPREAD_RULE = 'radius_only'
FIREBALL_SPREAD_LIMITS = {'radius_only': None, 'route_limit': 4}


def fireball_point(value):
    try:
        return area_point(value)
    except HTTPException:
        raise HTTPException(400, '火球术需要棋盘内明确的同平面格子。') from None


def fireball_center(caster_position, requested, grid):
    """Resolve the eruption point before applying the separate spread rule."""
    origin = fireball_point(caster_position)
    destination = fireball_point(requested)
    if chebyshev_distance(origin, destination) * 5 > 150:
        raise HTTPException(400, '请选择150尺内的火球术爆点。')

    # Opaque full-cover cells break the clear path. Represent the near side
    # on this planar board by the last unobstructed cell along the cast.
    reachable = (origin['x'], origin['y'])
    terrain = grid or {}
    for cell in build_movement_path_cells(origin, destination):
        adjacent = (cell['x'], cell['y'])
        if fireball_step_blocked(terrain, reachable, adjacent):
            return {'x': reachable[0], 'y': reachable[1]}
        reachable = adjacent
    return destination


def fireball_inside_radius(center, point):
    dx, dy = point['x'] - center['x'], point['y'] - center['y']
    return dx * dx + dy * dy <= 16


def fireball_step_blocked(grid, previous, next_cell):
    previous_x, previous_y = previous
    x, y = next_cell

    def solid(column, row):
        return terrain_kind(grid.get(f'{column}_{row}')) in SOLID_AREA_TERRAIN

    if solid(x, y):
        return True
    diagonal = x != previous_x and y != previous_y
    return diagonal and solid(x, previous_y) and solid(previous_x, y)


def fireball_spread_paths(center, grid):
    """Return shortest routes in five-foot steps inside the outer radius."""
    origin = (center['x'], center['y'])
    terrain = grid or {}
    paths = {origin: (origin,)}
    queue = deque([origin])
    while queue:
        current = queue.popleft()
        x, y = current
        for next_x in range(max(0, x - 1), min(20, x + 2)):
            for next_y in range(max(0, y - 1), min(12, y + 2)):
                adjacent = (next_x, next_y)
                if adjacent in paths:
                    continue
                if not fireball_inside_radius(center, {'x': next_x, 'y': next_y}):
                    continue
                if fireball_step_blocked(terrain, current, adjacent):
                    continue
                paths[adjacent] = (*paths[current], adjacent)
                queue.append(adjacent)
    return paths


def fireball_affected_cells(caster_position, requested, grid, *, max_spread_steps):
    eruption = fireball_center(caster_position, requested, grid)
    paths = fireball_spread_paths(eruption, grid)
    affected = {cell: path for cell, path in paths.items()
        if max_spread_steps is None or len(path) - 1 <= max_spread_steps}
    return eruption, affected


def fireball_cover_origin(path, target, grid):
    """Find where the fire's open approach to the target begins."""
    for x, y in path:
        origin = {'x': x, 'y': y}
        if fireball_center(origin, target, grid) == target:
            return origin


async def prepare_fireball_area(db, *, session, combat, caster, caster_id, center,
        enemies, max_spread_steps):
    """Capture one cast under an explicitly supplied project distance rule."""
    from services.combat_banishment_service import is_banished
    from services.combat_fireball_object_service import (
        collect_fireball_objects, prepare_fireball_object_targets,
    )
    from services.combat_presence_service import require_present
    from services.combat_spell_cover_service import analyze_spell_save_cover
    from services.dnd_rules import get_life_state
    from services.session_access_service import assert_character_in_session
    from services.weapon_bond_service import plane_of

    require_present(caster, status_code=400)
    if combat is None:
        raise HTTPException(400, '火球术需要当前战场。')
    grid, positions = combat.grid_data or {}, combat.entity_positions or {}
    eruption, affected = fireball_affected_cells(positions.get(str(caster_id)), center, grid,
        max_spread_steps=max_spread_steps)
    identities = list(dict.fromkeys([str(row['character_id']) for row in combat.turn_order or []
        if isinstance(row, dict) and row.get('character_id')] + [str(key) for key in positions]))
    caster_plane = plane_of(caster, session)
    creature_ids, cover = [], {}
    for identity in identities:
        actor = await resolve_target(db, enemies, identity)
        if actor is None or is_banished(actor) or get_life_state(actor) == 'dead':
            continue
        if not isinstance(actor, dict):
            await assert_character_in_session(actor, session, db)
        if plane_of(actor, session) != caster_plane or field(actor, 'present', True) is False:
            continue
        point = fireball_point(positions.get(identity))
        route = affected.get((point['x'], point['y']))
        if route is None:
            continue
        creature_ids.append(identity)
        cover[identity] = analyze_spell_save_cover(grid_data=grid,
            positions=positions, caster_id=caster_id, target_id=identity,
            spell={'name_en': 'Fireball', 'template': 'sphere'}, save_ability='dex',
            aoe_center=fireball_cover_origin(route, point, grid))

    object_ids = []
    for obj in collect_fireball_objects(session, combat):
        point = fireball_point(obj['position'])
        if (point['x'], point['y']) in affected:
            object_ids.append(obj['id'])
    from services.combat_prop_service import combustible_props
    fire_props = combustible_props(grid, affected)
    return {'version': 4, 'kind': 'fireball', 'center': eruption, **({'fire_props': fire_props} if fire_props else {}),
        'creature_ids': creature_ids, 'inorganic_ids': [], 'save_cover': cover,
        'objects': prepare_fireball_object_targets(session, combat, object_ids)}
