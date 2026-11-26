"""Thunderwave: the approved planar cube and frozen displacement origins."""
from copy import deepcopy
import math

from fastapi import HTTPException

from services.banishment_return_geometry_service import occupancy_position
from services.combat_area_target_service import shatter_path_blocked
from services.combat_core_spell_service import resolve_target, field
from services.combat_spell_cover_service import parse_grid_position


def thunderwave_direction(value):
    from services.combat_burning_hands_target_service import burning_direction
    try:
        return burning_direction(value)
    except HTTPException:
        raise HTTPException(400, '请选择雷鸣波的有效朝向。') from None


def thunderwave_offset(value):
    if type(value) not in (int, float) or not math.isfinite(value) or not -7.5 <= value <= 7.5:
        raise HTTPException(400, '雷鸣波的范围侧向偏移必须为-7.5至7.5尺的有限数值。')
    return float(value)


def valid_thunderwave_position(point):
    return occupancy_position(point) and 0 <= point['x'] < 20 and 0 <= point['y'] < 12


def thunderwave_aim_direction(origin, center):
    # The aim chooses a horizontal heading; the caster supplies the height.
    point = parse_grid_position(center) if isinstance(center, str) else center
    if not valid_thunderwave_position(point):
        raise HTTPException(400, '请选择战场内有效的雷鸣波方向。')
    return thunderwave_direction({
        axis: (point[axis] > origin[axis]) - (point[axis] < origin[axis]) for axis in ('x', 'y')
    })


def thunderwave_member(origin, direction, point, *, face_offset_ft=0, include_origin=False):
    # Project ruling 14, 2026-11-16: eight headings, cell-centre sampling,
    # all cube boundaries included; the exact origin remains an explicit choice.
    # Keep planar play on the caster's floor, including explicit ground z=0.
    if point.get('z', 0) != origin.get('z', 0):
        return False
    dx, dy = point['x'] - origin['x'], point['y'] - origin['y']
    if dx == dy == 0:
        return include_origin
    norm = math.hypot(direction['x'], direction['y'])
    forward = (dx * direction['x'] + dy * direction['y']) / norm
    lateral = (dy * direction['x'] - dx * direction['y']) / norm
    return (-1e-9 <= forward <= 3 + 1e-9
        and abs(lateral - face_offset_ft / 5) <= 1.5 + 1e-9)


def validate_thunderwave_aim(ready):
    if type(ready.get('area_include_origin')) is not bool:
        raise HTTPException(409, '原准备雷鸣波缺少原点选择，不能从当前目标补齐。')
    try:
        direction = thunderwave_direction(ready.get('aoe_direction'))
        offset = thunderwave_offset(ready.get('area_face_offset_ft'))
    except HTTPException:
        raise HTTPException(409, '原准备雷鸣波缺少原朝向或出发面偏移，不能从当前目标补齐。') from None
    return direction, offset


async def prepare_thunderwave_area(db, *, session, combat, caster, caster_id, center,
        enemies, direction=None, include_origin=False, face_offset_ft=0):
    from services.combat_presence_service import require_present
    from services.combat_banishment_service import is_banished
    from services.dnd_rules import get_life_state
    from services.weapon_bond_service import plane_of
    from services.session_access_service import assert_character_in_session
    from services.combat_thunderwave_object_service import prepare_thunderwave_object_targets
    require_present(caster, status_code=400)
    if combat is None or type(include_origin) is not bool:
        raise HTTPException(400, '雷鸣波需要当前战场及明确的原点选择。')
    grid, positions = combat.grid_data or {}, combat.entity_positions or {}
    origin = positions.get(str(caster_id))
    if not valid_thunderwave_position(origin):
        raise HTTPException(400, '雷鸣波需要施法者在战场内的有效位置。')
    direction = thunderwave_aim_direction(origin, center) if direction is None else thunderwave_direction(direction)
    offset = thunderwave_offset(face_offset_ft)
    ids, push_origins = [], {}
    # The saved initiative order is also the approved sequential push order.
    identities = list(dict.fromkeys([str(row['character_id']) for row in combat.turn_order or []
        if isinstance(row, dict) and row.get('character_id')] + [str(key) for key in positions]))
    for identity in identities:
        actor = await resolve_target(db, enemies, identity)
        if actor is None or is_banished(actor) or get_life_state(actor) == 'dead':
            continue
        if not isinstance(actor, dict):
            await assert_character_in_session(actor, session, db)
        if plane_of(actor, session) != plane_of(caster, session) or field(actor, 'present', True) is False:
            continue
        point = positions.get(identity)
        if (valid_thunderwave_position(point)
                and thunderwave_member(origin, direction, point, face_offset_ft=offset, include_origin=include_origin)
                and not shatter_path_blocked(grid, origin, point)):
            ids.append(identity)
            push_origins[identity] = deepcopy(point)
    plan = {'version': 3, 'kind': 'thunderwave', 'center': deepcopy(origin),
        'direction': deepcopy(direction), 'face_offset_ft': offset, 'include_origin': include_origin,
        'creature_ids': ids, 'inorganic_ids': [], 'push_origins': push_origins, 'objects': []}
    plan['objects'] = prepare_thunderwave_object_targets(session, combat, area_plan=plan)
    return plan
