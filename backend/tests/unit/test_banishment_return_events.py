from copy import deepcopy
from types import SimpleNamespace

import pytest

from services.combat_banishment_return_event_service import ready_matches_return, return_event_id
from services.combat_banishment_service import LEDGER_KEY
from services.combat_ready_action_service import matching_ready_action_actor_ids_for_movement
from tests.unit.test_combat_banishment import battle, cast, end  # noqa: F401


@pytest.mark.parametrize('action', ['attack', 'spell', 'move'])
@pytest.mark.parametrize('match,near,expected', [
    ('any_movement', True, True), ('any_movement', False, True),
    ('enters_reach', True, True), ('enters_reach', False, False),
    ('leaves_reach', True, False), ('leaves_reach', False, False)])
def test_arrival_matches_fixed_ready_templates_without_an_old_board_square(action, match, near, expected):
    ready = {'action_type': action, 'trigger': 'target_moves', 'trigger_match': match, 'target_id': 'target'}
    assert ready_matches_return(ready, actor_id='actor', target_id='target',
        actor_position={'x': 5, 'y': 5}, position={'x': 6 if near else 9, 'y': 5}) is expected


@pytest.mark.parametrize('height,expected', [(0, False), (4.9, False), (5, True)])
def test_return_requires_the_same_elevation_as_the_prepared_square(height, expected):
    ready = {'action_type': 'spell', 'trigger': 'target_moves', 'trigger_match': 'enters_square',
        'target_id': 'target', 'trigger_square': {'x': 7, 'y': 5, 'z': 5}}
    assert ready_matches_return(ready, actor_id='actor', target_id='target',
        actor_position={'x': 5, 'y': 5}, position={'x': 7, 'y': 5, 'z': height}) is expected


@pytest.mark.parametrize('height,should_match', [(5, True), (10, False)])
def test_illusion_reach_measures_height_for_movement_and_arrival(height, should_match):
    ready = {'action_type': 'spell', 'trigger': 'target_moves', 'trigger_match': 'enters_reach',
        'target_id': 'target', 'ready_illusion_cast': {'id': 'held', 'dc': 15}}
    actor = {'x': 5, 'y': 5, 'z': 0}
    new = {'x': 6, 'y': 5, 'z': height}
    old = {'x': 7, 'y': 5, 'z': height}
    combat = SimpleNamespace(entity_positions={'actor': actor}, turn_states={'actor': {'ready_action': ready}})
    assert ready_matches_return(ready, actor_id='actor', target_id='target',
        actor_position=actor, position=new) is should_match
    assert bool(matching_ready_action_actor_ids_for_movement(combat, moving_id='target',
        old_pos=old, new_pos=new)) is should_match


@pytest.mark.parametrize('unavailable', ['spent', 'dead', 'incapacitated', 'blind', 'wall', 'plane', 'absent', 'hidden'])
async def test_return_captures_only_perceivable_eligible_ready_sources(battle, unavailable):
    _, _, combat, caster, target, _ = battle
    combat.turn_states = {'caster': {'ready_action': {'action_type': 'attack', 'trigger': 'target_moves',
        'target_id': 'target', 'trigger_match': 'any_movement'}}}
    await cast(battle)
    if unavailable == 'spent':
        combat.turn_states['caster']['reaction_used'] = True
    elif unavailable == 'dead':
        caster.hp_current = 0
    elif unavailable in {'incapacitated', 'blind'}:
        caster.conditions = ['incapacitated' if unavailable == 'incapacitated' else 'blinded']
    elif unavailable == 'hidden':
        target['conditions'] = [*target['conditions'], 'hidden']
    elif unavailable == 'wall':
        combat.entity_positions['caster'] = {'x': 3, 'y': 5}
        combat.grid_data['4_5'] = 'wall'
    elif unavailable == 'plane':
        caster.class_resources = {'current_plane': 'astral'}
    else:
        combat.entity_positions.pop('caster')
    await end(battle)
    event = combat.grid_data[LEDGER_KEY]['casts']['cast']['targets']['target']['return_event']
    assert not event['ready_candidates'] and event['status'] == 'complete'


async def test_new_cast_at_same_square_has_new_event_and_monotonic_sequence(battle):
    _, _, combat, caster, *_ = battle
    await cast(battle)
    await end(battle)
    first = deepcopy(combat.grid_data[LEDGER_KEY]['casts']['cast']['targets']['target']['return_event'])
    caster.concentration = 'Banishment'
    await cast(battle, cast_id='next')
    await end(battle)
    second = combat.grid_data[LEDGER_KEY]['casts']['next']['targets']['target']['return_event']
    assert first['position'] == second['position']
    assert first['id'] != second['id'] and second['sequence'] == first['sequence'] + 1


def test_event_identity_is_bound_to_unambiguous_combat_cast_and_target():
    baseline = return_event_id('combat', 'cast', 'target')
    assert baseline == return_event_id('combat', 'cast', 'target')
    assert len({baseline, return_event_id('combat2', 'cast', 'target'),
        return_event_id('combat', 'cast2', 'target'), return_event_id('combat', 'cast', 'target2')}) == 4
    assert return_event_id('a:b', 'c', 'd') != return_event_id('a', 'b:c', 'd')
