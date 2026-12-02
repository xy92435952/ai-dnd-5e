"""Boss fall geometry and original window binding."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from models import CombatState
from services.combat_boss_fall_service import (
    MARKER, PROGRESS, SOURCE, advance_boss_displacement, cancel_boss_fall,
    require_boss_fall_concentration, save_boss_fall_wait, validate_boss_fall,
)
from services.combat_boss_save_damage_service import _fingerprint, save_boss_frame
from services.combat_death_save_service import turn_token
from services.combat_fall_move_service import PRIVATE, capture_fall


def _scene(*, kind='legendary', x=2, z=20):
    # A lair source need not take turns; its actual mapped position is sufficient.
    combat = CombatState(id='combat', turn_order=[{'character_id': 'turn-owner'}],
        current_turn_index=0, round_number=3, turn_states={},
        entity_positions={'boss': {'x': 1, 'y': 2, 'z': 20}, 'target': {'x': x, 'y': 2, 'z': z}},
        grid_data={'width': 10, 'height': 6, '_authored_fall_cells': {
            '4_2': {'fall_from_z_ft': 20, 'landing_z_ft': 0, 'label': 'ledge'},
        }})
    event = {'target_id': 'target', 'target_type': 'character', 'target_snapshot': {'name': 'Target'},
        'damage_type': 'bludgeoning', 'damage': 6, 'save_result': {'success': False},
        'result': {'target_name': 'Target'}}
    frame = {'id': 'boss-window-paid', 'version': 1, 'kind': kind, 'combat_id': combat.id,
        'turn_token': turn_token(combat), 'source_id': 'boss', 'source': {'id': 'boss'},
        'request': {'window_id': 'origin'}, 'spent': {'cost': 1}, 'damage_roll': {'total': 6},
        'base_damage': 6, 'ability': {'name': 'Shockwave'}, 'damage_dice': '1d6',
        'damage_type': 'bludgeoning', 'half_on_save': False, 'phase': 'aftermath',
        'target_index': 0, 'targets': [event]}
    frame['fingerprint'] = _fingerprint(frame)
    save_boss_frame(combat, frame)
    return combat, frame, event


@pytest.mark.parametrize(('kind', 'direction', 'origin'), [('legendary', 'push', 2), ('lair', 'pull', 6)])
async def test_boss_enters_first_trusted_drop_at_current_height(monkeypatch, kind, direction, origin):
    from services import combat_forced_fall_service as shared

    combat, frame, event = _scene(kind=kind, x=origin)

    async def keep_grapples(*args):
        return None

    async def offer(db, session, combat, fall, target, *, parent, declined, events):
        assert not declined and events is None
        assert combat.entity_positions['target'] == {'x': 4, 'y': 2, 'z': 20}
        assert parent[MARKER] == {'id': frame['id'], 'index': 0, 'fall_id': fall['id']}
        return {'pending_reaction_id': 'choice'}

    monkeypatch.setattr(shared, '_release_grapples', keep_grapples)
    monkeypatch.setattr(shared, 'offer_fall_reaction', offer)
    movement, prompt = await advance_boss_displacement(None, SimpleNamespace(game_state={}), combat,
        frame, event, SimpleNamespace(id='target'), direction=direction, steps=4)
    assert movement['from'] == {'x': origin, 'y': 2, 'z': 20}
    assert movement['to'] == {'x': 4, 'y': 2, 'z': 20}
    assert movement['type'] == direction and movement['blocked_reason'] == 'fall'
    assert movement['distance_ft'] == 10 and movement['requested_distance_ft'] == 20
    assert prompt['pending_reaction_id'] == event[PROGRESS]['wait_id'] == 'choice'
    assert event['result']['forced_movement'] == movement


@pytest.mark.parametrize('cell', [
    'wall', {'terrain': 'total_cover'}, {'type': 'blocked'}, {'terrain': 'impassable'},
    {'terrain': 'wall', 'hazard': True},
])
async def test_old_boss_blocking_reason_is_preserved(cell):
    combat, frame, event = _scene()
    combat.grid_data['3_2'] = cell
    movement, prompt = await advance_boss_displacement(None, SimpleNamespace(game_state={}), combat,
        frame, event, SimpleNamespace(id='target'), direction='push', steps=4)
    assert movement['blocked_reason'] == 'blocked_terrain'
    assert not movement['applied'] and not prompt
    assert combat.entity_positions['target'] == {'x': 2, 'y': 2, 'z': 20}


async def test_save_success_preserves_boss_no_move_result_shape():
    combat, frame, event = _scene()
    event['save_result']['success'] = True
    movement, prompt = await advance_boss_displacement(None, SimpleNamespace(game_state={}), combat,
        frame, event, SimpleNamespace(id='target'), direction='push', steps=2)
    assert movement == {'type': 'push', 'applied': False, 'reason': 'save_success',
        'target_id': 'target', 'target_name': 'Target', 'distance_ft': 10, 'steps': 0}
    assert not prompt


def _waiting(*, landing=False):
    combat, frame, event = _scene(x=4)
    fall = capture_fall(combat, target_id='target', position=combat.entity_positions['target'])
    if landing:
        combat.entity_positions['target'] = {**fall['position'], 'z': 0}
    event[PROGRESS] = {'fall_event': fall, 'wait_id': 'choice',
        'stage': 'concentration' if landing else 'fall',
        'movement': {'to': deepcopy(combat.entity_positions['target'])}}
    marker = {'id': frame['id'], 'index': frame['target_index'], 'fall_id': fall['id']}
    pending = {MARKER: marker, PRIVATE: {'event': deepcopy(fall)}, 'trigger': 'fall_damage',
        'pending_reaction_id': 'choice', 'target_id': 'target', 'reactor_character_id': 'caster'}
    request = SimpleNamespace(character_id='caster', target_id='target', combat_id=combat.id,
        pending_reaction_id='choice', pending_spell_id=None, reaction_type='feather_fall')
    return combat, frame, event, pending, request


@pytest.mark.parametrize('changed', ['window', 'fall', 'choice', 'height', 'target'])
def test_boss_choice_requires_current_original_facts(changed):
    combat, frame, event, pending, request = _waiting()
    assert validate_boss_fall(combat, request, pending)[1:] == (frame, event)
    if changed == 'window':
        pending[MARKER]['id'] = 'other-boss'
    elif changed == 'fall':
        combat.grid_data['_authored_fall_cells']['4_2']['landing_z_ft'] = 5
    elif changed == 'choice':
        request.pending_reaction_id = 'different-choice'
    elif changed == 'height':
        combat.entity_positions['target']['z'] = 0
    else:
        request.target_id = 'other-target'
    with pytest.raises(HTTPException) as error:
        validate_boss_fall(combat, request, pending)
    assert error.value.status_code == 409


def test_only_matching_paid_wait_can_be_cancelled():
    combat, frame, event, pending, request = _waiting()
    save_boss_fall_wait(combat, frame, event, 'paid-cast')
    validate_boss_fall(combat, request, pending, wait_id='paid-cast')
    assert not cancel_boss_fall(combat, frame, event, wait_id='other-cast')
    assert cancel_boss_fall(combat, frame, event, wait_id='paid-cast')
    assert event['result']['forced_movement']['fall']['cancelled']
    assert combat.entity_positions['target']['z'] == 20


def test_boss_fall_concentration_requires_current_landing():
    combat, frame, event, pending, request = _waiting(landing=True)
    character = SimpleNamespace(id='target')
    continuation = {MARKER: pending[MARKER], 'source': SOURCE, 'hazard_concentration': True,
        'position': deepcopy(combat.entity_positions['target']), 'completed_hazard': {'damage': 7}}
    assert require_boss_fall_concentration(combat, character, request, continuation)[1:] == (frame, event)
    combat.entity_positions['target'] = {'x': 4, 'y': 2, 'z': 20}
    with pytest.raises(HTTPException) as error:
        require_boss_fall_concentration(combat, character, request, continuation)
    assert error.value.status_code == 409
