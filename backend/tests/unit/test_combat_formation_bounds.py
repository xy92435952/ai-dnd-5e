"""Fallback formations stay on the battlefield without stacking combatants."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from services.game_combat_setup_service import _initial_combat_positions


@pytest.mark.parametrize('count', [5, 12, 239])
@pytest.mark.parametrize('template', [None, {'enemy_roles': [{'name': 'Guard', 'role': 'defender'}]}])
def test_generated_formation_is_bounded_and_unique(count, template):
    positions = _initial_combat_positions([SimpleNamespace(id='hero')],
        [{'id': f'guard_{i}', 'name': 'Guard'} for i in range(count)], template)
    points = [(p['x'], p['y']) for p in positions.values()]
    assert len(points) == len(set(points)) == count+1
    assert all(0 <= x < 20 and 0 <= y < 12 for x, y in points)
    assert positions['hero'] == {'x': 2, 'y': 3}


def test_formation_refuses_over_capacity_instead_of_stacking_or_dropping_actors():
    with pytest.raises(HTTPException) as error:
        _initial_combat_positions([SimpleNamespace(id='hero')],
            [{'id': f'guard_{i}'} for i in range(240)], None)
    assert error.value.status_code == 409


def test_default_and_overflow_positions_respect_blocked_cells_and_party_occupancy():
    walls = {f'{x}_{y}': 'wall' for y in range(12) for x in range(20) if x != 0}
    positions = _initial_combat_positions([SimpleNamespace(id=f'hero_{i}') for i in range(10)],
        [{'id': 'guard'}], None, grid_data=walls)
    points = [(p['x'], p['y']) for p in positions.values()]
    assert len(points) == len(set(points)) == 11
    assert all(x == 0 and 0 <= y < 12 for x, y in points)
    with pytest.raises(HTTPException):
        _initial_combat_positions([SimpleNamespace(id='hero')], [], None,
            grid_data={f'{x}_{y}': {'blocks_movement': True} for y in range(12) for x in range(20)})
