"""Whole unsecured world objects: paid staging and once-only planar movement."""
from copy import deepcopy
from hashlib import sha256
import json
import math

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.orm.attributes import flag_modified

from schemas.gameplay import FactVisibility
from schemas.object_combat import ObjectBattlePosition, ObjectFootprint, ObjectMovementApplication, ObjectMovementResult
from services.combat_object_service import BINDINGS, _bound_object, _point, _present
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.weapon_bond_service import plane_of
from services.world_state_service import current_location_id

KIND = 'thunderwave_object_push'


def _fingerprint(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()


def _position(value):
    point = _point(value)
    if point is None or point.get('z', 0) > 10000:
        raise HTTPException(409, '原雷鸣波物体缺少有效位置。')
    if point.get('z', 0) == 0:
        point.pop('z', None)  # Preserve the established ground-level receipt shape.
    return point


def object_footprint_corners(position, footprint):
    half_x, half_y = footprint['width_ft'] / 10, footprint['depth_ft'] / 10
    return [{**position, 'x': position['x'] + dx, 'y': position['y'] + dy}
        for dx in (-half_x, half_x) for dy in (-half_y, half_y)]


def object_footprint_cells(position, footprint):
    """Positive-area intersections with five-foot cells; never clip a footprint."""
    half_x, half_y = footprint['width_ft'] / 10, footprint['depth_ft'] / 10
    left, right = position['x'] - half_x, position['x'] + half_x
    top, bottom = position['y'] - half_y, position['y'] + half_y
    if left < -.5 or right > 19.5 or top < -.5 or bottom > 11.5:
        return None
    return [{'x': x, 'y': y}
        for y in range(max(0, math.floor(top)), min(12, math.ceil(bottom) + 1))
        for x in range(max(0, math.floor(left)), min(20, math.ceil(right) + 1))
        if min(right, x + .5) - max(left, x - .5) > 1e-9
        and min(bottom, y + .5) - max(top, y - .5) > 1e-9]


def plan_thunderwave_object_push(combat, snapshot, base_plan):
    """Keep the coordinator's ray, stopping before the full object is obstructed."""
    from services.combat_area_target_service import SOLID_AREA_TERRAIN
    from services.combat_tactical_service import terrain_kind
    footprint = ObjectFootprint.model_validate(snapshot['footprint'], strict=True).model_dump()
    occupied = {(point['x'], point['y']) for point in (combat.entity_positions or {}).values()
        if isinstance(point, dict) and type(point.get('x')) is int and type(point.get('y')) is int}
    path, reason = [], base_plan.get('blocked_by')
    for point in base_plan.get('path') or []:
        cells = object_footprint_cells(point, footprint)
        if cells is None:
            reason = 'boundary'
        elif any(terrain_kind((combat.grid_data or {}).get(f"{cell['x']}_{cell['y']}")) in SOLID_AREA_TERRAIN for cell in cells):
            reason = 'obstacle'
        elif any((cell['x'], cell['y']) in occupied for cell in cells):
            reason = 'occupied'
        else:
            path.append(deepcopy(point))
            continue
        break
    return {**deepcopy(base_plan), 'path': path, 'to': deepcopy(path[-1] if path else base_plan['from']),
        'distance_ft': len(path) * 5, 'blocked_by': reason}


def _snapshot(session, combat, entity, point):
    profile = entity.object_combat
    return {'version': 1, 'kind': KIND, 'id': entity.id, 'name': entity.name,
        'session_id': str(session.id), 'combat_id': str(combat.id),
        'location_id': entity.location_id, 'plane': plane_of(None, session),
        'layout_fingerprint': ((combat.grid_data or {}).get(BINDINGS) or {}).get('layout_fingerprint'),
        'geometry_revision': profile.geometry_revision, 'position': deepcopy(point),
        'secured': profile.secured, 'footprint': profile.footprint.model_dump() if profile.footprint else None,
        'carrier_entity_id': profile.carrier_entity_id, 'worn_or_carried': profile.worn_or_carried,
        'visibility': entity.visibility.model_dump(mode='json'), 'public_visible': entity.visibility.scope == 'party'}


def collect_thunderwave_objects(session, combat):
    state = read_gameplay_state(session)
    rows = []
    for identity in sorted(set(((combat.grid_data or {}).get(BINDINGS) or {}).get('object_ids') or [])):
        entity = state.world.entities.get(identity)
        if entity is None or not _present(entity, session) or entity.object_combat is None:
            continue
        if entity.object_combat.secured is True:
            continue
        try:
            entity, point = _bound_object(session, combat, identity, state=state)
        except HTTPException:
            raise HTTPException(400, '当前物体缺少可信战场位置，无法确认雷鸣波范围。') from None
        rows.append(_snapshot(session, combat, entity, point))
    return rows


def prepare_thunderwave_object_targets(session, combat, object_ids=None, *, area_plan):
    from services.combat_thunderwave_target_service import thunderwave_member
    from services.combat_area_target_service import shatter_path_blocked, SOLID_AREA_TERRAIN
    from services.combat_tactical_service import terrain_kind
    origin, direction = area_plan['center'], area_plan['direction']
    offset = area_plan['face_offset_ft']
    rows = []
    for row in collect_thunderwave_objects(session, combat):
        if object_ids is not None and row['id'] not in object_ids:
            continue
        point = row['position']
        # The rectangle is centred on this anchor. An outside centre cannot
        # make a whole rectangle inside a convex cube, even if size is unknown.
        if not thunderwave_member(origin, direction, point, face_offset_ft=offset, include_origin=True):
            continue
        if shatter_path_blocked(combat.grid_data or {}, origin, point):
            continue
        if row['secured'] is None:
            raise HTTPException(400, '范围内物体缺少是否固定的可信资料，不能自动视为松散物体。')
        if row['footprint'] is None:
            raise HTTPException(400, '范围内物体缺少完整占地尺寸，不能只按中心点推移。')
        if not all(thunderwave_member(origin, direction, corner, face_offset_ft=offset, include_origin=True)
                for corner in object_footprint_corners(point, row['footprint'])):
            continue
        cells = object_footprint_cells(point, row['footprint'])
        if cells is None:
            raise HTTPException(400, '物体完整占地超出当前地图，不能截断后推移。')
        if any(terrain_kind((combat.grid_data or {}).get(f"{cell['x']}_{cell['y']}")) in SOLID_AREA_TERRAIN
                or shatter_path_blocked(combat.grid_data or {}, origin, cell) for cell in cells):
            continue
        if not isinstance(row['layout_fingerprint'], str) or len(row['layout_fingerprint']) != 64:
            raise HTTPException(400, '当前物体缺少可信布局标识，不能推移或重建旧位置。')
        rows.append({**row, 'position': _position(point), 'origin': deepcopy(origin)})
    return rows


def _validate_snapshot(session, combat, snapshot, application_id):
    if (not isinstance(snapshot, dict) or snapshot.get('version') != 1 or snapshot.get('kind') != KIND
            or snapshot.get('session_id') != str(session.id) or snapshot.get('combat_id') != str(combat.id)
            or str(combat.session_id) != str(session.id) or not isinstance(application_id, str) or not application_id
            or snapshot.get('secured') is not False or type(snapshot.get('geometry_revision')) is not int):
        raise HTTPException(409, '物体推移缺少有效的原始结算记录。')
    try:
        ObjectFootprint.model_validate(snapshot.get('footprint'), strict=True)
        visibility = FactVisibility.model_validate(snapshot.get('visibility'), strict=True)
        ObjectBattlePosition(location_id=snapshot['location_id'], plane=snapshot['plane'],
            layout_fingerprint=snapshot['layout_fingerprint'], geometry_revision=snapshot['geometry_revision'],
            position=_position(snapshot['position']))
    except (ValidationError, KeyError, TypeError):
        raise HTTPException(409, '物体推移缺少原始占地、位置或可见性记录。') from None
    if type(snapshot.get('public_visible')) is not bool or snapshot['public_visible'] != (visibility.scope == 'party'):
        raise HTTPException(409, '物体推移的原可见性记录不一致。')
    return _fingerprint(snapshot)


def _public(result, snapshot):
    return {**result.model_dump(by_alias=True), '_object_visibility': deepcopy(snapshot['visibility']),
        'public_visible': snapshot['public_visible']}


def _cancel(snapshot, reason):
    return ObjectMovementResult(id=snapshot['id'], name=snapshot['name'], status='cancelled',
        from_position=snapshot['position'], to_position=None, path=[], distance_ft=0, blocked_by=reason)


def _store_position(session, combat, profile, snapshot, point):
    profile.battle_position = ObjectBattlePosition(location_id=snapshot['location_id'], plane=snapshot['plane'],
        layout_fingerprint=snapshot['layout_fingerprint'], geometry_revision=profile.geometry_revision, position=point)
    bindings = deepcopy((combat.grid_data or {}).get(BINDINGS) or {})
    bindings.setdefault('positions', {})[snapshot['id']] = deepcopy(point)
    bindings.setdefault('geometry_revisions', {})[snapshot['id']] = profile.geometry_revision
    combat.grid_data = {**(combat.grid_data or {}), BINDINGS: bindings}
    flag_modified(combat, 'grid_data')


def stage_thunderwave_object_push(session, combat, snapshot, *, application_id):
    """Detach a loose world-object carrier link before any creature is pushed."""
    fingerprint = _validate_snapshot(session, combat, snapshot, application_id)
    state = read_gameplay_state(session)
    entity = state.world.entities.get(snapshot.get('id'))
    if entity is None or entity.kind != 'object' or entity.object_combat is None:
        raise HTTPException(409, '原推移物体已不存在，不能改为其他目标。')
    profile = entity.object_combat
    previous = profile.movement_applications.get(application_id)
    if previous is not None:
        if previous.combat_id != str(combat.id) or previous.snapshot_fingerprint != fingerprint:
            raise HTTPException(409, '原物体推移不能更换来源或原始目标事实。')
        return _public(previous.result, snapshot) if previous.result else None
    cancelled = None
    try:
        _, current = _bound_object(session, combat, entity.id, state=state)
        if (_position(current) != snapshot['position'] or profile.geometry_revision != snapshot['geometry_revision']
                or profile.carrier_entity_id != snapshot.get('carrier_entity_id')
                or current_location_id(session) != snapshot['location_id'] or plane_of(None, session) != snapshot['plane']):
            cancelled = _cancel(snapshot, 'position_changed')
    except HTTPException:
        cancelled = _cancel(snapshot, 'position_changed')
    if cancelled is None:
        if profile.carrier_entity_id:
            profile.carrier_entity_id = None
            profile.worn_or_carried = False
            profile.geometry_revision += 1
        _store_position(session, combat, profile, snapshot, snapshot['position'])
    profile.movement_applications[application_id] = ObjectMovementApplication(combat_id=str(combat.id),
        snapshot_fingerprint=fingerprint, staged_position=snapshot['position'],
        staged_geometry_revision=profile.geometry_revision, result=cancelled)
    write_gameplay_state(session, state)
    return _public(cancelled, snapshot) if cancelled else None


def _validate_plan(snapshot, movement_plan):
    if not isinstance(movement_plan, dict) or movement_plan.get('requested_distance_ft') != 10:
        raise HTTPException(409, '物体推移缺少原始十尺路线。')
    start, finish = _position(movement_plan.get('from')), _position(movement_plan.get('to'))
    path = movement_plan.get('path')
    if not isinstance(path, list) or len(path) > 2:
        raise HTTPException(409, '物体推移原路线无效。')
    path = [_position(point) for point in path]
    previous = start
    for point in path:
        if (max(abs(point['x'] - previous['x']), abs(point['y'] - previous['y'])) != 1
                or point.get('z', 0) != start.get('z', 0)):
            raise HTTPException(409, '物体推移必须沿保存的逐格路线。')
        previous = point
    if (start != snapshot['position'] or finish != previous
            or type(movement_plan.get('distance_ft')) is not int or movement_plan['distance_ft'] != len(path) * 5):
        raise HTTPException(409, '物体推移不能更换原始起点、终点或距离。')
    return {**movement_plan, 'from': start, 'to': finish, 'path': path}


def apply_thunderwave_object_push(session, combat, snapshot, *, application_id, movement_plan):
    """Persist the coordinator's original path once; never roll or deal damage."""
    fingerprint = _validate_snapshot(session, combat, snapshot, application_id)
    plan = _validate_plan(snapshot, movement_plan)
    plan_fingerprint = _fingerprint(plan)
    stage_thunderwave_object_push(session, combat, snapshot, application_id=application_id)
    state = read_gameplay_state(session)
    profile = state.world.entities[snapshot['id']].object_combat
    application = profile.movement_applications[application_id]
    if application.snapshot_fingerprint != fingerprint or application.plan_fingerprint not in (None, plan_fingerprint):
        raise HTTPException(409, '原物体推移不能更换保存路线。')
    if application.result is not None:
        if application.plan_fingerprint is None:
            application.plan_fingerprint = plan_fingerprint
            write_gameplay_state(session, state)
        return _public(application.result, snapshot)
    try:
        _, current = _bound_object(session, combat, snapshot['id'], state=state)
        if _position(current) != application.staged_position or profile.geometry_revision != application.staged_geometry_revision:
            raise HTTPException(409, 'changed')
        result = ObjectMovementResult(id=snapshot['id'], name=snapshot['name'],
            status='moved' if plan['path'] else 'blocked', from_position=plan['from'], to_position=plan['to'],
            path=plan['path'], distance_ft=plan['distance_ft'], blocked_by=plan.get('blocked_by'))
        if plan['path']:
            profile.geometry_revision += 1
            _store_position(session, combat, profile, snapshot, plan['to'])
    except HTTPException:
        result = _cancel(snapshot, 'position_changed')
    application.plan_fingerprint, application.result = plan_fingerprint, result
    write_gameplay_state(session, state)
    if result.status == 'moved':
        from services.mending_contact_events_service import forget_displaced_contacts
        forget_displaced_contacts(session, {snapshot['id']: plan['from']}, {snapshot['id']: plan['to']})
    return _public(result, snapshot)
