"""Original battlefield placement keeps the measured height of its return origin."""
from copy import deepcopy

import pytest
from fastapi import HTTPException

from services.combat_banishment_service import LEDGER_KEY, nearest_return_position
from tests.unit.test_combat_banishment import battle, cast, end  # noqa: F401


@pytest.mark.parametrize(('occupied', 'expected'), [
    (False, {'x': 6, 'y': 5, 'z': 20}),
    (True, {'x': 6, 'y': 4, 'z': 20}),
])
async def test_combat_return_preserves_live_origin_height(battle, occupied, expected):
    _, _, combat, _, target, other = battle
    origin = {'x': 6, 'y': 5, 'z': 20}
    combat.entity_positions['target'] = dict(origin)
    await cast(battle)
    assert combat.grid_data[LEDGER_KEY]['casts']['cast']['targets']['target']['origin'] == origin
    assert 'target' not in combat.entity_positions

    if occupied:
        combat.entity_positions[other['id']] = {'x': 6, 'y': 5, 'z': 10}
        combat.grid_data['5_4'] = {'blocks_movement': True}
    await end(battle)
    record = combat.grid_data[LEDGER_KEY]['casts']['cast']['targets']['target']
    assert record['status'] == 'returned'
    assert record['origin'] == origin and record['returned_position'] == expected
    assert combat.entity_positions['target'] == expected
    assert target['hp_current'] == 30
    if occupied:
        assert combat.entity_positions[other['id']] == {'x': 6, 'y': 5, 'z': 10}


@pytest.mark.parametrize('origin', [{'x': 6, 'y': 5}, {'x': 6, 'y': 5, 'z': 0}, '6_5'])
def test_legacy_ground_origins_keep_planar_return_shape(origin):
    assert nearest_return_position(origin, {}, {}) == {'x': 6, 'y': 5}


@pytest.mark.parametrize('height', [True, -1, float('nan'), 10001, '20'])
async def test_invalid_captured_height_leaves_original_battle_untouched(battle, height):
    _, session, combat, caster, target, _ = battle
    combat.entity_positions['target']['z'] = height
    original = deepcopy((session.game_state, combat.entity_positions, caster.concentration, target))
    with pytest.raises(HTTPException) as exc:
        await cast(battle)
    assert exc.value.status_code == 409
    assert (session.game_state, combat.entity_positions, caster.concentration, target) == original
    assert LEDGER_KEY not in combat.grid_data
