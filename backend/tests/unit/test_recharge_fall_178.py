"""Geometry and frozen choice checks for charged forced movement into mapped drops."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from services.combat_fall_move_service import PRIVATE, capture_fall
from services.combat_recharge_fall_service import (
    MARKER, PROGRESS, SOURCE, cancel_recharge_fall, plan_recharge_displacement,
    require_recharge_fall_concentration, save_recharge_fall_wait, validate_recharge_fall,
)
from services.combat_recharge_sequence_service import recharge_fingerprint, save_recharge_frame


def _combat(*, target_x=2, z=20):
    return SimpleNamespace(id='combat', turn_order=[{'character_id': 'monster'}], current_turn_index=0,
        round_number=3, turn_states={}, entity_positions={'monster': {'x': 1, 'y': 2},
            'target': {'x': target_x, 'y': 2, 'z': z}},
        grid_data={'width': 10, 'height': 6, '_authored_fall_cells': {
            '4_2': {'fall_from_z_ft': 20, 'landing_z_ft': 0, 'label': 'ledge'}}})


def _plan(combat, direction='push', *, success=False, protected=False):
    return plan_recharge_displacement(combat, actor_id='monster', target_id='target', target_name='Target',
        ability={f'{direction}_distance_ft': 20}, save_detail={'success': success}, protected=protected)


@pytest.mark.parametrize(('direction', 'start_x'), [('push', 2), ('pull', 6)])
def test_first_entered_drop_keeps_height_and_ends_remaining_route(direction, start_x):
    combat = _combat(target_x=start_x)
    movement = _plan(combat, direction)
    assert movement['from'] == {'x': start_x, 'y': 2, 'z': 20}
    assert movement['to'] == {'x': 4, 'y': 2, 'z': 20}
    assert movement['steps'] == 2 and movement['distance_ft'] == 10
    assert movement['requested_distance_ft'] == 20 and movement['blocked_reason'] == 'fall'
    assert combat.entity_positions['target'] == movement['from']


@pytest.mark.parametrize(('setup', 'reason'), [
    ('wall', 'obstacle'), ('occupant', 'occupied'), ('diagonal_gap', 'corner'),
])
def test_obstacles_stop_a_charge_before_it_can_start_falling(setup, reason):
    combat = _combat()
    if setup == 'wall':
        combat.grid_data['3_2'] = 'wall'
    elif setup == 'occupant':
        combat.entity_positions['occupant'] = {'x': 3, 'y': 2}
    else:
        combat.entity_positions['monster'] = {'x': 1, 'y': 1}
        combat.grid_data.update({'3_2': 'wall', '2_3': 'wall'})
    movement = _plan(combat)
    assert movement['applied'] is False
    assert movement['blocked_reason'] == reason
    assert movement['steps'] == 0 and movement['distance_ft'] == 0


@pytest.mark.parametrize(('z', 'protected'), [(5, False), (20, True)])
def test_wrong_height_or_active_feather_fall_does_not_start_another_drop(z, protected):
    combat = _combat(z=z)
    movement = _plan(combat, protected=protected)
    assert movement['to'] == {'x': 6, 'y': 2, 'z': z}
    assert movement['distance_ft'] == 20
    assert 'blocked_reason' not in movement
    assert _plan(combat, success=True)['reason'] == 'save_success'


def _waiting(*, concentration=False):
    combat = _combat(target_x=4)
    position = combat.entity_positions['target']
    fall = capture_fall(combat, target_id='target', position=position)
    if concentration:
        combat.entity_positions['target'] = {**position, 'z': 0}
    progress = {'fall_event': fall, 'stage': 'concentration' if concentration else 'fall',
        'movement': {'to': combat.entity_positions['target'], 'steps': 2, 'applied': True},
        'wait_id': 'choice'}
    event = {'target_id': 'target', 'result': {}, PROGRESS: progress}
    frame = {'id': 'recharge', 'version': 1, 'phase': 'aftermath', 'source_id': 'monster',
        'combat_id': combat.id, 'turn_token': '3:0:monster', 'target_index': 0, 'targets': [event]}
    frame['fingerprint'] = recharge_fingerprint(frame)
    save_recharge_frame(combat, frame)
    marker = {'id': 'recharge', 'index': 0, 'fall_id': fall['id']}
    pending = {'trigger': 'fall_damage', 'target_id': 'target', 'reactor_character_id': 'caster',
        'pending_reaction_id': 'choice', MARKER: marker, PRIVATE: {'event': deepcopy(fall)}}
    req = SimpleNamespace(reaction_type='feather_fall', pending_spell_id=None,
        pending_reaction_id='choice', character_id='caster', combat_id=combat.id, target_id='target')
    return combat, frame, event, pending, req


@pytest.mark.parametrize('tamper', ['different_target', 'different_parent', 'different_drop', 'moved'])
def test_fall_choice_rejects_changed_saved_facts(tamper):
    combat, _, _, pending, req = _waiting()
    validate_recharge_fall(combat, req, pending)
    if tamper == 'different_target':
        req.target_id = 'unrelated'
    elif tamper == 'different_parent':
        pending[MARKER]['index'] = 1
    elif tamper == 'different_drop':
        combat.grid_data['_authored_fall_cells']['4_2']['landing_z_ft'] = 5
    else:
        combat.entity_positions['target']['x'] = 5
    with pytest.raises(HTTPException) as error:
        validate_recharge_fall(combat, req, pending)
    assert error.value.status_code == 409


def test_paid_wait_uses_its_exact_identity_and_cancels_without_moving_again():
    combat, frame, event, pending, req = _waiting()
    save_recharge_fall_wait(combat, frame, event, 'paid-cast')
    validate_recharge_fall(combat, req, pending, wait_id='paid-cast')
    before = deepcopy(combat.entity_positions)
    assert not cancel_recharge_fall(combat, frame, event, wait_id='unrelated')
    assert cancel_recharge_fall(combat, frame, event, wait_id='paid-cast')
    assert combat.entity_positions == before
    assert event['result']['forced_movement']['fall']['cancelled'] is True
    assert not cancel_recharge_fall(combat, frame, event, wait_id='paid-cast')


def test_post_fall_concentration_binds_to_the_saved_landing():
    combat, _, _, pending, req = _waiting(concentration=True)
    continuation = {'source': SOURCE, MARKER: pending[MARKER], 'hazard_concentration': True,
        'completed_hazard': {'damage': 7}, 'position': {'x': 4, 'y': 2, 'z': 0}}
    character = SimpleNamespace(id='target')
    require_recharge_fall_concentration(combat, character, req, continuation)
    combat.entity_positions['target']['z'] = 20
    with pytest.raises(HTTPException) as error:
        require_recharge_fall_concentration(combat, character, req, continuation)
    assert error.value.status_code == 409
