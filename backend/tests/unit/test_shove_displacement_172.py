from types import SimpleNamespace

import pytest

from services.combat_grapple_service import _push_target_away


@pytest.mark.parametrize('height', [None, 0, 20])
def test_shove_reports_only_its_actual_entered_cell_at_the_original_height(height):
    origin = {'x': 6, 'y': 5, **({'z': height} if height is not None else {})}
    destination = {**origin, 'x': 7}
    combat = SimpleNamespace(grid_data={}, entity_positions={'actor': {'x': 5, 'y': 5}, 'target': origin})
    marked = []

    moved = _push_target_away(combat=combat, player_id='actor', target_id='target',
        flag_modified_func=lambda _combat, field: marked.append(field))

    assert moved == (origin, destination)
    assert combat.entity_positions['target'] == destination and marked == ['entity_positions']


@pytest.mark.parametrize('block', ['wall', 'cover', 'occupied', 'boundary', 'same_cell', 'sealed_corner'])
def test_shove_does_not_report_an_entered_cell_when_the_push_is_blocked(block):
    actor, target = {'x': 5, 'y': 5, 'z': 20}, {'x': 6, 'y': 5, 'z': 20}
    grid, other = {}, {}
    if block in {'wall', 'cover'}:
        grid['7_5'] = 'wall' if block == 'wall' else 'total_cover'
    elif block == 'occupied':
        other['blocker'] = {'x': 7, 'y': 5}
    elif block == 'boundary':
        actor, target = {**actor, 'x': 18, 'y': 4}, {**target, 'x': 19}
    elif block == 'same_cell':
        target = dict(actor)
    else:
        target['y'] = 6
        grid.update({'7_6': 'wall', '6_7': 'wall'})
    positions = {'actor': actor, 'target': target, **other}
    combat = SimpleNamespace(grid_data=grid, entity_positions=positions)
    marked = []

    moved = _push_target_away(combat=combat, player_id='actor', target_id='target',
        flag_modified_func=lambda _combat, field: marked.append(field))

    assert moved is None and combat.entity_positions == positions and marked == []
