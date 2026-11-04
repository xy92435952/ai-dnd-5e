"""Resolve all known occupants without publishing private NPCs or raw IDs.

The host confirms public occupants only. Private positions stay server-side;
missing or demonstrably stale NPC positions can use an explicitly confirmed house rule.
"""
from copy import deepcopy
from hashlib import sha256
import json
from fastapi import HTTPException

from services.banishment_continuation_service import records, _world_actors, _geometry, scope, same_scope
from services.banishment_world_service import present_in_scene, AWAY
from services.combat_core_spell_service import field
from services.banishment_return_geometry_service import blocked_cell, merge_return_terrain, planar_origin, occupancy_position, occupancy_copy
from services.gameplay_domain import read_gameplay_state

UNKNOWN = '当前场景仍有无法完整核实的占位信息，请等待可靠的场景位置更新；原返场记录会保留。'


def opaque(identity):
    return sha256(str(identity).encode()).hexdigest()


def host_allowed(session, user_id):
    return user_id == (session.host_user_id if session.is_multiplayer else session.user_id)


def review_geometry(session, row, ledger, actors):
    from services.banishment_return_geometry_service import complete_scene_occupancy
    geometry, physical = _geometry(session, row, ledger=ledger, actors=actors)
    if geometry.get('valid') and same_scope(row['scope'], scope(session)):
        geometry['valid'] = complete_scene_occupancy(session, row, geometry, ledger, actors)
    return geometry, physical


def reviewable(session, row, target, user_id, *, geometry=None):
    waiting = (row['phase'] in {'active', 'return_pending'} and target.get('status') == 'return_pending'
        and target.get('world_return_reason') in {'unknown_geometry', 'no_space'})
    active_unknown = (row['phase'] == 'active' and target.get('status') == 'active'
        and not (geometry if geometry is not None else row['arena']).get('valid'))
    return bool(host_allowed(session, user_id) and not session.combat_active and same_scope(row['scope'], scope(session))
        and (waiting or active_unknown))


async def site_snapshot(db, session, identity, *, user_id, frame_translation=None):
    from services.world_banishment_return_service import locate, _visible_npc
    from services.adjudication_service import assert_no_pending_adjudication
    if not host_allowed(session, user_id):
        raise HTTPException(403, '只有当前主持者可以复核返场现场。')
    key, row, target_id, target = locate(session, identity)
    assert_no_pending_adjudication(session)
    ledger = records(session)
    actors, _ = await _world_actors(db, session, ledger, readonly=True)
    if target_id not in actors or isinstance(actors[target_id], dict) and not _visible_npc(session, ledger, target_id, user_id, row):
        raise HTTPException(403, '当前没有可复核的返场信息。')
    current, physical = review_geometry(session, row, ledger, actors)
    if not reviewable(session, row, target, user_id, geometry=current):
        raise HTTPException(409, '请在原地点处理仍待复核的返场；当前记录已改变。')
    from services.banishment_frame_translation_service import source_frame, translate
    frame_view = source_frame(physical, row['arena'])
    raw_current = deepcopy(current)
    translation_evidence = None
    if frame_translation is not None:
        current, translation_evidence = translate(session, key, row, physical, frame_translation)
    translated_outside = set(translation_evidence['outside']) if translation_evidence else set()
    deferred_private = set()
    # The original frame and obstacles/hazards cannot be erased by attestation.
    geometry = deepcopy(row['arena'])
    if physical and all(type(current.get(name)) is int and current[name] == geometry.get(name)
            for name in ('width', 'height')):
        # An exploration layout can legitimately have a different extent. Its
        # coordinates and terrain provide no hints on the original battlefield;
        # the host can still attest that original frame, without resizing it.
        geometry['positions'].update(deepcopy(current['positions']))
        geometry['grid_data'] = merge_return_terrain(geometry['grid_data'], current['grid_data'])
    width, height = geometry.get('width'), geometry.get('height')
    if type(width) is not int or type(height) is not int or not (1 <= width <= 40 and 1 <= height <= 40):
        raise HTTPException(409, '原场地边界缺失，不能猜测或扩大返场范围。')
    world = read_gameplay_state(session).world
    aliases = {actor_id: (entry.get('world_entity_id') or actor_id) for actor_id, entry in ledger['actors'].items()}
    # Other retained actors also have explicit world identities.
    from services.stoneskin_presence_service import explicit_world_npc_id
    state = read_gameplay_state(session)
    enemies = list((session.game_state or {}).get('enemies') or [])
    for actor_id, actor in actors.items():
        if isinstance(actor, dict):
            aliases[actor_id] = explicit_world_npc_id(state, actor, enemies) or aliases.get(actor_id, actor_id)
    from services.banishment_legacy_site_repair_service import repairable_positions
    known_identities = {*world.entities, *actors, *ledger['actors'], *aliases, *aliases.values()}
    for source in ledger['casts'].values():
        known_identities.update(source['cast']['targets'])
    if frame_view:
        # Validate the complete source before filtering translated outside points.
        # Unknown or conflicting aliases cannot disappear merely by moving off-board.
        source_points = {}
        for raw, point in physical.positions.items():
            canonical = aliases.get(raw, raw)
            value = point.model_dump()
            if canonical not in known_identities or canonical in source_points and source_points[canonical] != value:
                raise HTTPException(409, UNKNOWN)
            source_points[canonical] = value
    legacy_unknown = repairable_positions(session, key, row, known_identities)
    trusted = {}
    source_positions = (current['positions'] if physical and all(current.get(name) == geometry.get(name)
        for name in ('width', 'height')) else row['arena'].get('positions', {})
        if not physical and row['arena'].get('valid') else {})
    for actor_id, point in source_positions.items():
        canonical = aliases.get(actor_id, actor_id)
        if canonical in trusted and trusted[canonical] != point:
            raise HTTPException(409, UNKNOWN)
        trusted[canonical] = point
    from services.banishment_private_ruling_service import known_position_ids, stale_position_evidence
    known = await known_position_ids(db, session, ledger, aliases)
    private, unplaced_private, stale_private = {}, set(), {}
    translated_outside = {aliases.get(identity, identity) for identity in translated_outside}
    def retain_private(identity):
        if identity in translated_outside:
            return
        if frame_view and frame_translation is None and any(aliases.get(k, k) == identity for k in physical.positions):
            deferred_private.add(identity)
            return
        point = trusted.get(identity)
        entity = world.entities.get(identity)
        if point is None and entity and entity.kind == 'npc':
            evidence = stale_position_evidence(session, key, row, identity, aliases, physical)
            if identity not in known or evidence:
                unplaced_private.add(identity)
                if evidence:
                    stale_private[identity] = evidence
                return
        if not occupancy_position(point) or not (0 <= point['x'] < width and 0 <= point['y'] < height):
            raise HTTPException(409, UNKNOWN)
        private[identity] = occupancy_copy(point)

    if frame_view and frame_translation is None:
        for raw in physical.positions:
            canonical = aliases.get(raw, raw)
            entity = world.entities.get(canonical)
            if entity and entity.kind == 'object':
                deferred_private.add(canonical)
            elif not entity and canonical not in known_identities:
                raise HTTPException(409, UNKNOWN)

    names, absent = {}, set()
    for actor_id, actor in actors.items():
        canonical = aliases.get(actor_id, actor_id)
        if not present_in_scene(actor, session):
            absent.add(canonical)
            continue
        npc = world.entities.get(canonical) if isinstance(actor, dict) else None
        if npc and (npc.location_id != row['scope']['location_id'] or npc.state.get('present') is False or npc.state.get('departed')):
            absent.add(canonical)
            continue
        if npc and (npc.visibility.scope != 'party' or npc.state.get('hidden') is True):
            retain_private(canonical)
            continue
        names[canonical] = field(actor, 'name', '已知生物')
    for entity_id, entity in world.entities.items():
        if entity.kind != 'npc' or entity.location_id != row['scope']['location_id'] or entity_id in absent:
            continue
        if (entity.state.get('present') is False or entity.state.get('departed')
                or entity.state.get('banishment_status') in AWAY
                or entity.state.get('current_plane', row['scope']['plane']) != row['scope']['plane']):
            absent.add(entity_id)
            continue
        if entity.visibility.scope != 'party' or entity.state.get('hidden') is True:
            retain_private(entity_id)
            continue
        names.setdefault(entity_id, entity.name)
    old, fixed, heights = {}, {}, {}
    for identity_key, point in geometry.get('positions', {}).items():
        canonical = aliases.get(identity_key, identity_key)
        if identity_key in legacy_unknown:
            continue  # Candidate only: GET never archives or removes it.
        if canonical in absent:
            continue
        if canonical in private or canonical in unplaced_private or canonical in translated_outside or canonical in deferred_private:
            continue  # Retained or explicitly pending private positions are never public hints.
        entity = world.entities.get(canonical)
        if entity and entity.kind == 'object' and (entity.visibility.scope != 'party' or entity.state.get('hidden') is True):
            retain_private(canonical)
            continue
        if not occupancy_position(point) or point.get('z', 0) and trusted.get(canonical) != point:
            raise HTTPException(409, UNKNOWN)
        point = occupancy_copy(point)
        if canonical in names:
            if point.get('z', 0):
                heights[canonical] = point['z']
            point = {'x': point['x'], 'y': point['y']}
            if not (0 <= point['x'] < width and 0 <= point['y'] < height):
                point = None  # No in-board hint; host must explicitly attest again.
            if canonical in old and old[canonical] != point:
                raise HTTPException(409, UNKNOWN)
            old[canonical] = point
        else:
            entity = world.entities.get(canonical)
            if not entity or entity.kind != 'object' or entity.visibility.scope != 'party' or entity.state.get('hidden') is True:
                raise HTTPException(409, UNKNOWN)
            fixed[canonical] = point
    if len(names) > 300:
        raise HTTPException(409, '当前场景超出有限复核范围，请使用可靠的场景位置更新。')
    occupants = [{'id': opaque(actor_id), 'name': name, 'previous_position': old.get(actor_id)} for actor_id, name in sorted(names.items())]
    fixed_cells = {(point['x'], point['y']) for point in fixed.values()}
    blocked = [{'x': x, 'y': y} for y in range(height) for x in range(width)
        if blocked_cell(geometry.get('grid_data', {}).get(f'{x}_{y}')) or (x, y) in fixed_cells]
    origin = target.get('origin')
    if not planar_origin(origin):
        raise HTTPException(409, '原返场起点缺失、格式无效或含有未知高度，不能猜测或改写。')
    token = sha256(json.dumps([key, target, row, raw_current, state.world.model_dump(), sorted(names.items()),
        int(session.session_revision or 0), scope(session), user_id], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    public = {'return_id': identity, 'token': token, 'width': width, 'height': height,
        'origin': {'x': origin['x'], 'y': origin['y']}, 'blocked': blocked,
        'occupants': occupants, 'session_revision': int(session.session_revision or 0), 'source_frame': frame_view}
    return public, {'key': key, 'row': row, 'geometry': geometry, 'physical': physical,
        'names': names, 'fixed': fixed, 'private': private, 'unplaced_private': unplaced_private,
        'stale_private': stale_private, 'aliases': aliases, 'heights': heights,
        'legacy_unknown': legacy_unknown, 'known_identities': known_identities,
        'deferred_private': deferred_private, 'translated_outside': translated_outside, 'translation_evidence': translation_evidence}
