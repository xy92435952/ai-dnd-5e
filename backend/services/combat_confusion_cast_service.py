"""Authoritative sphere and membership for one 2014 Confusion cast."""
from fastapi import HTTPException

from services.banishment_return_geometry_service import occupancy_position
from services.combat_area_target_service import last_clear_area_center, shatter_path_blocked
from services.combat_grid_service import chebyshev_distance


CONFUSION_LEVEL = 4
CONFUSION_DURATION_ROUNDS = 10


def is_confusion(spell):
    return (isinstance(spell, dict) and spell.get('name_en') == 'Confusion'
        and spell.get('rules_version', '5e_2014') == '5e_2014')


def _board_position(point):
    return occupancy_position(point) and 0 <= point['x'] < 20 and 0 <= point['y'] < 12


def confusion_point(value):
    if isinstance(value, str):
        try:
            parts = [int(part) for part in value.split('_')]
        except ValueError:
            parts = []
        value = dict(zip(('x', 'y', 'z'), parts)) if len(parts) in (2, 3) else None
    if not _board_position(value):
        raise HTTPException(400, '请选择战场内有效的混乱术中心。')
    return {'x': value['x'], 'y': value['y'], 'z': value.get('z', 0)}


def confusion_center(start, chosen, grid):
    center = confusion_point(chosen)
    if not _board_position(start):
        raise HTTPException(400, '施法者需要已知的战场位置。')
    distance = max(5 * chebyshev_distance(start, center), abs(start.get('z', 0) - center['z']))
    if distance > 90:
        raise HTTPException(400, '混乱术中心必须在90尺内。')
    actual = last_clear_area_center(start, center, grid)
    if actual is None:
        raise HTTPException(400, '混乱术施法起点被完全掩护阻断。')
    return actual


def confusion_radius(spell_level):
    return 10 + 5 * (spell_level - CONFUSION_LEVEL)


def confusion_affects(center, point, grid, radius):
    if not _board_position(point):
        return False
    dx = 5 * (point['x'] - center['x'])
    dy = 5 * (point['y'] - center['y'])
    dz = point.get('z', 0) - center['z']
    return dx * dx + dy * dy + dz * dz <= radius * radius and not shatter_path_blocked(grid, center, point)


async def prepare_confusion_area(db, *, session, combat, caster, caster_id, center, enemies, spell_level):
    from services.combat_banishment_service import is_banished
    from services.combat_core_spell_service import field, resolve_target
    from services.combat_presence_service import require_present
    from services.dnd_rules import get_life_state
    from services.session_access_service import assert_character_in_session
    from services.weapon_bond_service import plane_of

    require_present(caster, status_code=400)
    if combat is None:
        raise HTTPException(400, '混乱术需要当前战场。')
    if type(spell_level) is not int or not CONFUSION_LEVEL <= spell_level <= 9:
        raise HTTPException(400, '混乱术需要四环或更高法术位。')
    grid, positions = combat.grid_data or {}, combat.entity_positions or {}
    requested = confusion_point(center)
    center = confusion_center(positions.get(str(caster_id)), requested, grid)
    radius = confusion_radius(spell_level)
    identities = dict.fromkeys([str(row['character_id']) for row in combat.turn_order or []
        if isinstance(row, dict) and row.get('character_id')] + [str(key) for key in positions])
    plane = plane_of(caster, session)
    targets = []
    for identity in identities:
        if not confusion_affects(center, positions.get(identity), grid, radius):
            continue
        actor = await resolve_target(db, enemies, identity)
        if actor is None or is_banished(actor) or get_life_state(actor) == 'dead':
            continue
        if not isinstance(actor, dict):
            await assert_character_in_session(actor, session, db)
        if plane_of(actor, session) == plane and field(actor, 'present', True) is not False:
            targets.append(identity)
    return {'version': 7, 'kind': 'confusion', 'center': center, 'requested_center': requested, 'radius_ft': radius,
        'creature_ids': targets, 'inorganic_ids': [], 'objects': []}


def require_confusion_area(plan, snapshot):
    level = snapshot.get('spell_level')
    if (plan.get('version') != 7 or plan.get('kind') != 'confusion'
            or not is_confusion(snapshot.get('spell')) or type(level) is not int or not CONFUSION_LEVEL <= level <= 9
            or not _board_position(plan.get('center')) or not _board_position(plan.get('requested_center'))
            or plan['center'].get('z', 0) != plan['requested_center'].get('z', 0)
            or plan.get('radius_ft') != confusion_radius(level)
            or plan.get('inorganic_ids') or plan.get('objects')):
        raise HTTPException(409, '混乱术缺少与原施法相符的范围计划，请刷新。')
