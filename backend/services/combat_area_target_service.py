"""Authoritative Shatter targets, independent of a client's selected creatures."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_core_spell_service import resolve_target, field
from services.combat_spell_cover_service import parse_grid_position
from services.combat_grid_service import chebyshev_distance
from services.combat_tactical_service import terrain_kind
from services.combat_movement_cost_service import build_movement_path_cells

SOLID_AREA_TERRAIN = {'wall', 'blocking', 'blocker', 'opaque', 'total_cover'}


async def prepare_area_spell(db, *, spell, direction=None, include_origin=False, face_offset_ft=None,
        spell_level=None, selected_ids=None, **kwargs):
    if spell.get('name_en') == 'Thunderwave':
        from services.combat_thunderwave_target_service import prepare_thunderwave_area
        return await prepare_thunderwave_area(db, direction=direction, include_origin=include_origin,
            face_offset_ft=0 if face_offset_ft is None else face_offset_ft, **kwargs)
    if face_offset_ft is not None:
        raise HTTPException(400, '只有雷鸣波可指定出发面偏移。')
    if spell.get('name_en') == 'Burning Hands':
        from services.combat_burning_hands_target_service import prepare_burning_hands_area
        return await prepare_burning_hands_area(db, direction=direction, include_origin=include_origin, **kwargs)
    if spell.get('name_en') == 'Lightning Bolt':
        from services.combat_lightning_bolt_target_service import prepare_lightning_bolt_area
        return await prepare_lightning_bolt_area(db, direction=direction, include_origin=include_origin, **kwargs)
    from services.combat_color_spray_service import is_color_spray, prepare_color_spray_area
    if is_color_spray(spell):
        return await prepare_color_spray_area(db, direction=direction, include_origin=include_origin, **kwargs)
    from services.combat_confusion_cast_service import is_confusion, prepare_confusion_area
    if is_confusion(spell):
        if direction is not None or include_origin:
            raise HTTPException(400, '混乱术只接受一个范围中心。')
        return await prepare_confusion_area(db, spell_level=spell_level, **kwargs)
    from services.combat_slow_cast_service import is_slow, prepare_slow_area
    if is_slow(spell):
        if direction is not None:
            raise HTTPException(400, '缓慢术的出发面必须与立方原点共同指定。')
        return await prepare_slow_area(db, selected_ids=selected_ids, include_origin=include_origin, **kwargs)
    if spell.get('name_en') == 'Ice Storm':
        if direction is not None or include_origin:
            raise HTTPException(400, '冰风暴使用圆心，原点包含在范围内。')
        from services.combat_ice_storm_target_service import prepare_ice_storm_area
        return await prepare_ice_storm_area(db, **kwargs)
    if spell.get('name_en') == 'Shatter':
        if direction is not None or include_origin:
            raise HTTPException(400, '碎裂术不能指定锥形朝向或原点选择。')
        return await prepare_shatter_area(db, **kwargs)
    if spell.get('name_en') == 'Fireball':
        from services.combat_fireball_target_service import (
            FIREBALL_SPREAD_LIMITS, FIREBALL_SPREAD_RULE, prepare_fireball_area,
        )
        if direction is not None or include_origin:
            raise HTTPException(400, '火球术只接受一个爆点选择。')
        if FIREBALL_SPREAD_RULE not in FIREBALL_SPREAD_LIMITS:
            raise HTTPException(409, '火球术绕角范围尚未确定。')
        return await prepare_fireball_area(db,
            max_spread_steps=FIREBALL_SPREAD_LIMITS[FIREBALL_SPREAD_RULE], **kwargs)
    raise HTTPException(400, '当前法术不支持此范围入口。')


def area_point(value):
    if isinstance(value, dict) and (any(type(value.get(k)) is not int for k in ('x', 'y'))
            or value.get('z', 0) != 0):
        raise HTTPException(400, '碎裂术当前需要明确的同一平面战场位置。')
    point = parse_grid_position(value)
    if point is None or not (0 <= point['x'] < 20 and 0 <= point['y'] < 12):
        raise HTTPException(400, '请选择战场内有效的碎裂术中心。')
    return point


def shatter_member(center, point):
    # User ruling 2026-11-16: grid-centre Euclidean distance, inclusive 10 ft.
    # This is the project's planar discretisation, not a general RAW grid rule.
    return (point['x'] - center['x']) ** 2 + (point['y'] - center['y']) ** 2 <= 4


def shatter_path_blocked(grid, origin, point):
    # The legacy attack-cover helper treats a wall as a cover bonus. A spell
    # area instead needs a clear path from its origin; sight alone is irrelevant.
    return any(terrain_kind((grid or {}).get(cell['cell'])) in SOLID_AREA_TERRAIN
        for cell in build_movement_path_cells(origin, point))


def last_clear_area_center(start, chosen, grid):
    grid = grid or {}
    if terrain_kind(grid.get(f"{start['x']}_{start['y']}")) in SOLID_AREA_TERRAIN:
        return None
    previous = {'x': start['x'], 'y': start['y'], 'z': chosen['z']}
    for cell in build_movement_path_cells(start, chosen):
        if terrain_kind(grid.get(cell['cell'])) in SOLID_AREA_TERRAIN:
            return previous
        previous = {'x': cell['x'], 'y': cell['y'], 'z': chosen['z']}
    return previous


def sphere_board_position(point, *, bounds=(20, 12)):
    from services.banishment_return_geometry_service import occupancy_position
    return occupancy_position(point) and 0 <= point['x'] < bounds[0] and 0 <= point['y'] < bounds[1]


def sphere_point(value, name, *, bounds=(20, 12)):
    if isinstance(value, str):
        try:
            parts = [int(part) for part in value.split('_')]
        except ValueError:
            parts = []
        value = dict(zip(('x', 'y', 'z'), parts)) if len(parts) in (2, 3) else None
    if not sphere_board_position(value, bounds=bounds):
        raise HTTPException(400, f'请选择战场内有效的{name}中心。')
    return {'x': value['x'], 'y': value['y'], 'z': value.get('z', 0)}


def spell_sphere_center(start, chosen, grid, name, *, bounds=(20, 12)):
    center = sphere_point(chosen, name, bounds=bounds)
    if not sphere_board_position(start, bounds=bounds):
        raise HTTPException(400, '施法者需要已知的战场位置。')
    distance = max(5 * chebyshev_distance(start, center), abs(start.get('z', 0) - center['z']))
    if distance > 90:
        raise HTTPException(400, f'{name}中心必须在90尺内。')
    actual = last_clear_area_center(start, center, grid)
    if actual is None:
        raise HTTPException(400, f'{name}施法起点被完全掩护阻断。')
    return actual


def sphere_affects(center, point, grid, radius, *, bounds=(20, 12)):
    if not sphere_board_position(point, bounds=bounds):
        return False
    dx = 5 * (point['x'] - center['x'])
    dy = 5 * (point['y'] - center['y'])
    dz = point.get('z', 0) - center['z']
    return dx * dx + dy * dy + dz * dz <= radius * radius and not shatter_path_blocked(grid, center, point)


def shatter_center(origin, center, grid):
    origin, center = area_point(origin), area_point(center)
    if (chebyshev_distance(origin, center) > 12
            or terrain_kind((grid or {}).get(f"{center['x']}_{center['y']}")) in SOLID_AREA_TERRAIN
            or shatter_path_blocked(grid, origin, center)):
        raise HTTPException(400, '碎裂术中心必须位于60尺内，且不能被完全掩护阻断。')
    return center


def shatter_affects(center, point, grid):
    return shatter_member(center, point) and not shatter_path_blocked(grid, center, point)


def validate_shatter_center(combat, caster, caster_id, center):
    from services.combat_presence_service import require_present
    require_present(caster, status_code=400)
    if combat is None:
        raise HTTPException(400, '碎裂术需要当前战场。')
    return shatter_center((combat.entity_positions or {}).get(str(caster_id)), center, combat.grid_data)


async def prepare_shatter_area(db, *, session, combat, caster, caster_id, center, enemies):
    from services.combat_banishment_service import is_banished
    from services.dnd_rules import get_life_state
    from services.weapon_bond_service import plane_of
    from services.combat_shatter_material_service import shatter_inorganic_body
    from services.combat_area_object_service import collect_bound_area_objects, prepare_shatter_object_targets
    from services.session_access_service import assert_character_in_session
    center = validate_shatter_center(combat, caster, caster_id, center)
    grid, positions = combat.grid_data or {}, combat.entity_positions or {}
    creatures, inorganic = [], []
    identities = list(dict.fromkeys([str(row['character_id']) for row in combat.turn_order or []
        if isinstance(row, dict) and row.get('character_id')] + [str(key) for key in positions]))
    for identity in identities:
        actor = await resolve_target(db, enemies, identity)
        if actor is None or is_banished(actor) or get_life_state(actor) == 'dead':
            continue
        if not isinstance(actor, dict):
            await assert_character_in_session(actor, session, db)
        if plane_of(actor) != plane_of(caster) or field(actor, 'present', True) is False:
            continue
        point = area_point(positions.get(identity))
        if shatter_affects(center, point, grid):
            creatures.append(identity)
            if shatter_inorganic_body(actor):
                inorganic.append(identity)
    object_ids = []
    for row in collect_bound_area_objects(session, combat):
        point = area_point(row['position'])
        if shatter_affects(center, point, grid):
            object_ids.append(row['id'])
    objects = prepare_shatter_object_targets(session, combat, object_ids)
    return {'version': 1, 'center': deepcopy(center), 'creature_ids': creatures,
        'inorganic_ids': inorganic, 'objects': objects}
