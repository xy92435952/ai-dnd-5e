from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from services.combat_pushing_service import plan_push


@pytest.mark.parametrize('source,target,grid,occupied,distance,expected,reason', [
    ((0, 0), (1, 1), {}, {}, 15, (4, 4), None),
    ((0, 0), (1, 1), {'1_2': 'wall', '2_1': 'wall'}, {}, 15, (1, 1), 'corner'),
    ((0, 0), (2, 1), {}, {}, 15, (5, 3), None),
    ((10, 10), (8, 9), {}, {}, 15, (5, 8), None),
    ((17, 5), (18, 5), {}, {}, 15, (19, 5), 'boundary'),
    ((1, 1), (0, 1), {}, {}, 15, (0, 1), 'boundary'),
    ((5, 5), (6, 5), {'7_5': 'total_cover'}, {}, 15, (6, 5), 'obstacle'),
    ((5, 5), (6, 5), {}, {'ally': {'x': 8, 'y': 5}}, 15, (7, 5), 'occupied'),
    ((5, 5), (6, 5), {'7_5': 'difficult'}, {}, 15, (9, 5), None),
    ((5, 5), (5, 5), {}, {}, 15, (5, 5), 'no_direction'),
    ((5, 5), (5, 5), {}, {}, 0, (5, 5), None),
])
def test_push_ray_stays_inside_board_and_stops_at_obstructions(source, target, grid, occupied, distance, expected, reason):
    battle = SimpleNamespace(entity_positions={'source': dict(zip(('x', 'y'), source)),
        'target': dict(zip(('x', 'y'), target)), **occupied}, grid_data=grid)
    result = plan_push(battle, source_id='source', target_id='target', distance_ft=distance)
    assert result['to'] == dict(zip(('x', 'y'), expected))
    assert result['blocked_by'] == reason
    assert battle.entity_positions['target'] == dict(zip(('x', 'y'), target))


@pytest.mark.parametrize('distance', [None, -5, 4, 20, True])
def test_invalid_distance_rejected_before_state_change(distance):
    with pytest.raises(HTTPException):
        plan_push(SimpleNamespace(), source_id='a', target_id='b', distance_ft=distance)
