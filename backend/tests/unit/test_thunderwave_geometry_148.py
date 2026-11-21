"""Approved cube boundaries and saved aims; no executor or UI substitution."""
import pytest
from fastapi import HTTPException

from services.combat_thunderwave_target_service import (
    thunderwave_member, thunderwave_direction, thunderwave_offset, validate_thunderwave_aim)
from services.combat_burning_hands_target_service import validate_saved_area_aim
from services.combat_area_target_service import shatter_path_blocked


@pytest.mark.parametrize('heading,expected', [
    ((1, 0), {(x, y) for x in range(4) for y in (-1, 0, 1)} - {(0, 0)}),
    ((1, 1), {(x, y) for x in range(-1, 4) for y in range(-1, 4)
        if 0 <= x+y <= 4 and abs(x-y) <= 2} - {(0, 0)}),
])
def test_cube_includes_departure_face_but_not_origin(heading, expected):
    origin, direction = {'x': 8, 'y': 5}, dict(zip(('x', 'y'), heading))
    actual = {(x, y) for x in range(-4, 5) for y in range(-4, 5)
        if thunderwave_member(origin, direction, {'x': 8+x, 'y': 5+y})}
    assert actual == expected
    assert thunderwave_member(origin, direction, origin, include_origin=True)


@pytest.mark.parametrize('direction', [
    {'x': 1, 'y': 0}, {'x': 1, 'y': 1}, {'x': 0, 'y': 1}, {'x': -1, 'y': 1},
    {'x': -1, 'y': 0}, {'x': -1, 'y': -1}, {'x': 0, 'y': -1}, {'x': 1, 'y': -1},
])
def test_all_headings_keep_the_same_width_and_length(direction):
    import math
    origin = {'x': 8, 'y': 5}
    norm = math.hypot(direction['x'], direction['y'])
    for forward, lateral, included in [(3, 1.5, True), (3.001, 0, False), (2, 1.501, False), (-0.001, 0, False)]:
        point = {'x': 8+(forward*direction['x']-lateral*direction['y'])/norm,
            'y': 5+(forward*direction['y']+lateral*direction['x'])/norm}
        assert thunderwave_member(origin, direction, point) is included


def test_fractional_face_offset_preserves_arbitrary_face_choice():
    origin, direction = {'x': 4, 'y': 5}, {'x': 1, 'y': 0}
    assert thunderwave_member(origin, direction, {'x': 7, 'y': 8}, face_offset_ft=7.5)
    assert not thunderwave_member(origin, direction, {'x': 7, 'y': 4}, face_offset_ft=7.5)
    assert thunderwave_member(origin, direction, {'x': 6, 'y': 7}, face_offset_ft=2.5)
    assert not thunderwave_member(origin, direction, {'x': 6, 'y': 7}, face_offset_ft=2.499)
    assert shatter_path_blocked({'5_5': 'wall'}, origin, {'x': 7, 'y': 5})
    assert not shatter_path_blocked({'5_5': 'half_cover'}, origin, {'x': 7, 'y': 5})


@pytest.mark.parametrize('value', [None, True, '0', float('nan'), float('inf'), 7.5001, -7.5001])
def test_missing_or_invalid_face_offset_cannot_restore_paid_ready(value):
    with pytest.raises(HTTPException):
        thunderwave_offset(value)


@pytest.mark.parametrize('missing', ['aoe_direction', 'area_include_origin', 'area_face_offset_ft'])
def test_paid_ready_does_not_invent_original_aim(missing):
    ready = {'aoe_direction': '1_0', 'area_include_origin': False, 'area_face_offset_ft': 2.125}
    snapshot = {'spell': {'name_en': 'Thunderwave'}, 'spell_level': 1}
    assert validate_thunderwave_aim(ready) == ({'x': 1, 'y': 0}, 2.125)
    validate_saved_area_aim(ready, snapshot, 1)
    ready.pop(missing)
    with pytest.raises(HTTPException) as error:
        validate_saved_area_aim(ready, snapshot, 1)
    assert error.value.status_code == 409


def test_no_zero_heading_or_invalid_direction():
    for value in ('0_0', '2_1', {'x': True, 'y': 0}, None):
        with pytest.raises(HTTPException):
            thunderwave_direction(value)
