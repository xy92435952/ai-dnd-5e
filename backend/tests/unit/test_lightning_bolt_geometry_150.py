"""Checks for the centre-sampled Lightning Bolt line."""
import pytest
from fastapi import HTTPException

from services.combat_lightning_bolt_geometry import lightning_bolt_cells, lightning_bolt_member
from services.combat_lightning_bolt_target_service import lightning_bolt_direction, validate_lightning_bolt_aim
from services.combat_spell_target_service import parse_spell_range_tiles
from services.spell_service import SPELL_REGISTRY


def point(x, y):
    return {'x': x, 'y': y}


def test_catalog_line_length_uses_five_foot_tiles():
    spell = next(spell for spell in SPELL_REGISTRY.values() if spell['name_en'] == 'Lightning Bolt')
    assert parse_spell_range_tiles(spell['range']) * 5 == 100


@pytest.mark.parametrize('direction,inside,outside,side', [
    (point(1, 0), point(20, 0), point(21, 0), point(10, 1)),
    (point(-1, 0), point(-20, 0), point(-21, 0), point(-10, -1)),
    (point(0, 1), point(0, 20), point(0, 21), point(-1, 10)),
    (point(0, -1), point(0, -20), point(0, -21), point(1, -10)),
    (point(1, 1), point(14, 14), point(15, 15), point(10, 11)),
    (point(-1, 1), point(-14, 14), point(-15, 15), point(-10, 11)),
    (point(1, -1), point(14, -14), point(15, -15), point(10, -11)),
    (point(-1, -1), point(-14, -14), point(-15, -15), point(-10, -11)),
])
def test_line_has_five_foot_width_and_euclidean_length(direction, inside, outside, side):
    origin = point(0, 0)
    assert lightning_bolt_member(origin, direction, inside)
    assert not lightning_bolt_member(origin, direction, outside)
    assert not lightning_bolt_member(origin, direction, side)
    assert not lightning_bolt_member(origin, direction, point(-direction['x'], -direction['y']))


def test_line_with_no_cover_stops_at_board_edge():
    assert lightning_bolt_cells(point(16, 5), point(1, 0), {}) == {(17, 5), (18, 5), (19, 5)}


def test_only_explicit_inclusion_hits_the_origin_cell():
    assert (3, 4) not in lightning_bolt_cells(point(3, 4), point(0, 1), {})
    assert (3, 4) in lightning_bolt_cells(point(3, 4), point(0, 1), {}, include_origin=True)


@pytest.mark.parametrize('terrain', ['wall', {'terrain': 'opaque'}, 'total_cover'])
def test_first_solid_blocks_every_cell_behind_it(terrain):
    grid = {'4_5': 'half_cover', '5_5': 'three_quarters_cover', '6_5': terrain}
    assert lightning_bolt_cells(point(3, 5), point(1, 0), grid) == {(4, 5), (5, 5)}


def test_diagonal_can_pass_a_single_corner_but_not_two_solid_sides():
    origin, direction = point(3, 3), point(1, 1)
    assert (4, 4) in lightning_bolt_cells(origin, direction, {'4_3': 'wall'})
    assert not lightning_bolt_cells(origin, direction, {'4_3': 'wall', '3_4': 'total_cover'})


def test_direction_uses_aim_only_to_determine_heading():
    origin = point(4, 4)
    assert lightning_bolt_direction(None, origin=origin, center='5_4') == point(1, 0)
    assert lightning_bolt_direction(None, origin=origin, center='14_4') == point(1, 0)
    assert lightning_bolt_direction('-1_0') == point(-1, 0)
    with pytest.raises(HTTPException, match='有效朝向'):
        lightning_bolt_direction(None, origin=origin, center='4_4')


@pytest.mark.parametrize('invalid', [
    {'area_include_origin': None}, {'aoe_direction': '2_0'}, {'aoe_direction': None},
])
def test_paid_ready_cannot_guess_missing_origin_or_direction(invalid):
    ready = {'aoe_direction': '1_0', 'area_include_origin': False}
    validate_lightning_bolt_aim(ready)
    with pytest.raises(HTTPException) as error:
        validate_lightning_bolt_aim({**ready, **invalid})
    assert error.value.status_code == 409


def test_ai_turn_uses_the_same_line_and_excludes_its_friends():
    from services.combat_ai_area_targets import planned_area_targets

    spell = {'name_en': 'Lightning Bolt'}
    positions = {'caster': point(2, 5), 'near': point(5, 5),
        'aim': point(8, 5), 'ally': point(9, 5)}
    hostiles = [{'id': identity, 'hp_current': 100} for identity in ('near', 'aim')]
    friends = [{'id': identity, 'hp_current': 100} for identity in ('caster', 'ally')]
    assert planned_area_targets(spell, 'caster', 'aim', hostiles, friends, positions, {}) == []
    assert planned_area_targets(spell, 'caster', 'aim', hostiles, friends, positions,
        {'7_5': 'wall'}) == ['near']
