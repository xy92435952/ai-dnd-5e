"""Spatial and saved selection rules for the 2014 Slow spell."""
from fastapi import HTTPException

from services.banishment_return_geometry_service import occupancy_position
from services.combat_area_target_service import last_clear_area_center, shatter_path_blocked


SLOW_LEVEL = 3
SLOW_DURATION_ROUNDS = 10
SLOW_MAX_TARGETS = 6
CUBE_FACES = {
    'bottom': (0, 0, 1), 'top': (0, 0, -1),
    'west': (1, 0, 0), 'east': (-1, 0, 0),
    'north': (0, 1, 0), 'south': (0, -1, 0),
}


def is_slow(spell):
    return (isinstance(spell, dict) and spell.get('name_en') == 'Slow'
        and spell.get('rules_version', '5e_2014') == '5e_2014')


def valid_position(point):
    return occupancy_position(point) and 0 <= point['x'] < 20 and 0 <= point['y'] < 12


def slow_placement(chosen):
    if valid_position(chosen):
        return {**chosen, 'z': chosen.get('z', 0)}, 'bottom'
    # The board selects an origin on the cube's face. A ground click uses
    # the bottom face; an explicit face suffix permits any principal axis.
    if isinstance(chosen, str):
        point, _, face = chosen.partition(':')
        parts = point.split('_')
        if len(parts) in (2, 3) and all(part.isascii() and part.isdecimal() for part in parts):
            location = dict(zip(('x', 'y', 'z'), map(int, parts)))
            if valid_position(location) and (face or 'bottom') in CUBE_FACES:
                return {**location, 'z': location.get('z', 0)}, face or 'bottom'
    raise HTTPException(400, '请选择战场内有效的缓慢术立方原点和出发面。')


def slow_member(origin, face, point, grid, *, include_origin=False):
    if not valid_position(point):
        return False
    offsets = (5 * (point['x'] - origin['x']), 5 * (point['y'] - origin['y']),
        point.get('z', 0) - origin['z'])
    if not include_origin and not any(offsets):
        return False
    return (all(0 <= offset * sign <= 40 if sign else abs(offset) <= 20
            for offset, sign in zip(offsets, CUBE_FACES[face]))
        and not shatter_path_blocked(grid, origin, point))


def slow_origin(start, requested, grid):
    if not valid_position(start) or max(5 * abs(start['x'] - requested['x']),
            5 * abs(start['y'] - requested['y']), abs(start.get('z', 0) - requested['z'])) > 120:
        raise HTTPException(400, '缓慢术立方原点必须位于施法者120尺范围内。')
    origin = last_clear_area_center(start, requested, grid)
    if origin is None:
        raise HTTPException(400, '缓慢术原点被完全掩护阻断。')
    return origin


async def prepare_slow_area(db, *, session, combat, caster, caster_id, center, enemies,
        selected_ids, include_origin):
    from services.combat_banishment_service import is_banished
    from services.combat_core_spell_service import field, resolve_target
    from services.combat_presence_service import require_present
    from services.dnd_rules import get_life_state
    from services.session_access_service import assert_character_in_session
    from services.weapon_bond_service import plane_of

    require_present(caster, status_code=400)
    if combat is None:
        raise HTTPException(400, '缓慢术需要当前战场。')
    if (not isinstance(selected_ids, list) or not 1 <= len(selected_ids) <= SLOW_MAX_TARGETS
            or any(not isinstance(identity, str) or not identity for identity in selected_ids)
            or len(selected_ids) != len(set(selected_ids))):
        raise HTTPException(400, '缓慢术须选择一至六个不同的生物。')
    requested, face = slow_placement(center)
    grid, positions = combat.grid_data or {}, combat.entity_positions or {}
    origin = slow_origin(positions.get(str(caster_id)), requested, grid)
    plane = plane_of(caster, session)
    for identity in selected_ids:
        if not slow_member(origin, face, positions.get(identity), grid, include_origin=include_origin):
            raise HTTPException(400, '缓慢术所选生物必须在立方范围内且未被完全掩护阻断。')
        actor = await resolve_target(db, enemies, identity)
        if (actor is None or is_banished(actor) or get_life_state(actor) == 'dead'
                or field(actor, 'present', True) is False or plane_of(actor, session) != plane):
            raise HTTPException(400, '缓慢术只能选择当前位面在场且存活的生物。')
        if not isinstance(actor, dict):
            await assert_character_in_session(actor, session, db)
    return {'version': 8, 'kind': 'slow', 'center': origin, 'requested_center': requested,
        'face': face, 'include_origin': include_origin, 'creature_ids': list(selected_ids),
        'inorganic_ids': [], 'objects': []}


def require_slow_area(plan, snapshot):
    if (plan.get('version') != 8 or plan.get('kind') != 'slow' or not is_slow(snapshot.get('spell'))
            or not valid_position(plan.get('center')) or not valid_position(plan.get('requested_center'))
            or 'z' not in plan['center'] or plan['center']['z'] != plan['requested_center'].get('z')
            or not isinstance(plan.get('face'), str) or plan['face'] not in CUBE_FACES
            or type(plan.get('include_origin')) is not bool or not 1 <= len(plan['creature_ids']) <= SLOW_MAX_TARGETS
            or plan['inorganic_ids'] or plan['objects']):
        raise HTTPException(409, '缓慢术缺少与原施法相符的范围和目标记录，请刷新。')
