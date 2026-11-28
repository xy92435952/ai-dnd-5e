"""Validate a return frame and preserve its obstacles across scene recovery."""
from copy import deepcopy
from hashlib import sha256
from math import isfinite

from services.combat_tactical_service import terrain_kind


def blocked_cell(cell):
    return terrain_kind(cell) in {'wall', 'blocking', 'blocker', 'total_cover'} or isinstance(cell, dict) and cell.get('blocks_movement')


def merge_return_terrain(original, current):
    from services.combat_hazard_service import describe_movement_hazard
    merged = deepcopy(original)
    for tile, value in current.items():
        if tile == '_authored_fall_cells':
            continue
        old = merged.get(tile)
        parts = tile.split('_')
        hazard = len(parts) == 2 and all(part.isdigit() for part in parts) and describe_movement_hazard(
            {tile: old}, {'x': int(parts[0]), 'y': int(parts[1])})
        if hazard and blocked_cell(value):
            merged[tile] = {**(old if isinstance(old, dict) else {'terrain': old}), 'blocks_movement': True}
        elif not blocked_cell(old) and not hazard:
            merged[tile] = deepcopy(value)
    drops = current.get('_authored_fall_cells')
    if isinstance(drops, dict) and drops:
        remembered = merged.get('_authored_fall_cells')
        merged['_authored_fall_cells'] = {**deepcopy(drops), **(remembered if isinstance(remembered, dict) else {})}
    return merged


def authored_return_drop(grid, position):
    """Read a drop that starts at the exact saved return height."""
    if not occupancy_position(position):
        return None
    cells = (grid or {}).get('_authored_fall_cells')
    if not isinstance(cells, dict):
        return None
    cell = cells.get(f'{position["x"]}_{position["y"]}')
    if not isinstance(cell, dict) or cell.get('terrain') != 'drop':
        return None
    start, landing, label = cell.get('fall_from_z_ft'), cell.get('landing_z_ft'), cell.get('label')
    if (type(start) not in (int, float) or type(landing) not in (int, float)
            or start != position.get('z', 0) or not 0 <= landing < start
            or not isinstance(label, str) or not label.strip()):
        return None
    return {'position': deepcopy(position), 'landing_z_ft': landing, 'label': label}


def supported_return_origin(point, grid):
    return planar_origin(point) or authored_return_drop(grid, point) is not None


def planar_origin(point):
    # Historical formations could place an actor beyond the board. Keep that
    # exact origin as the distance anchor, as combat returns already do. Only
    # destinations/occupants must be inside; do not clamp or resize the frame.
    return (isinstance(point, dict) and type(point.get('x')) is int and type(point.get('y')) is int
        and type(point.get('z', 0)) in (int, float) and point.get('z', 0) == 0)


def occupancy_position(point):
    """Trusted occupants reserve a board column while retaining height."""
    return (isinstance(point, dict) and type(point.get('x')) is int and type(point.get('y')) is int
        and type(point.get('z', 0)) in (int, float) and 0 <= point.get('z', 0) <= 10000
        and isfinite(point.get('z', 0)))


def occupancy_copy(point):
    result = {'x': point['x'], 'y': point['y']}
    if point.get('z', 0) != 0:
        result['z'] = point['z']
    return result


def planar_frame(geometry, row):
    width, height = geometry.get('width'), geometry.get('height')
    if type(width) is not int or type(height) is not int or not (1 <= width <= 40 and 1 <= height <= 40):
        return False
    def point_valid(point):
        return occupancy_position(point) and 0 <= point['x'] < width and 0 <= point['y'] < height
    return (all(point_valid(point) for point in geometry.get('positions', {}).values())
        and all(supported_return_origin(target.get('origin'), (row.get('arena') or {}).get('grid_data'))
            for target in row['cast']['targets'].values()
            if target['status'] in {'active', 'return_pending'}))


def complete_scene_occupancy(session, row, geometry, ledger, actors):
    """Private coordinates may be used by the server, but absent ones aren't free space."""
    from services.banishment_world_service import present_in_scene, AWAY
    from services.gameplay_domain import read_gameplay_state
    from services.stoneskin_presence_service import explicit_world_npc_id
    state = read_gameplay_state(session)
    world = state.world
    enemies = list((session.game_state or {}).get('enemies') or [])
    aliases = {actor_id: entry.get('world_entity_id') or actor_id for actor_id, entry in ledger['actors'].items()}
    for actor_id, actor in actors.items():
        if isinstance(actor, dict):
            aliases[actor_id] = explicit_world_npc_id(state, actor, enemies) or aliases.get(actor_id, actor_id)

    required, absent = set(), set()
    for actor_id, actor in actors.items():
        identity = aliases.get(actor_id, actor_id)
        if present_in_scene(actor, session):
            required.add(identity)
        else:
            absent.add(identity)
    for identity, entity in world.entities.items():
        if (entity.location_id != row['scope']['location_id'] or entity.state.get('present') is False
                or entity.state.get('departed') or entity.state.get('banishment_status') in AWAY
                or entity.state.get('current_plane', row['scope']['plane']) != row['scope']['plane']):
            absent.add(identity)
        elif entity.kind == 'npc':
            required.add(identity)
    # Old fixed/unknown occupants cannot disappear merely because a new partial
    # layout omitted them. Only actual presence/location evidence removes them.
    required.update(aliases.get(key, key) for key in row['arena'].get('positions', {}))
    required.difference_update(absent)
    required.difference_update(reviewed_outside(session, row, geometry, aliases, required))
    positions = {}
    for key, point in geometry['positions'].items():
        canonical = aliases.get(key, key)
        coordinates = (point['x'], point['y'], point.get('z', 0))
        if canonical in positions and positions[canonical] != coordinates:
            return False
        positions[canonical] = coordinates
    return required.issubset(positions)


def reviewed_outside(session, row, geometry, aliases, required):
    """Honor this site's explicit outside attestations, including old receipts.

    A fresh physical layout must establish its own occupancy. Legacy evidence
    is read only when the saved reviewed frame still matches; never install it.
    """
    if geometry != row['arena']:
        return set()
    if 'outside' in geometry:
        return {aliases.get(key, key) for key in geometry['outside']}
    from services.world_banishment_return_service import journal
    from services.banishment_continuation_service import same_scope
    returned = {aliases.get(key, key) for key, target in row['cast']['targets'].items() if target['status'] == 'returned'}
    def frame(value):
        value = deepcopy(value)
        value['positions'] = {key: point for key, point in value.get('positions', {}).items()
            if aliases.get(key, key) not in returned}
        return value
    expected = frame(geometry)
    outside = set()
    for review in journal(session).get('site_reviews', {}).values():
        if not same_scope(review.get('scope'), row['scope']) or frame(review.get('after_geometry', {})) != expected:
            continue
        confirmed = {item['id'] for item in review['body']['occupants']
            if item.get('position') is None and item.get('confirmed') is True}
        candidates = {*required, *aliases, *aliases.values(), *(str(c) for c in geometry.get('positions', {}))}
        # Character IDs need not occur in the retained NPC alias mapping.
        candidates.update(str(item) for item in review.get('before_geometry', {}).get('positions', {}))
        outside.update(aliases.get(key, key) for key in candidates if sha256(key.encode()).hexdigest() in confirmed)
    return outside
