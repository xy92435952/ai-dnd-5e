from __future__ import annotations

import math
from typing import Any

from services.combat_tactical_service import DIFFICULT_TERRAIN, terrain_kind


def difficult_terrain_at(grid_data, cell, *, position=None):
    from services.combat_ice_storm_terrain_service import ice_storm_terrain_at
    return (terrain_kind((grid_data or {}).get(cell)) in DIFFICULT_TERRAIN
            or ice_storm_terrain_at(grid_data, cell, z=(position or {}).get('z', 0)))


def movement_blocked_cells(grid_data, from_pos, to_pos, *, include_corners=False):
    from services.combat_tactical_service import WALL_TERRAIN, TOTAL_COVER_TERRAIN
    path = build_movement_path_cells(from_pos, to_pos)
    cells = list(path)
    if include_corners:
        previous = from_pos
        for cell in path:
            if cell['x'] != previous['x'] and cell['y'] != previous['y']:
                cells.extend({'x': x, 'y': y, 'cell': f'{x}_{y}'} for x, y in (
                    (cell['x'], previous['y']), (previous['x'], cell['y'])))
            previous = cell
    return [cell for cell in cells
        if terrain_kind((grid_data or {}).get(cell['cell'])) in WALL_TERRAIN | TOTAL_COVER_TERRAIN]


def build_movement_path_cells(
    from_pos: dict[str, Any] | None,
    to_pos: dict[str, Any] | None,
) -> list[dict[str, int | str]]:
    if not from_pos or not to_pos:
        return []
    try:
        ax = int(from_pos["x"])
        ay = int(from_pos["y"])
        tx = int(to_pos["x"])
        ty = int(to_pos["y"])
    except (KeyError, TypeError, ValueError):
        return []

    dx = tx - ax
    dy = ty - ay
    steps = max(abs(dx), abs(dy))
    if steps <= 0:
        return []

    cells: list[dict[str, int | str]] = []
    seen: set[str] = set()
    for index in range(1, steps + 1):
        cx = ax + _round_like_js(dx * index / steps)
        cy = ay + _round_like_js(dy * index / steps)
        key = f"{cx}_{cy}"
        if key in seen:
            continue
        seen.add(key)
        cells.append({"cell": key, "x": cx, "y": cy})
    return cells


def build_movement_cost_breakdown(
    grid_data: dict[str, Any] | None,
    from_pos: dict[str, Any] | None,
    to_pos: dict[str, Any] | None,
    *,
    base_cost: int | None = None,
    crawling: bool = False,
    ignore_difficult_terrain: bool = False,
) -> dict[str, Any]:
    path = build_movement_path_cells(from_pos, to_pos)
    base = max(0, int(base_cost if base_cost is not None else len(path) or 0))
    terrain = dict(grid_data or {})
    difficult_cells: list[dict[str, Any]] = []
    height = (to_pos or {}).get('z', (from_pos or {}).get('z', 0))

    for cell in path:
        key = str(cell["cell"])
        value = terrain.get(key, "")
        kind = terrain_kind(value)
        if not difficult_terrain_at(terrain, key, position={'z': height}):
            continue
        overlay_only = kind not in DIFFICULT_TERRAIN
        difficult_cells.append({
            "cell": key,
            "terrain": 'difficult' if overlay_only else kind,
            "label": '冰雹' if overlay_only else _terrain_label(value, kind),
            "extra_cost": 0 if ignore_difficult_terrain else 1,
        })

    difficult_extra = sum(
        int(cell["extra_cost"] if cell.get("extra_cost") is not None else 1)
        for cell in difficult_cells
    )
    return {
        "steps": len(path),
        "base_cost": base,
        "movement_cost": base + difficult_extra + (len(path) if crawling else 0),
        **({"crawl_extra": len(path)} if crawling else {}),
        "difficult_terrain_extra": difficult_extra,
        "difficult_terrain_cells": difficult_cells,
        "ignores_difficult_terrain": bool(ignore_difficult_terrain and difficult_cells),
        "path": path,
    }


def _terrain_label(value: Any, terrain: str) -> str:
    if isinstance(value, dict):
        return str(
            value.get("name")
            or value.get("label")
            or value.get("title")
            or _default_label(terrain)
        )
    return _default_label(terrain)


def _default_label(terrain: str) -> str:
    return "Difficult terrain" if terrain in DIFFICULT_TERRAIN else str(terrain or "Terrain")


def _round_like_js(value: float) -> int:
    return math.floor(value + 0.5)
