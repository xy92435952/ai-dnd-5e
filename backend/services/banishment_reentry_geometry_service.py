"""Retain the original return frame when an actual encounter takes ownership."""
from copy import deepcopy
import re

from fastapi import HTTPException

from services.banishment_return_geometry_service import (
    authored_return_drop, merge_return_terrain, supported_return_origin,
)


def original_frame(row):
    arena = row.get('arena') or {}
    width, height = arena.get('width'), arena.get('height')
    if (type(width) is not int or type(height) is not int or not (1 <= width <= 20 and 1 <= height <= 12)
            or not isinstance(arena.get('grid_data'), dict)
            or any(not supported_return_origin(target.get('origin'), arena['grid_data'])
                for target in row['cast']['targets'].values()
                if target['status'] in {'active', 'return_pending'})):
        raise HTTPException(409, '原返场场地无法对应当前战场，请先在原地点处理返场；原记录已保留。')
    return arena


def reentry_grid(session, grid, *, sites=None):
    from services.banishment_reentry_service import pending_here
    for key, row in pending_here(session).items():
        original = original_frame(row)['grid_data']
        grid = merge_return_terrain(sites[key]['grid_data'] if sites is not None else original, grid)
    return grid


def combat_return_frame(session, combat, cast):
    """Read the canonical source; a fresh encounter is not a new return origin."""
    key = cast.get('world_origin_record_id')
    if not key:
        return {'width': 20, 'height': 12, 'grid_data': combat.grid_data or {}}
    from services.banishment_continuation_service import records
    row = records(session)['casts'].get(key)
    if not row or row.get('phase') != 'combat_owned' or row.get('combat_owner') != str(combat.id):
        raise HTTPException(409, '原返场场地的归属已改变，请恢复原请求。')
    arena = original_frame(row)
    return {'width': arena['width'], 'height': arena['height'],
        'grid_data': merge_return_terrain(arena['grid_data'], combat.grid_data or {})}


def handoff_arena(combat, previous, *, session, actors, key):
    arena = previous['arena'] if previous else {'width': 20, 'height': 12, 'grid_data': {}}
    grid = {tile: deepcopy(value) for tile, value in (combat.grid_data or {}).items()
        if re.fullmatch(r'\d+_\d+', tile)}
    authored = (combat.grid_data or {}).get('_authored_fall_cells')
    if isinstance(authored, dict):
        drops = {}
        for tile, cell in authored.items():
            if not re.fullmatch(r'\d+_\d+', tile) or not isinstance(cell, dict):
                continue
            x, y = map(int, tile.split('_'))
            if (x < arena['width'] and y < arena['height']
                    and authored_return_drop(combat.grid_data, {'x': x, 'y': y, 'z': cell.get('fall_from_z_ft')})):
                drops[tile] = deepcopy(cell)
        if drops:
            grid['_authored_fall_cells'] = drops
    positions = deepcopy(combat.entity_positions or {})
    valid = True
    if previous:
        from services.banishment_reentry_occupancy_service import return_positions
        recovered = return_positions(session, combat, {'world_origin_record_id': key}, actors, positions)
        valid = recovered is not None
        positions = recovered if valid else {**deepcopy(arena.get('positions', {})), **positions}
    else:
        # A bystander need not own a timed effect to retain its world identity.
        # Store the actual coordinates verbatim, including unsupported legacy
        # heights; identity preservation is not permission to repair geometry.
        from services.banishment_reentry_occupancy_service import aliases, UNKNOWN
        from services.banishment_continuation_service import records
        identities = aliases(session, records(session), [actor for actor in actors.values() if isinstance(actor, dict)])
        canonical = {}
        for identity, point in positions.items():
            identity = identities.get(identity, identity)
            if identity in canonical and canonical[identity] != point:
                raise HTTPException(409, UNKNOWN)
            canonical[identity] = point
        positions = canonical
    return {'valid': valid, 'width': arena['width'], 'height': arena['height'],
        'positions': positions,
        'grid_data': merge_return_terrain(arena['grid_data'], grid)}
