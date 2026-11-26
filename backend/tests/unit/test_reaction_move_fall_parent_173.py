from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from api.combat.schemas import ReactionRequest
from services import combat_reaction_move_fall_service as falls
from services.combat_movement_frame_service import movement_frame, save_movement_frame
from services.combat_turn_state_service import get_turn_state, save_turn_state
from tests.unit.test_combat_fall_primitives_171 import authored_battle


@pytest.fixture
def passenger_drop():
    session, combat, caster, target = authored_battle()
    mover = 'paid-mover'
    origin = {'x': 1, 'y': 1, 'z': 20}
    combat.entity_positions[mover] = origin
    combat.entity_positions[caster.id] = {'x': 1, 'y': 2, 'z': 20}
    event = falls.capture_fall(combat, target_id=target.id, position=combat.entity_positions[target.id])
    public = {'trigger': falls.TRIGGER, 'reaction_move_fall': True, 'combat_id': combat.id,
        'pending_reaction_id': 'fall-choice', 'reactor_character_id': caster.id, 'target_id': target.id,
        'movement_owner_id': mover, 'movement_depth': 1}
    private = {**public, falls.PRIVATE: {'event': event, 'declined': []}}
    triggers = [{'target_id': mover, 'from': {'x': 0, 'y': 1, 'z': 20}, 'to': origin},
        {'target_id': target.id, 'from': {'x': 1, 'y': 1, 'z': 20}, 'to': event['position']}]
    frame = {'kind': 'reaction', 'depth': 1, 'phase': 'hazard', 'origin': origin, 'cursor': 0,
        'source': {'kind': 'ready', 'depth': 1}, 'plan': {'path': [{'x': 1, 'y': 1}]},
        'turn_token': event['turn_token'], 'step': {'triggers': triggers, 'fall_stops_route': True},
        'ready_trigger_index': 1, 'ready_triggers': deepcopy(triggers), 'fall_wait': 'fall-choice',
        'fall_event': event, 'result': {'to': origin, 'path': [{'x': 1, 'y': 1}], 'cost_ft': 10, 'hazards': []}}
    save_movement_frame(combat, mover, frame)
    save_turn_state(combat, caster.id, {**get_turn_state(combat, caster.id), 'pending_attack_reaction': private})
    return session, combat, caster, target, mover, event, private


def test_reaction_move_binds_the_actual_passenger_to_the_paid_depth(passenger_drop):
    _, combat, caster, target, mover, event, prompt = passenger_drop
    actual, frame = falls.require_reaction_move_fall(combat, prompt)
    assert actual == event and actual['target_id'] == target.id and target.id not in {mover, caster.id}
    assert frame['result']['cost_ft'] == 10 and frame['ready_trigger_index'] == 1
    frame['fall_wait'] = 'paid-feather-fall'
    save_movement_frame(combat, mover, frame)
    with pytest.raises(HTTPException, match=falls.STALE_FALL):
        falls.require_reaction_move_fall(combat, prompt)
    assert falls.require_reaction_move_fall(combat, prompt, wait_id='paid-feather-fall')[0] == event


@pytest.mark.parametrize('change', ('wrong_depth', 'wrong_owner', 'wrong_event', 'wrong_participant',
    'passenger_displaced', 'owner_displaced', 'changed_author_cell', 'changed_turn'))
def test_reaction_move_rejects_stale_or_misbound_entries(passenger_drop, change):
    _, combat, _, target, mover, _, prompt = passenger_drop
    if change == 'wrong_depth':
        prompt['movement_depth'] = 0
    elif change == 'wrong_owner':
        prompt['movement_owner_id'] = target.id
    elif change == 'wrong_event':
        prompt[falls.PRIVATE]['event']['id'] = 'another-fall'
    elif change == 'wrong_participant':
        frame = movement_frame(combat, mover, 1)
        frame['ready_trigger_index'] = 0
        save_movement_frame(combat, mover, frame)
    elif change == 'passenger_displaced':
        combat.entity_positions[target.id]['z'] = 0
    elif change == 'owner_displaced':
        combat.entity_positions[mover]['z'] = 0
    elif change == 'changed_author_cell':
        combat.grid_data['_authored_fall_cells']['2_1']['landing_z_ft'] = 10
    else:
        combat.round_number += 1
    with pytest.raises(HTTPException, match=falls.STALE_FALL) as caught:
        falls.require_reaction_move_fall(combat, prompt)
    assert caught.value.status_code == 409


async def test_passenger_lands_once_and_concentration_continues_the_same_paid_step(passenger_drop, monkeypatch):
    from services import combat_hazard_concentration_service, combat_hazard_service

    session, combat, caster, target, mover, event, pending = passenger_drop
    prior_origin = deepcopy(combat.entity_positions[mover])
    save = {'d20': 3, 'total': 3, 'dc': 10, 'success': False}

    async def concentration(character, damage, session_id, *, continuation, **_):
        assert character is target and damage == 7 and session_id == session.id
        assert continuation['position'] == {'x': 2, 'y': 1, 'z': 0}
        assert continuation['event_id'] == event['id'] and continuation['participant_index'] == 1
        prompt = {'trigger': 'failed_saving_throw', 'pending_reaction_id': 'post-fall-con',
            'reactor_character_id': target.id, 'target_id': target.id,
            'continuation': {**continuation, 'kind': 'concentration', 'turn_token': event['turn_token']}}
        save_turn_state(combat, target.id, {**get_turn_state(combat, target.id), 'pending_indomitable': prompt})

    dice = Mock(return_value={'total': 7, 'rolls': [3, 4]})
    monkeypatch.setattr(falls, '_target', AsyncMock(return_value=target))
    monkeypatch.setattr(falls, 'offer_fall_reaction', AsyncMock(return_value=None))
    monkeypatch.setattr(combat_hazard_service, 'roll_dice', dice)
    monkeypatch.setattr(combat_hazard_concentration_service, 'do_concentration_check', concentration)
    req = ReactionRequest(character_id=caster.id, reaction_type='decline', combat_id=combat.id,
        target_id=target.id, pending_reaction_id='fall-choice')

    response = await falls.resolve_reaction_move_fall(None, session=session, combat=combat, req=req, pending=pending, caster=caster)
    assert response['reaction_prompt']['movement_owner_id'] == mover and 'continuation' not in response['reaction_prompt']
    assert response['pending_save'] and not response['pending_damage']
    assert target.hp_current == 23 and 'prone' in target.conditions and caster.spell_slots == {'1st': 2}
    landing = {'x': 2, 'y': 1, 'z': 0}
    assert combat.entity_positions[target.id] == landing and combat.entity_positions[mover] == prior_origin
    frame = movement_frame(combat, mover, 1)
    assert frame['fall_event'] == event and frame['step']['triggers'][1]['to'] == landing
    assert frame['ready_triggers'][1]['to'] == landing and frame['result']['hazards'] == []

    continuation = get_turn_state(combat, target.id)['pending_indomitable']['continuation']
    assert falls.require_reaction_move_fall_hazard(combat, continuation) == frame
    con_req = ReactionRequest(character_id=target.id, reaction_type='decline', combat_id=combat.id,
        target_id=target.id, pending_reaction_id='post-fall-con')
    continued = await falls.resume_reaction_move_fall_hazard(None, session=session, combat=combat, character=target,
        req=con_req, continuation=continuation, save=save)
    assert not continued['pending_save'] and continued['reaction_effect']['hazard']['trigger'] == falls.TRIGGER
    frame = movement_frame(combat, mover, 1)
    assert 'fall_wait' not in frame and 'fall_event' not in frame
    assert frame['result']['hazards'] == [continued['reaction_effect']['hazard']]
    assert frame['result']['path'] == [{'x': 1, 'y': 1}] and frame['result']['cost_ft'] == 10
    assert frame['origin'] == prior_origin and target.hp_current == 23
    dice.assert_called_once_with('2d6')

    with pytest.raises(HTTPException, match=falls.STALE_FALL):
        falls.require_reaction_move_fall_hazard(combat, continuation)


@pytest.mark.parametrize('outcome, hp, height, landed', [('resolved', 30, 20, False), ('countered', 23, 0, True)])
async def test_paid_feather_fall_uses_the_saved_passenger_and_one_original_payment(
        passenger_drop, monkeypatch, outcome, hp, height, landed):
    from services import combat_hazard_service, reaction_move_feather_fall_counterspell_service as counter
    from services import spell_component_service
    from services.instant_counterspell_service import windows

    session, combat, caster, target, mover, event, pending = passenger_drop
    dice = Mock(return_value={'total': 7, 'rolls': [3, 4]})
    monkeypatch.setattr(falls, '_target', AsyncMock(return_value=target))
    monkeypatch.setattr(falls, 'offer_fall_reaction', AsyncMock(return_value=None))
    monkeypatch.setattr(combat_hazard_service, 'roll_dice', dice)
    monkeypatch.setattr(spell_component_service, 'session_component_others', AsyncMock(return_value=[]))

    async def settle(_db, _session, _combat, window):
        assert window.cast_state['fall_snapshot']['event'] == event
        assert target.hp_current == 30 and combat.entity_positions[target.id]['z'] == 20
        assert caster.spell_slots == {'1st': 1}
        window.outcome = outcome

    monkeypatch.setattr(counter, 'advance', settle)
    db = SimpleNamespace(add=Mock())
    req = ReactionRequest(character_id=caster.id, reaction_type='feather_fall', combat_id=combat.id,
        target_id=target.id, pending_reaction_id='fall-choice')
    response = await falls.resolve_reaction_move_fall(db, session=session, combat=combat, req=req, pending=pending, caster=caster)

    assert caster.spell_slots == {'1st': 1} and get_turn_state(combat, caster.id)['reaction_used']
    assert target.hp_current == hp and combat.entity_positions[target.id]['z'] == height
    assert not response['pending_damage'] and response['target_id'] == target.id and not windows(session)
    frame = movement_frame(combat, mover, 1)
    assert frame['step']['triggers'][1]['to']['z'] == height and frame['result']['cost_ft'] == 10
    assert bool(frame['result']['hazards']) is landed
    if landed:
        dice.assert_called_once_with('2d6')
        assert response['reaction_effect']['counterspelled'] and 'prone' in target.conditions
    else:
        dice.assert_not_called()
        assert response['reaction_effect']['protected'] and 'prone' not in target.conditions
    with pytest.raises(HTTPException, match=falls.STALE_FALL):
        await falls.resolve_reaction_move_fall(db, session=session, combat=combat, req=req, pending=pending, caster=caster)
    assert caster.spell_slots == {'1st': 1}
