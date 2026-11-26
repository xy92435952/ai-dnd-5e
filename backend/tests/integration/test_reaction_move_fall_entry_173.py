"""The reaction executor uses each reached position for its entry triggers."""
from copy import deepcopy

import pytest

from services.combat_reaction_movement_service import execute_reaction_movement
from tests.integration.test_reaction_movement import enemy_battle, line, setup  # noqa: F401

pytestmark = pytest.mark.integration


async def test_reaction_movement_at_explicit_height_pays_each_reached_step(db_session, enemy_battle):
    session, actor, enemy_id, combat = await setup(db_session, enemy_battle)
    combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 6, 'y': 5, 'z': 20}}
    await db_session.commit()
    before = deepcopy(combat.turn_states[actor.id])

    movement = await execute_reaction_movement(db_session, session=session, combat=combat,
        actor=actor, path=line(7, 8), protected_target_id=enemy_id)

    assert movement['path'] == line(7, 8)
    assert movement['from'] == {'x': 6, 'y': 5, 'z': 20}
    assert movement['to'] == combat.entity_positions[actor.id] == {'x': 8, 'y': 5, 'z': 20}
    assert movement['cost_ft'] == movement['distance_ft'] == 10
    assert movement['stop_reason'] is None
    assert combat.turn_states[actor.id] == {**before, 'reaction_used': True}


async def test_both_entered_drops_resolve_before_reaction_route_stops(db_session, enemy_battle, combat_server_dice):
    session, actor, dragged_id, combat = await setup(db_session, enemy_battle, speed=40)
    game = deepcopy(session.game_state)
    game['enemies'][0].update(conditions=['grappled'], condition_durations={'grappled': {'source_id': actor.id}})
    session.game_state = game
    combat.entity_positions = {actor.id: {'x': 6, 'y': 5, 'z': 20}, dragged_id: {'x': 6, 'y': 6, 'z': 10}}
    combat.grid_data = {'_authored_fall_cells': {
        '7_5': {'fall_from_z_ft': 20, 'landing_z_ft': 0, 'label': 'High edge'},
        '7_6': {'fall_from_z_ft': 10, 'landing_z_ft': 0, 'label': 'Low edge'},
    }}
    await db_session.commit()
    combat_server_dice(damage=[3, 4, 5])

    movement = await execute_reaction_movement(db_session, session=session, combat=combat,
        actor=actor, path=line(7, 8), protected_target_id=dragged_id, source={'kind': 'maneuver'})

    assert movement['path'] == line(7)
    assert movement['stop_reason'] == 'fall' and movement['cost_ft'] == 5
    assert movement['to'] == combat.entity_positions[actor.id] == {'x': 7, 'y': 5, 'z': 0}
    assert combat.entity_positions[dragged_id] == {'x': 7, 'y': 6, 'z': 0}
    assert [(row['target_id'], row['trigger'], row['final_damage']) for row in movement['hazards']] == [
        (actor.id, 'fall_damage', 7), (dragged_id, 'fall_damage', 5),
    ]
