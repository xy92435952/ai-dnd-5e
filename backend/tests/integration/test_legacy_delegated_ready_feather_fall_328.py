"""Restore a delegated Ready wait saved before the movement receipts were recorded."""
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from services import ai_combat_agent, combat_ai_move_continuation_service as ai_move
from services.character_control_service import set_character_control
from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state
from services.instant_counterspell_service import windows
from tests.integration import test_enemy_ready_dragged_feather_fall_264 as ready
from tests.integration.test_enemy_ally_reaction_dragged_feather_fall_276 import _add_rescuers
from tests.integration.test_enemy_ally_thunderwave_feather_fall_272 import assert_ally, slots
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401


pytestmark = [pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)]


def previous_wait_gate(current):
    def wait(combat, owner_id, request, prompt):
        if (prompt or {}).get('trigger') == 'readied_move':
            return False
        return current(combat, owner_id, request, prompt)

    return wait


@pytest.mark.parametrize('open_from', ['ai-turn', 'ready-release', 'ready-decline', 'human-handoff'])
async def test_saved_delegated_ready_wait_recovers_its_original_movement(
        client, db_session, authored_reaction_drop, monkeypatch, open_from):
    fixture = authored_reaction_drop
    _, session, combat, mover, carrier, _, _, host, _, _, rolls = fixture
    native = ready.native
    observed = {}
    plan = AsyncMock(return_value={'action_type': 'disengage', 'reason': 'fixed route',
        '_planned': True, '_destination': {'x': 3, 'y': 5}})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', plan)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')

    async def stage_then_reopen(client, url, path, headers, payload=None, **kwargs):
        if path == '/ready-action':
            observed['backup'], = await _add_rescuers(db_session, fixture, ({'slots': (0, 1)},),
                ready.PASSENGER_DROP)
        if path == '/move':
            await db_session.refresh(session)
            set_character_control(session, mover, user_id=None, policy='automatic')
            await db_session.commit()
            command = {key: payload[key] for key in ('combat_id', 'expected_turn_token')}
            observed['command'] = command
            with monkeypatch.context() as legacy_code:
                legacy_code.setattr(ai_move, '_fall_wait', previous_wait_gate(ai_move._fall_wait))
                original = await native(client, url, '/ai-turn', host, command)
            await db_session.refresh(session)
            await db_session.refresh(combat)
            frame = movement_frame(combat, mover.id, 0)
            state = get_turn_state(combat, mover.id)
            saved = state['ai_attack_continuation']['movement']
            request_id = frame['request']['request_id']
            observed['move_key'] = f'move:{request_id}'
            observed['turn_key'] = ai_move.ai_move_fall_receipt_key(combat.id, command['expected_turn_token'])
            assert frame['phase'] == 'ready' and frame['origin'] == ready.PARENT_PAUSE
            assert saved['request_id'] == request_id and saved['completed'] is False
            assert saved['result']['movement'] == original['movement']
            assert saved['result']['entity_positions'] == combat.entity_positions
            assert 'ordinary_fall_receipt' not in saved
            assert combat_receipt(session, observed['move_key']) is None
            assert combat_receipt(session, observed['turn_key']) is None
            assert state['disengaged'] and state['action_used'] and state['movement_used'] == 1
            observed['rolls'] = list(rolls)
            observed['position'] = deepcopy(combat.entity_positions)
            return original
        if path == '/reaction' and open_from == 'ai-turn':
            restored = await native(client, url, '/ai-turn', host, observed['command'])
            assert restored['pending_movement'] and not restored.get('reaction_prompt')
            assert restored['entity_positions'] == observed['position']
            assert restored['movement_used'] == 1 and rolls == observed['rolls']
            assert await native(client, url, '/ai-turn', host, observed['command']) == restored
        if path == '/reaction' and open_from == 'human-handoff':
            control = await client.post(f'/game/sessions/{session.id}/characters/{mover.id}/controller',
                headers=host, json={'kind': 'human'})
            assert control.status_code == 200 and control.json()['controller']['kind'] == 'human'
        if path == '/reaction' and open_from == 'ready-decline':
            payload = {**payload, 'reaction_type': 'decline'}
        return await native(client, url, path, headers, payload, **kwargs)

    monkeypatch.setattr(ready, 'native', stage_then_reopen)
    battle = await ready.start_encounter(db_session, client, fixture, observes=True)
    await ready.snapshot(db_session, battle)
    if open_from == 'ready-decline':
        await assert_declined_move(client, db_session, battle, native, observed)
        plan.assert_awaited_once()
        return
    assert battle.released['pending_movement'] and battle.released['pending_counterspell']
    assert get_turn_state(combat, mover.id)['movement_used'] == 1 and rolls == observed['rolls']
    assert combat_receipt(session, observed['move_key']).response['pending_movement']
    assert combat_receipt(session, observed['turn_key']).response['pending_movement']
    board = await native(client, battle.url, '', battle.observer_auth)
    prompt = board['turn_states'][battle.observer.id]['pending_spell_reaction']
    window, = windows(session).values()
    assert (window.caster_id, window.reaction_id) == (battle.hostile_id, prompt['pending_reaction_id'])
    answer = choice(battle.observer, combat, prompt, 'counterspell', spell_slot_level=3)
    response = await native(client, battle.url, '/reaction', battle.observer_auth, answer)
    assert response['reaction_effect']['outcome'] == 'countered'
    await ready.snapshot(db_session, battle)
    ready.assert_enemy(battle, slots={'1st': 0, '2nd': 1}, paid=True, landed=False, protected=True)
    assert_ally(battle, observed['backup'], slots(0, 0), reacted=True)

    settled = await native(client, battle.url, '/ai-turn', host, observed['command'])
    after = await ready.snapshot(db_session, battle)
    assert not settled['pending_movement'] and settled['entity_positions'][mover.id] == ready.PARENT_END
    assert get_turn_state(combat, mover.id)['movement_used'] == 2
    if open_from == 'human-handoff':
        assert turn_token(combat) == observed['command']['expected_turn_token']
        assert get_turn_state(combat, mover.id)['disengaged'] and get_turn_state(combat, mover.id)['action_used']
        assert combat_receipt(session, observed['turn_key']).response['ai_counter_complete']
    assert get_turn_state(combat, carrier.id)['reaction_used'] is True
    assert await native(client, battle.url, '/reaction', battle.observer_auth, answer) == response
    assert await native(client, battle.url, '/ai-turn', host, observed['command']) == settled
    assert await ready.snapshot(db_session, battle) == after
    plan.assert_awaited_once()


async def assert_declined_move(client, db, battle, native, observed):
    combat, mover, carrier = battle.combat, battle.mover, battle.carrier
    declines = [{**battle.release, 'reaction_type': 'decline'}]
    if battle.released['pending_movement']:
        board = await native(client, battle.url, '', battle.carrier_auth)
        prompt = board['turn_states'][carrier.id]['pending_ready_trigger']
        assert prompt['pending_reaction_id'] != declines[0]['pending_reaction_id']
        declines.append({**declines[0], 'pending_reaction_id': prompt['pending_reaction_id']})
        released = await native(client, battle.url, '/reaction', battle.carrier_auth, declines[-1])
        assert not released['pending_movement']
    await ready.snapshot(db, battle)
    assert combat_receipt(battle.session, observed['turn_key']).response['ai_turn_resumable']
    settled = await native(client, battle.url, '/ai-turn', battle.mover_auth, observed['command'])
    after = await ready.snapshot(db, battle)
    assert not settled['pending_movement'] and settled['entity_positions'][mover.id] == ready.PARENT_END
    assert get_turn_state(combat, mover.id)['movement_used'] == 2
    assert not get_turn_state(combat, carrier.id).get('reaction_used')
    assert battle.hostile['spell_slots'] == {'1st': 1, '2nd': 1}
    assert_ally(battle, observed['backup'], slots(0, 1), reacted=False)
    assert not windows(battle.session) and battle.rolls == observed['rolls']
    assert await native(client, battle.url, '/ai-turn', battle.mover_auth, observed['command']) == settled
    for decline in declines:
        replay = await native(client, battle.url, '/reaction', battle.carrier_auth, decline)
        assert not replay['pending_movement']
    assert await ready.snapshot(db, battle) == after
