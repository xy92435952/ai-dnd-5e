from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from api.combat.schemas import GrappleShoveRequest, ReactionRequest
from services import combat_shove_fall_service as shove
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_turn_command_service import remember_turn_command, turn_command_key
from services.combat_turn_state_service import get_turn_state, save_turn_state
from tests.unit.test_combat_fall_primitives_171 import authored_battle


@pytest.fixture
def shove_battle():
    session, combat, caster, target = authored_battle()
    combat.turn_order.insert(0, {'character_id': 'shover'})
    combat.entity_positions = {**combat.entity_positions, 'shover': {'x': 0, 'y': 1, 'z': 20},
        caster.id: {'x': 2, 'y': 2, 'z': 20}}
    request = GrappleShoveRequest(action_type='shove', shove_type='push', target_id=target.id,
        combat_id=combat.id, expected_turn_token='1:0:shover', request_id='request-172')
    event = shove.capture_fall(combat, target_id=target.id, position=combat.entity_positions[target.id])
    prompt = {shove.OWNER: 'shover', 'trigger': shove.TRIGGER, 'pending_reaction_id': 'fall-choice',
        'combat_id': combat.id, 'reactor_character_id': caster.id, 'target_id': target.id}
    private = {**prompt, shove.PRIVATE: {'event': event, 'declined': []}}
    frame = {'combat_id': combat.id, 'turn_token': '1:0:shover', 'owner_id': 'shover', 'target_id': target.id,
        'request': request.model_dump(), 'event': event, 'origin': {'x': 1, 'y': 1, 'z': 20},
        'phase': 'fall_choice', 'wait_id': 'fall-choice', 'receipts': []}
    save_turn_state(combat, 'shover', {'attacks_made': 1, shove.FRAME: frame})
    save_turn_state(combat, caster.id, {'pending_attack_reaction': private})
    reaction = ReactionRequest(character_id=caster.id, reaction_type='feather_fall', combat_id=combat.id,
        target_id=target.id, pending_reaction_id='fall-choice')
    result = {'action': 'shove', 'success': True, 'target_id': target.id,
        'attacker_roll': {'total': 18}, 'target_roll': {'total': 3}, 'pending_movement': True,
        'reaction_prompt': prompt}
    remember_turn_command(session, request, kind='grapple_shove', actor_id='shover', response=result)
    return session, combat, caster, target, request, frame, private, reaction, result


def test_original_contest_receipt_remains_bound_to_a_distinct_caster_and_target(shove_battle):
    session, combat, caster, target, request, frame, private, reaction, result = shove_battle
    event, actual = shove.require_shove_fall(combat, caster.id, reaction, private)
    assert event['target_id'] == target.id and caster.id != frame['owner_id'] and actual == frame
    assert shove.shove_fall_receipt(session, combat, frame).response == result

    shove.set_shove_fall_wait(combat, 'shover', frame, 'paid-cast')
    save_turn_state(combat, caster.id, {'pending_defense_cast': {'counterspell_id': 'paid-cast'}})
    assert turn_command_key(request).startswith('turn-command:')
    assert shove.shove_fall_receipt(session, combat, frame, previous_wait_id='fall-choice').response == result
    with pytest.raises(HTTPException, match='回执与当前选择不一致'):
        shove.shove_fall_receipt(session, combat, frame)
    assert shove.require_shove_fall(combat, caster.id, reaction, private, wait_id='paid-cast')[0] == event


@pytest.mark.parametrize('change', ['position', 'landing', 'target', 'reaction', 'turn', 'origin_request'])
def test_stale_push_or_child_cannot_rebind_a_paid_action(shove_battle, change):
    session, combat, caster, target, _, frame, private, reaction, _ = shove_battle
    if change == 'position':
        combat.entity_positions[target.id]['x'] += 1
    elif change == 'landing':
        combat.grid_data['_authored_fall_cells']['2_1']['landing_z_ft'] = 5
    elif change == 'target':
        reaction.target_id = caster.id
    elif change == 'reaction':
        reaction.pending_reaction_id = 'wrong-id'
    elif change == 'turn':
        combat.round_number += 1
    else:
        frame['request']['shove_type'] = 'prone'
    before = deepcopy((session.game_state, combat.turn_states, caster.spell_slots, target.hp_current))
    with pytest.raises(HTTPException) as error:
        shove.require_shove_fall(combat, caster.id, reaction, private)
    assert error.value.status_code == 409
    assert (session.game_state, combat.turn_states, caster.spell_slots, target.hp_current) == before


def test_shove_wait_refuses_a_receipt_for_a_different_original_contest(shove_battle):
    session, combat, _, _, request, frame, _, _, result = shove_battle
    remember_combat_response(session, key=turn_command_key(request), combat_id=combat.id, actor_id='shover',
        payload={'kind': 'wrong-command', **request.model_dump()}, response=result)
    with pytest.raises(HTTPException) as error:
        shove.shove_fall_receipt(session, combat, frame)
    assert error.value.status_code == 409


@pytest.mark.parametrize('replacement', [False, True])
async def test_close_paid_feather_fall_preserves_contest_and_only_clears_matching_shove(shove_battle, monkeypatch, replacement):
    from services import shove_feather_fall_counterspell_service as counter
    from services.combat_feather_fall_service import (
        begin_combat_feather_fall, prepare_combat_feather_fall, require_combat_feather_fall_payment,
    )
    from services.instant_counterspell_service import windows
    from services.combat_reaction_command_service import reaction_command_payload

    session, combat, caster, target, request, frame, private, reaction, result = shove_battle
    event = frame['event']
    snapshot = prepare_combat_feather_fall(session, combat, event, [target])
    payment = begin_combat_feather_fall(session, combat, caster, snapshot, [target.id],
        cast_id=event['id'], target_entities=[target])
    monkeypatch.setattr(counter, 'advance', AsyncMock())
    db = SimpleNamespace(get=AsyncMock(return_value=caster), add=Mock())
    window = await counter.stage_shove_fall_counter(db, session=session, combat=combat, caster=caster,
        req=reaction, pending=private, payment=payment, snapshot=snapshot)
    waiting = {'pending_movement': True, 'pending_damage': True, 'pending_counterspell': True,
        'reaction_prompt': {'instant_spell_id': window.pending_spell_id}}
    root = {**result, **deepcopy(waiting)}
    if replacement:
        next_frame = deepcopy(get_turn_state(combat, 'shover')[shove.FRAME])
        shove.set_shove_fall_wait(combat, 'shover', next_frame, 'new-shove-window')
        root['reaction_prompt']['instant_spell_id'] = 'new-shove-window'
    remember_turn_command(session, request, kind='grapple_shove', actor_id='shover', response=root)
    remember_combat_response(session, key='reaction:fall-choice', combat_id=combat.id, actor_id=caster.id,
        payload=reaction_command_payload(reaction), response=waiting)

    window.cast_state['closing_combat'] = True
    closed, _ = await counter.continue_cast(db, session, combat, window)
    assert not closed['pending_movement'] and not closed['pending_damage'] and not closed['pending_counterspell']
    assert not windows(session)
    assert caster.spell_slots == {'1st': 1} and get_turn_state(combat, caster.id)['reaction_used']
    assert target.hp_current == 30 and combat.entity_positions[target.id]['z'] == 20
    assert require_combat_feather_fall_payment(session, combat, event['id'], caster.id,
        snapshot, [target.id], payment)['outcome'] == 'cancelled'
    settled = combat_receipt(session, turn_command_key(request)).response
    state = get_turn_state(combat, 'shover')
    assert state['attacks_made'] == 1 and settled['attacker_roll'] == result['attacker_roll']
    if replacement:
        assert state[shove.FRAME]['wait_id'] == 'new-shove-window' and settled == root
    else:
        assert shove.FRAME not in state and not settled['pending_movement']
        assert settled['reaction_prompt'] is None and not settled['pending_counterspell']


async def test_immediate_landing_binds_later_concentration_to_actual_height_and_paid_shove(shove_battle, monkeypatch):
    session, combat, caster, target, request, frame, _, _, _ = shove_battle
    save_turn_state(combat, 'shover', {'attacks_made': 1})
    save_turn_state(combat, caster.id, {})
    monkeypatch.setattr(shove, 'load_movement_actor', AsyncMock(return_value=target))
    monkeypatch.setattr(shove, 'offer_fall_reaction', AsyncMock(return_value=None))
    saved = {}

    async def land(_db, _session, current, damaged, event, *, continuation):
        assert damaged is target
        assert continuation == {'source': 'shove_fall', 'owner_id': 'shover', 'event_id': event['id']}
        landing = {**event['position'], 'z': 0}
        current.entity_positions[target.id] = landing
        hazard = {'trigger': 'fall_damage', 'target_id': target.id, 'final_damage': 7}
        saved.update(continuation, hazard_concentration=True, completed_hazard=hazard,
            turn_token=event['turn_token'], position=landing)
        target.hp_current -= 7
        return hazard, {'trigger': 'failed_saving_throw', 'pending_reaction_id': 'con-check',
            'reactor_character_id': target.id}

    monkeypatch.setattr(shove, 'land_fall', land)
    result = {'action': 'shove', 'success': True, 'attacker_roll': {'total': 18}, 'target_roll': {'total': 3}}
    await shove.start_shove_fall(None, session, combat, actor_id='shover', req=request, result=result,
        origin=frame['origin'], destination=frame['event']['position'])
    assert result['target_state']['position']['z'] == 0 and result['target_state']['hp_current'] == 23
    assert result['pending_save'] and result['pending_concentration'] and not result['pending_damage']
    assert result['attacker_roll'] == {'total': 18} and result['target_roll'] == {'total': 3}
    assert get_turn_state(combat, 'shover')['attacks_made'] == 1
    remember_turn_command(session, request, kind='grapple_shove', actor_id='shover', response=result)
    reaction = ReactionRequest(character_id=target.id, reaction_type='indomitable', combat_id=combat.id,
        pending_reaction_id='con-check', target_id=target.id)
    actual, _ = shove.require_shove_hazard(session, combat, target, reaction, saved)
    assert actual['phase'] == 'concentration'
    combat.entity_positions[target.id]['z'] = 20
    with pytest.raises(HTTPException) as error:
        shove.require_shove_hazard(session, combat, target, reaction, saved)
    assert error.value.status_code == 409


async def test_next_eligible_caster_preserves_original_contest_and_first_child_receipt(shove_battle, monkeypatch):
    session, combat, caster, target, request, _, private, reaction, _ = shove_battle
    db = SimpleNamespace(sync_session=SimpleNamespace(info={}))
    monkeypatch.setattr(shove, 'load_movement_actor', AsyncMock(return_value=target))
    monkeypatch.setattr(shove, '_publish', AsyncMock(side_effect=lambda _db, _session, _combat, response: response))
    next_prompt = {'trigger': 'fall_damage', 'pending_reaction_id': 'other-feather',
        'reactor_character_id': 'next-caster', shove.OWNER: 'shover'}
    offered = AsyncMock(return_value=next_prompt)
    monkeypatch.setattr(shove, 'offer_fall_reaction', offered)
    land = AsyncMock()
    monkeypatch.setattr(shove, 'land_fall', land)
    reaction.reaction_type = 'decline'
    child = await shove.resolve_shove_fall(db, session, combat, caster, reaction, private)
    assert get_turn_state(combat, 'shover')['attacks_made'] == 1 and target.hp_current == 30
    assert caster.spell_slots == {'1st': 2} and child['reaction_prompt'] == next_prompt
    assert offered.await_args.kwargs['declined'] == [caster.id]
    land.assert_not_awaited()
    root = combat_receipt(session, turn_command_key(request)).response
    assert root['attacker_roll'] == {'total': 18} and root['target_roll'] == {'total': 3}
    assert root['reaction_prompt'] == next_prompt and root['action'] == 'shove'
    original_child = combat_receipt(session, 'reaction:fall-choice')
    assert original_child.actor_character_id == caster.id and original_child.response == child
