"""Horizontal forced movement must preserve known height without upgrading XY saves."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from services.combat_area_push_service import plan_area_push
from services.combat_pushing_service import plan_push


@pytest.mark.parametrize('family', ['weapon', 'area'])
@pytest.mark.parametrize('height', [None, 0, 70.5])
def test_push_route_preserves_original_target_height_and_old_xy_shape(family, height):
    origin = {'x': 6, 'y': 5, **({'z': height} if height is not None else {})}
    combat = SimpleNamespace(grid_data={}, entity_positions={
        'source': {'x': 5, 'y': 5, 'z': 130}, 'target': deepcopy(origin)})
    before = deepcopy(combat.entity_positions)
    if family == 'weapon':
        result = plan_push(combat, source_id='source', target_id='target', distance_ft=10)
    else:
        # The saved event, not a later live target/caster height, owns this route.
        combat.entity_positions['target'] = {**origin, 'z': 999}
        before = deepcopy(combat.entity_positions)
        result = plan_area_push(combat, source_position={'x': 5, 'y': 5, 'z': 130},
            target_id='target', target_origin=origin)
    expected = [{**origin, 'x': x} for x in (7, 8)]
    assert result['path'] == expected
    assert result['from'] == origin and result['to'] == expected[-1]
    assert result['distance_ft'] == 10 and result['blocked_by'] is None
    assert combat.entity_positions == before


@pytest.mark.parametrize('family', ['weapon', 'area'])
async def test_saved_height_route_still_stops_at_new_xy_occupant(family):
    """A later occupant must still stop an old route under the existing 2D policy."""
    from models import CombatState, Session
    from services.combat_area_push_service import advance_area_pushes
    from services.combat_pushing_service import advance_pushing
    origin = {'x': 6, 'y': 5, 'z': 70}
    source = {'x': 5, 'y': 5, 'z': 70}
    combat = CombatState(id='push168', session_id='session168', round_number=1,
        current_turn_index=0, turn_order=[{'character_id': 'source'}], turn_states={},
        entity_positions={'source': source, 'target': origin}, grid_data={})
    target = {'id': 'target', 'name': 'Saved target', 'hp_current': 100,
        'derived': {'hp_max': 100}, 'conditions': [], 'condition_durations': {}}
    session = Session(id='session168', game_state={'enemies': [target]})
    route = plan_push(combat, source_id='source', target_id='target', distance_ft=10)
    result = {'path': [], 'distance_ft': 0, 'hazards': [],
        'ready_action_results': [], 'target_results': []}
    progress = {'cursor': 0, 'phase': 'enter', 'position': deepcopy(origin), 'result': result}
    # Saved routing predates this newly occupied square. Its absent z must not
    # bypass the existing planar occupancy contract when the mover has height.
    combat.entity_positions = {**combat.entity_positions, 'later': {'x': 7, 'y': 5}}
    if family == 'weapon':
        progress['plan'] = route
        await advance_pushing(None, session=session, combat=combat, enemies=[target],
            pending={'target_id': 'target', 'pending_attack_id': 'attack168',
                     'maneuver': {'source_id': 'source'}}, target_state=None, progress=progress)
    else:
        progress['route'] = route
        pending = {'area_plan': {'version': 3, 'kind': 'thunderwave', 'center': source,
            'direction': {'x': 1, 'y': 0}, 'face_offset_ft': 0, 'include_origin': False,
            'creature_ids': ['target'], 'inorganic_ids': [], 'objects': [],
            'push_origins': {'target': origin}}, 'area_sequence': {
                'event_id': 'area168', 'phase': 'displacements', 'targets': ['target'],
                'checkpoints': {'target': {'save_result': {'success': False},
                    'application': {'target_state': {'target_id': 'target'}}}},
                'push_state': {'version': 1, 'family': 'area', 'caster_id': 'source',
                    'targets': ['target'], 'index': 0, 'object_index': 0,
                    'progress': {'target': progress}}}}
        await advance_area_pushes(None, session=session, combat=combat,
            caster={'id': 'source'}, pending=pending, cast_state={'origin': {}})
    assert result['blocked_by'] == 'occupied' and result['distance_ft'] == 0
    assert not result['path'] and combat.entity_positions['target'] == origin
    assert target['hp_current'] == 100
