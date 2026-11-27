from types import SimpleNamespace

import pytest

from services import combat_forced_fall_group_service as groups
from services.combat_boss_fall_service import _parent


def point(x, y, z=20):
    return dict(x=x, y=y, z=z)


def setup(positions, drop_cells):
    combat = SimpleNamespace(entity_positions=positions, grid_data={'_authored_fall_cells': {
        f'{x}_{y}': {'fall_from_z_ft': 20, 'landing_z_ft': 0, 'label': 'drop'} for x, y in drop_cells}})
    frame = {'source_id': 'boss', 'target_index': 0, 'targets': [
        {'target_id': name, 'result': {'target_name': name}, 'save_result': {'success': False}}
        for name in ('first', 'intervening', 'later')]}
    return combat, frame


@pytest.fixture(autouse=True)
def present_actors(monkeypatch):
    async def load(db, session, actor_id):
        return {'id': actor_id, 'conditions': []}
    monkeypatch.setattr(groups, 'load_movement_actor', load)
    monkeypatch.setattr(groups, 'is_falling_under_protection', lambda *_: False)


@pytest.mark.asyncio
async def test_prior_nonfall_occupies_candidate_route():
    combat, frame = setup({'boss': point(5, 5), 'first': point(2, 5),
        'intervening': point(5, 2, 0), 'later': point(6, 3)}, [(3, 5), (5, 4)])
    assert not await groups.preview_group(None, None, combat, frame, _parent, direction='pull', steps=2)
    assert combat.entity_positions['intervening'] == point(5, 2, 0)


@pytest.mark.asyncio
async def test_prior_nonfall_vacates_candidate_route_in_action_order():
    combat, frame = setup({'boss': point(5, 5), 'first': point(6, 2),
        'intervening': point(7, 5, 0), 'later': point(6, 5)}, [(8, 0), (8, 5)])
    plans = await groups.preview_group(None, None, combat, frame, _parent, direction='push', steps=2)
    assert [(i, move['to'], move.get('blocked_reason')) for i, move in plans] == [
        (0, point(8, 0), 'fall'), (1, point(9, 5, 0), None), (2, point(8, 5), 'fall')]
    assert combat.entity_positions['intervening'] == point(7, 5, 0)
