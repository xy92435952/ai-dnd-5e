"""The 2014 cylinder uses the map floor and known heights in feet."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from services.combat_ice_storm_target_service import (
    ice_storm_cylinder_contains, ice_storm_point, ice_storm_terrain_cells, validate_ice_storm_center,
)


@pytest.mark.parametrize('point,inside', [
    ({'x': 10, 'y': 5}, True),
    ({'x': 10, 'y': 9, 'z': 40}, True),
    ({'x': 6, 'y': 5, 'z': 20}, True),
    ({'x': 6, 'y': 6, 'z': 20}, False),
    ({'x': 10, 'y': 6, 'z': 45}, False),
    ({'x': 10, 'y': 6, 'z': None}, False),
])
def test_radius_height_and_origin_apply_to_the_entire_cylinder(point, inside):
    assert ice_storm_cylinder_contains(ice_storm_point('10_5'), point) is inside
    assert ice_storm_cylinder_contains(ice_storm_point('10_5_40'), point) is inside


@pytest.mark.parametrize('point', ['10_5_20', '20_5', '10_12', '10_5_40_0', {'x': 10, 'y': 5, 'z': True}])
def test_only_valid_planar_cells_and_circle_heights_are_cast_origins(point):
    with pytest.raises(HTTPException) as caught:
        ice_storm_point(point)
    assert caught.value.status_code == 400


def test_far_center_moves_to_the_near_side_of_total_cover():
    caster = {'id': 'caster'}
    combat = SimpleNamespace(entity_positions={'caster': {'x': 2, 'y': 5}}, grid_data={'5_5': 'wall'})
    assert validate_ice_storm_center(combat, caster, 'caster', '8_5_40') == {'x': 4, 'y': 5, 'z': 40}


def test_range_counts_known_vertical_distance_and_includes_300_feet():
    caster = {'id': 'caster'}
    combat = SimpleNamespace(entity_positions={'caster': {'x': 2, 'y': 5, 'z': 340}}, grid_data={})
    assert validate_ice_storm_center(combat, caster, 'caster', '5_5_40') == {'x': 5, 'y': 5, 'z': 40}
    combat.entity_positions['caster']['z'] = 345
    with pytest.raises(HTTPException, match='300尺'):
        validate_ice_storm_center(combat, caster, 'caster', '5_5_40')


def test_clean_floor_has_49_cells_and_total_cover_clips_terrain_as_well_as_damage():
    center = ice_storm_point('10_5')
    assert len(ice_storm_terrain_cells(center, {})) == 49
    grid = {'11_5': 'wall', '9_5': 'half_cover', '10_6': 'hazard'}
    cells = ice_storm_terrain_cells(center, grid)
    assert {'10_5', '9_5', '10_6'} <= set(cells)
    assert {'11_5', '12_5', '13_5'}.isdisjoint(cells)
