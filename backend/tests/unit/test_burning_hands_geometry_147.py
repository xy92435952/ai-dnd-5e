"""Declared project geometry and missing-original-aim safeguards."""
import pytest
from fastapi import HTTPException
from services.combat_burning_hands_target_service import (
    burning_direction, burning_member, direction_from_point, validate_saved_area_aim)
from services.combat_area_target_service import shatter_path_blocked


@pytest.mark.parametrize('direction,expected', [
    ({'x': 1, 'y': 0}, {(1, 0), (2, -1), (2, 0), (2, 1), (3, -1), (3, 0), (3, 1)}),
    ({'x': 1, 'y': 1}, {(1, 1), (1, 2), (2, 1), (2, 2), (1, 3), (3, 1)}),
])
def test_fifteen_foot_flat_ended_cone_has_expected_cell_centres(direction, expected):
    origin = {'x': 8, 'y': 5}
    actual = {(x, y) for x in range(-4, 5) for y in range(-4, 5)
        if burning_member(origin, direction, {'x': 8+x, 'y': 5+y})}
    assert actual == expected
    assert burning_member(origin, direction, origin, include_origin=True)
    assert not burning_member(origin, direction, origin)


def test_direction_is_relative_and_wall_blocks_beyond_it_but_not_half_cover():
    assert direction_from_point({'x': 4, 'y': 5}, '9_6') == {'x': 1, 'y': 1}
    origin, point = {'x': 4, 'y': 5}, {'x': 7, 'y': 5}
    assert shatter_path_blocked({'6_5': 'wall'}, origin, point)
    assert not shatter_path_blocked({'6_5': 'half_cover'}, origin, point)


@pytest.mark.parametrize('value', ['0_0', '2_1', None, {'x': True, 'y': 0}])
def test_unknown_or_zero_direction_cannot_be_invented(value):
    with pytest.raises(HTTPException):
        burning_direction(value)


@pytest.mark.parametrize('missing', ['aoe_direction', 'area_include_origin'])
def test_paid_ready_requires_original_relative_direction_and_origin_choice(missing):
    ready = {'aoe_direction': '1_0', 'area_include_origin': False}
    snapshot = {'spell': {'name_en': 'Burning Hands'}, 'spell_level': 1}
    validate_saved_area_aim(ready, snapshot, 1)
    ready.pop(missing)
    with pytest.raises(HTTPException) as error:
        validate_saved_area_aim(ready, snapshot, 1)
    assert error.value.status_code == 409
