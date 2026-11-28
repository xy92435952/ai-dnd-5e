"""Saved Ready movement keeps the same positions in every waiting response."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from services import combat_ai_move_continuation_service as ai_move
from services import enemy_ready_drag_feather_fall_service as ready


TRIGGERER = 'original-mover'
CARRIER = 'ready-carrier'
FRONT = 'front-passenger'
REAR = 'rear-passenger'
MOVING_STEP = {'from': {'x': 5, 'y': 6, 'z': 20}, 'to': {'x': 4, 'y': 6, 'z': 20},
    'path': [{'x': 4, 'y': 6}], 'distance_ft': 5, 'cost_ft': 5}
POSITIONS = {TRIGGERER: {'x': 4, 'y': 4, 'z': 20}, CARRIER: MOVING_STEP['to'],
    FRONT: {'x': 4, 'y': 7, 'z': 20}, REAR: {'x': 5, 'y': 5, 'z': 20}}


@pytest.fixture
def waiting_scene(monkeypatch):
    prompt = {'pending_reaction_id': 'counter-window', 'reactor_character_id': 'observer'}
    child = {'action_type': 'move', 'actor_id': CARRIER, 'target_id': TRIGGERER,
        'reaction_used': True, 'pending_movement': True, **MOVING_STEP}
    root = {'key': 'move:request', 'actor_id': TRIGGERER, 'payload': {}}
    release = {'key': 'reaction:release', 'actor_id': CARRIER,
        'payload': {'reaction_type': 'ready_move', 'character_id': CARRIER, 'target_id': TRIGGERER}}
    parent = {'origin': POSITIONS[TRIGGERER], 'ready_actions': [child]}
    frame = {'origin': POSITIONS[CARRIER], 'plan': {'to': MOVING_STEP['to']}, 'result': MOVING_STEP,
        'source': {'ready_move_origin': {'declaration': {'actor_id': CARRIER}, 'root': root,
            'release': release, 'root_cost': 1, 'root_movement_used': 1}}}
    response = {'entity_id': TRIGGERER, 'movement_cost': 1, 'movement_used': 1,
        'reaction_prompt': prompt, 'entity_positions': POSITIONS, 'ready_action_results': [child]}
    answers = {root['key']: deepcopy(response), release['key']: {
        'actor_id': CARRIER, 'reaction_prompt': deepcopy(prompt), 'entity_positions': deepcopy(POSITIONS),
        'movement_result': deepcopy(response),
    }}
    monkeypatch.setattr(ready, 'ready_parent_frame', lambda *args: parent)
    monkeypatch.setattr(ai_move, 'require_ai_move_fall_parent', lambda *args: None)
    monkeypatch.setattr(ready, '_declaration', lambda *args: {
        'target_id': TRIGGERER, 'move_to': {'x': 4, 'y': 6}})
    monkeypatch.setattr(ready, 'require_waiting_receipt', lambda session, window, key, *rest:
        SimpleNamespace(response=answers[key]))
    return frame, answers[root['key']], answers[release['key']]


def _validate(frame, grouped):
    events = [{'target_id': identity, 'position': POSITIONS[identity]} for identity in (FRONT, REAR)]
    snapshot = {'version': 2 if grouped else 1, 'event': events[0]}
    if grouped:
        snapshot['events'] = events
    window = SimpleNamespace(reaction_id='counter-window', reactor_id='observer',
        cast_state={'movement_request_id': 'release', 'fall_snapshot': snapshot})
    return ready.require_ready_move_origins(None, None, window, CARRIER, frame)


@pytest.mark.parametrize('grouped', [False, True], ids=['single', 'group'])
def test_every_waiting_ready_response_can_describe_the_saved_fall(waiting_scene, grouped):
    frame, root, _ = waiting_scene
    assert _validate(frame, grouped) == root


@pytest.mark.parametrize(('view', 'identity', 'grouped'), [
    ('root', REAR, True), ('release', REAR, True), ('nested', REAR, True),
    ('release', FRONT, False), ('nested', FRONT, False),
], ids=['group-root', 'group-release', 'group-nested', 'single-release', 'single-nested'])
def test_an_incomplete_saved_position_does_not_describe_the_same_ready_move(
        waiting_scene, view, identity, grouped):
    frame, root, release = waiting_scene
    saved_view = {'root': root, 'release': release, 'nested': release['movement_result']}[view]
    saved_view['entity_positions'].pop(identity)
    with pytest.raises(HTTPException) as raised:
        _validate(frame, grouped)
    assert raised.value.status_code == 409
