"""The selected point and the erupted sphere are separate facts."""
import pytest
from fastapi import HTTPException

from services.combat_burning_hands_target_service import validate_saved_area_aim
from services.combat_fireball_target_service import (
    fireball_center,
    fireball_inside_radius,
    fireball_spread_paths,
)


def p(x, y):
    return {'x': x, 'y': y}


def test_wall_creates_the_origin_on_its_near_side():
    caster = p(2, 4)
    assert fireball_center(caster, '8_4', {'5_4': 'wall', '7_4': 'total_cover'}) == p(4, 4)
    assert fireball_center(caster, '8_4', {'3_4': 'opaque'}) == caster
    assert fireball_center(caster, '8_4', {'5_4': 'three_quarters_cover'}) == p(8, 4)
    assert fireball_center(caster, '4_6', {'3_4': 'wall', '2_5': 'total_cover'}) == caster


def test_caster_cell_is_a_valid_center():
    assert fireball_center(p(2, 4), '2_4', {}) == p(2, 4)
    assert fireball_inside_radius(p(2, 4), p(2, 4))


def test_known_planar_grid_and_inclusive_twenty_foot_radius():
    assert fireball_inside_radius(p(5, 5), p(9, 5))
    assert not fireball_inside_radius(p(5, 5), p(9, 6))
    assert fireball_inside_radius(p(5, 5), p(7, 8))
    for point in ('20_4', {'x': True, 'y': 4}, {'x': 2, 'y': 4, 'z': 5}):
        with pytest.raises(HTTPException) as error:
            fireball_center(p(2, 4), point, {})
        assert error.value.status_code == 400


@pytest.mark.parametrize('center', [None, '20_4', {'x': 0, 'y': 4, 'z': 5}])
def test_ready_refuses_to_reconstruct_a_missing_or_invalid_selected_point(center):
    snapshot = {'spell': {'name_en': 'Fireball'}, 'spell_level': 3}
    validate_saved_area_aim({'aoe_center': '8_4'}, snapshot, 3)
    with pytest.raises(HTTPException) as error:
        validate_saved_area_aim({'aoe_center': center, 'target_id': 'moved-enemy'}, snapshot, 3)
    assert error.value.status_code == 409


def test_spread_keeps_the_planar_radius_and_reports_short_routes():
    spread = fireball_spread_paths(p(8, 6), {'9_6': 'wall', '8_7': 'half_cover'})
    assert spread[(8, 6)] == ((8, 6),)
    assert len(spread[(12, 6)]) - 1 >= 4
    assert (12, 7) not in spread
    assert (9, 6) not in spread
    assert len(spread[(8, 7)]) - 1 == 1
    assert len(spread[(10, 6)]) - 1 <= 4


def test_spread_rejects_enclosures_and_closed_diagonal_corners():
    ring = {f'{x}_{y}': 'total_cover' for x in range(9, 12) for y in range(5, 8)
        if (x, y) != (10, 6)}
    assert (10, 6) not in fireball_spread_paths(p(8, 6), ring)
    closed = {cell: 'wall' for cell in ('8_5', '7_6', '9_6', '8_7')}
    assert fireball_spread_paths(p(8, 6), closed) == {(8, 6): ((8, 6),)}


def test_spread_measures_a_detour_without_selecting_a_path_budget():
    grid = {f'9_{y}': 'wall' for y in range(4, 9)}
    center, target = p(8, 6), p(11, 6)
    assert fireball_inside_radius(center, target)
    spread = fireball_spread_paths(center, grid)
    assert len(spread[(11, 6)]) - 1 > 4


@pytest.mark.parametrize('rule,expected', [('radius_only', []), ('route_limit', ['enemy'])])
def test_ai_planning_uses_the_same_affected_cells_for_friendly_fire(monkeypatch, rule, expected):
    from services import combat_fireball_target_service as fireball
    from services.combat_ai_area_targets import planned_area_targets

    monkeypatch.setattr(fireball, 'FIREBALL_SPREAD_RULE', rule)
    positions = {'caster': p(2, 6), 'enemy': p(8, 6), 'ally': p(11, 6)}
    grid = {f'9_{y}': 'wall' for y in range(4, 9)}
    hostiles = [{'id': 'enemy', 'hp_current': 100}]
    friends = [{'id': 'caster', 'hp_current': 100}, {'id': 'ally', 'hp_current': 100}]
    assert planned_area_targets({'name_en': 'Fireball'}, 'caster', 'enemy',
        hostiles, friends, positions, grid) == expected
