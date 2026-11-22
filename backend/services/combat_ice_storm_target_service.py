"""Select the Ice Storm cylinder from authoritative positions and terrain."""
from fastapi import HTTPException

from services.banishment_return_geometry_service import occupancy_position
from services.combat_area_target_service import SOLID_AREA_TERRAIN, shatter_path_blocked
from services.combat_grid_service import chebyshev_distance
from services.combat_movement_cost_service import build_movement_path_cells
from services.combat_tactical_service import terrain_kind

RADIUS_CELLS = 4
HEIGHT_FEET = 40
RANGE_FEET = 300


def _board_position(value):
    return occupancy_position(value) and 0 <= value['x'] < 20 and 0 <= value['y'] < 12


def ice_storm_point(value):
    """A two-coordinate choice selects the floor. The upper origin is 40 feet up."""
    if isinstance(value, str):
        try:
            cells = [int(part) for part in value.split('_')]
        except ValueError:
            cells = []
        value = dict(zip(('x', 'y', 'z'), cells)) if len(cells) in (2, 3) else None
    if not _board_position(value) or value.get('z', 0) not in (0, HEIGHT_FEET):
        raise HTTPException(400, '请选择战场内有效的冰风暴底面或顶面圆心。')
    return {'x': value['x'], 'y': value['y'], 'z': value.get('z', 0)}


def ice_storm_cylinder_contains(center, point):
    if not _board_position(point):
        return False
    return (0 <= point.get('z', 0) <= HEIGHT_FEET
        and (point['x'] - center['x']) ** 2 + (point['y'] - center['y']) ** 2 <= RADIUS_CELLS ** 2)


def validate_ice_storm_center(combat, caster, caster_id, requested):
    from services.combat_presence_service import require_present
    require_present(caster, status_code=400)
    if combat is None:
        raise HTTPException(400, '冰风暴需要当前战场。')
    start = (combat.entity_positions or {}).get(str(caster_id))
    return resolve_ice_storm_center(start, requested, combat.grid_data or {})


def resolve_ice_storm_center(start, requested, grid):
    center = ice_storm_point(requested)
    if not _board_position(start):
        raise HTTPException(400, '施法者需要一个已知的战场位置。')
    distance = max(5 * chebyshev_distance(start, center), abs(start.get('z', 0) - center['z']))
    if distance > RANGE_FEET:
        raise HTTPException(400, '冰风暴圆心必须在300尺内。')
    # The horizontal map stores walls as solid columns. If the selected
    # circle is behind one, form it at the last unobstructed cell on this path.
    previous = {'x': start['x'], 'y': start['y'], 'z': center['z']}
    if terrain_kind(grid.get(f"{start['x']}_{start['y']}")) in SOLID_AREA_TERRAIN:
        raise HTTPException(400, '冰风暴需要无完全掩护阻断的圆心。')
    for cell in build_movement_path_cells(start, center):
        if terrain_kind(grid.get(cell['cell'])) in SOLID_AREA_TERRAIN:
            return previous
        previous = {'x': cell['x'], 'y': cell['y'], 'z': center['z']}
    return center


def ice_storm_terrain_cells(center, grid):
    cells = []
    for x in range(max(0, center['x'] - RADIUS_CELLS), min(20, center['x'] + RADIUS_CELLS + 1)):
        for y in range(max(0, center['y'] - RADIUS_CELLS), min(12, center['y'] + RADIUS_CELLS + 1)):
            point = {'x': x, 'y': y}
            if ice_storm_cylinder_contains(center, point) and not shatter_path_blocked(grid, center, point):
                cells.append(f'{x}_{y}')
    return cells


async def prepare_ice_storm_area(db, *, session, combat, caster, caster_id, center, enemies):
    from services.combat_banishment_service import is_banished
    from services.combat_core_spell_service import field, resolve_target
    from services.combat_spell_cover_service import analyze_spell_save_cover
    from services.dnd_rules import get_life_state
    from services.session_access_service import assert_character_in_session
    from services.weapon_bond_service import plane_of
    from services.world_state_service import current_location_id
    from services.combat_ice_storm_rules import ICE_STORM_CUTTING_WORDS_ORDER

    requested = ice_storm_point(center)
    center = validate_ice_storm_center(combat, caster, caster_id, requested)
    grid, positions = combat.grid_data or {}, combat.entity_positions or {}
    cells = ice_storm_terrain_cells(center, grid)
    included = set(cells)
    identities = dict.fromkeys([str(row['character_id']) for row in combat.turn_order or []
        if isinstance(row, dict) and row.get('character_id')] + [str(key) for key in positions])
    plane = plane_of(caster, session)
    targets, cover = [], {}
    for identity in identities:
        point = positions.get(identity)
        if not ice_storm_cylinder_contains(center, point) or f"{point['x']}_{point['y']}" not in included:
            continue
        actor = await resolve_target(db, enemies, identity)
        if actor is None or is_banished(actor) or get_life_state(actor) == 'dead':
            continue
        if not isinstance(actor, dict):
            await assert_character_in_session(actor, session, db)
        if plane_of(actor, session) != plane or field(actor, 'present', True) is False:
            continue
        targets.append(identity)
        cover[identity] = analyze_spell_save_cover(grid_data=grid, positions=positions,
            caster_id=caster_id, target_id=identity, spell={'name_en': 'Ice Storm', 'template': 'cylinder'},
            save_ability='dex', aoe_center=center)
    return {'version': 6, 'kind': 'ice_storm', 'center': center, 'requested_center': requested,
        'creature_ids': targets, 'inorganic_ids': [], 'save_cover': cover, 'objects': [],
        'terrain_cells': cells, 'location_id': current_location_id(session), 'plane': plane,
        'cutting_words_damage_order': ICE_STORM_CUTTING_WORDS_ORDER}


def validate_saved_ice_storm_plan(plan):
    try:
        center = ice_storm_point(plan.get('center'))
        requested = ice_storm_point(plan.get('requested_center'))
    except HTTPException:
        raise HTTPException(409, '原冰风暴圆心已丢失，请刷新。') from None
    cells = plan.get('terrain_cells')
    if (center != plan['center'] or requested != plan['requested_center']
            or center['z'] != requested['z'] or plan['objects'] or plan['inorganic_ids']
            or not isinstance(cells, list) or any(not isinstance(cell, str) for cell in cells)
            or len(cells) != len(set(cells)) or not set(cells) <= set(ice_storm_terrain_cells(center, {}))
            or f"{center['x']}_{center['y']}" not in cells
            or not isinstance(plan.get('plane'), str) or not plan['plane']
            or 'location_id' not in plan or plan['location_id'] is not None and not isinstance(plan['location_id'], str)
            or 'cutting_words_damage_order' not in plan
            or plan['cutting_words_damage_order'] not in (None, 'bludgeoning', 'cold')):
        raise HTTPException(409, '原冰风暴缺少完整的区域或伤害规则，请刷新。')
