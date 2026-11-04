"""Explicit, finite host translation of one trusted current physical layout."""
from copy import deepcopy
from hashlib import sha256
import json
import re

from fastapi import HTTPException

from services.banishment_return_geometry_service import occupancy_position, occupancy_copy, merge_return_terrain


def source_frame(physical, arena):
    if physical and all(type(v) is int for v in (physical.width, physical.height)):
        if (physical.width, physical.height) != (arena.get('width'), arena.get('height')):
            return {'width': physical.width, 'height': physical.height}
    return None


def translate(session, key, row, physical, selection):
    """Return private evidence; never mutate or replace the original origin."""
    from services.world_banishment_return_service import journal
    if not source_frame(physical, row['arena']):
        raise HTTPException(409, '当前没有可对齐的不同尺寸场地图，请重新打开现场复核。')
    width, height = row['arena'].get('width'), row['arena'].get('height')
    if type(width) is not int or type(height) is not int or not (1 <= width <= 40 and 1 <= height <= 40):
        raise HTTPException(409, '原场地边界缺失，不能建立地图对齐。')
    source = physical.model_dump()
    fingerprint = sha256(json.dumps([key, source], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    prior = journal(session).get('frame_translations', {}).get(fingerprint)
    offset = selection.model_dump()
    if prior and prior['translation'] != offset:
        raise HTTPException(409, '这份场地记录已确认过对齐关系，请沿用原结果；不能重复改写。')
    positions, outside = {}, []
    for identity, point in source['positions'].items():
        if not occupancy_position(point) or not (0 <= point['x'] < physical.width and 0 <= point['y'] < physical.height):
            raise HTTPException(409, '当前场地图存在无法核实的坐标，原返场记录已保留。')
        translated = {**occupancy_copy(point), 'x': point['x'] + offset['x'], 'y': point['y'] + offset['y']}
        if 0 <= translated['x'] < width and 0 <= translated['y'] < height:
            positions[identity] = translated
        else:
            outside.append(identity)  # Proven outside; no clamping or rerolling.
    grid = {}
    for tile, value in source['grid_data'].items():
        if not re.fullmatch(r'(0|[1-9][0-9]*)_(0|[1-9][0-9]*)', tile):
            raise HTTPException(409, '当前场地图地形坐标无效，不能建立对齐。')
        x, y = map(int, tile.split('_'))
        if x >= physical.width or y >= physical.height:
            raise HTTPException(409, '当前场地图地形超出边界，不能建立对齐。')
        x, y = x + offset['x'], y + offset['y']
        if 0 <= x < width and 0 <= y < height: grid[f'{x}_{y}'] = deepcopy(value)
    evidence = {'fingerprint': fingerprint, 'source_key': key, 'source': source,
        'translation': offset, 'scope': deepcopy(row['scope']),
        'original_width': width, 'original_height': height,
        'positions': deepcopy(positions), 'outside': sorted(outside)}
    geometry = {'width': width, 'height': height, 'positions': positions,
        'grid_data': merge_return_terrain(row['arena']['grid_data'], grid)}
    return geometry, evidence
