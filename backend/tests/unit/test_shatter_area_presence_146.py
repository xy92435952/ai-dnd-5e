"""A live bound object with lost geometry must not silently escape an area."""
from copy import deepcopy

import pytest
from fastapi import HTTPException

from services.combat_area_object_service import collect_bound_area_objects
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.unit.test_shatter_objects_146 import battle


@pytest.mark.parametrize('change', ['revision', 'position'])
def test_live_bound_object_with_unknown_current_geometry_blocks_new_area(change):
    session, combat, _ = battle(visibility='dm')
    if change == 'revision':
        state = read_gameplay_state(session)
        state.world.entities['crate'].object_combat.geometry_revision += 1
        write_gameplay_state(session, state)
    else:
        combat.grid_data['_object_bindings']['positions'].pop('crate')
    before = deepcopy(session.game_state)
    with pytest.raises(HTTPException) as error:
        collect_bound_area_objects(session, combat)
    assert error.value.status_code == 400
    assert 'crate' not in error.value.detail and 'Crate' not in error.value.detail
    assert session.game_state == before
