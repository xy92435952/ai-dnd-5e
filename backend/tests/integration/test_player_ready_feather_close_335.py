"""Closing combat settles the human Ready route behind a paid Feather Fall."""

from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state
from services.instant_counterspell_service import windows
from services.long_casting_clock_service import finish_combat_clock
from tests.integration.test_reaction_move_feather_fall_173 import (
    authored_reaction_drop, upload_env,  # noqa: F401
)
from tests.integration.test_reaction_move_group_feather_payment_245 import enable_counter_chain
from tests.integration.test_reaction_move_simultaneous_feather_fall_245 import (
    CARRIER_DROP, PASSENGER_DROP, add_carrier_ledge, fall_choice, grouped_prompt, native,
)


def assert_closed(result, positions):
    assert result['combat_over'] is True
    assert result['entity_positions'] == positions
    assert not any(result.get(key) for key in (
        'pending_movement', 'pending_counterspell', 'pending_defense',
        'pending_damage', 'pending_save', 'reaction_prompt',
    ))


@pytest.mark.integration
@pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)
async def test_closing_paid_party_feather_fall_refreshes_the_human_ready_route(
        client, db_session, authored_reaction_drop):
    fixture = authored_reaction_drop
    _, session, combat, mover, carrier, caster, passenger, host, guest, _, rolls = fixture
    await add_carrier_ledge(db_session, fixture)
    guard, helper = await enable_counter_chain(db_session, session, combat, mover, caster)
    combat.entity_positions = {**combat.entity_positions, guard: {'x': 8, 'y': 5, 'z': 20}}
    initial_turn = combat.current_turn_index
    combat.current_turn_index = next(i for i, entry in enumerate(combat.turn_order)
        if entry['character_id'] == carrier.id)
    combat.turn_states = {**combat.turn_states,
        carrier.id: {**combat.turn_states[carrier.id], 'action_used': False}}
    await db_session.commit()

    url = f'/game/combat/{session.id}'
    declare = {'entity_id': carrier.id, 'action_type': 'move', 'target_id': mover.id,
        'move_to_x': 3, 'move_to_y': 6, 'combat_id': combat.id,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    declared = await native(client, url, '/ready-action', guest, declare)
    combat.current_turn_index = initial_turn
    await db_session.commit()

    move = {'entity_id': mover.id, 'combat_id': combat.id, 'expected_turn_token': turn_token(combat),
        'request_id': str(uuid4()), 'to_x': 3, 'to_y': 5}
    root_wait = await native(client, url, '/move', host, move)
    assert root_wait['pending_movement'] and root_wait['movement_used'] == 1
    ready_read = await client.get(url, headers=guest)
    assert ready_read.status_code == 200, ready_read.text
    ready = ready_read.json()['turn_states'][carrier.id]['pending_ready_trigger']
    release = {'character_id': carrier.id, 'combat_id': combat.id, 'target_id': mover.id,
        'pending_reaction_id': ready['pending_reaction_id'], 'reaction_type': 'ready_move'}
    released = await native(client, url, '/reaction', guest, release)
    assert released['pending_movement']

    prompt = grouped_prompt(await native(client, url, '', host), caster, carrier, passenger)
    cast = fall_choice(caster, combat, prompt, [passenger])
    await native(client, url, '/reaction', guest, cast, status=403)
    paid = await native(client, url, '/reaction', host, cast)
    assert paid['pending_movement'] and paid['pending_counterspell']
    assert paid['reaction_prompt']['caster_id'] == guard
    await db_session.refresh(session)
    await db_session.refresh(combat)
    window, = windows(session).values()
    assert window.caster_id == caster.id and window.reactor_id == helper.id
    assert window.cast_state['payment']['target_ids'] == [passenger.id]
    ending_positions = deepcopy(combat.entity_positions)
    assert ending_positions[mover.id] == {'x': 4, 'y': 5, 'z': 20}
    assert ending_positions[carrier.id] == CARRIER_DROP and ending_positions[passenger.id] == PASSENGER_DROP
    before_rolls = list(rolls)

    await finish_combat_clock(db_session, session, combat)
    stored = get_turn_state(combat, carrier.id)['ready_action_resolved']
    stopped_frames = (movement_frame(combat, mover.id, 0), movement_frame(combat, carrier.id, 1))
    assert combat.entity_positions == ending_positions
    assert get_turn_state(combat, mover.id)['movement_used'] == 1
    assert get_turn_state(combat, carrier.id)['reaction_used']
    assert get_turn_state(combat, caster.id)['reaction_used']
    assert not get_turn_state(combat, helper.id).get('reaction_used')
    await db_session.delete(combat)
    await db_session.commit()

    assert await native(client, url, '/ready-action', guest, declare) == declared
    closed_root = await native(client, url, '/move', host, move)
    closed_release = await native(client, url, '/reaction', guest, release)
    closed_cast = await native(client, url, '/reaction', host, cast)
    await native(client, url, '/reaction', guest, cast, status=403)
    for result in (closed_root, closed_release, closed_cast):
        assert_closed(result, ending_positions)
    assert stopped_frames == (None, None)
    assert closed_root['movement_used'] == 1
    for result in (closed_root, closed_release['movement_result'], closed_cast['movement_result']):
        assert_closed(result, ending_positions)
        ready_move, = [entry for entry in result['ready_action_results'] if entry['actor_id'] == carrier.id]
        for entry in (stored, ready_move):
            assert not entry.get('pending_movement') and not entry.get('reaction_prompt')
            assert entry['path'] == [{'x': 4, 'y': 6}] and entry['distance_ft'] == entry['cost_ft'] == 5
            assert entry['movement_stop']['reason'] == 'combat_ended'
        assert not any((result.get(key) or {}).get('pending') for key in ('movement', 'dice_result', 'special_action'))
    assert closed_cast['cancelled']
    assert closed_cast['reaction_effect']['target_ids'] == [passenger.id]
    assert closed_cast['reaction_effect']['outcome'] == 'cancelled'
    assert closed_cast['reaction_effect']['feather_fall_descents'] == []
    for route, auth, request, response in (
        ('/move', host, move, closed_root), ('/reaction', guest, release, closed_release),
        ('/reaction', host, cast, closed_cast),
    ):
        assert await native(client, url, route, auth, request) == response

    for actor in (carrier, passenger, caster, helper):
        await db_session.refresh(actor)
    await db_session.refresh(session)
    assert not session.combat_active and not windows(session)
    assert carrier.hp_current == passenger.hp_current == 30
    assert caster.spell_slots == {'1st': 1} and helper.spell_slots == {'3rd': 1}
    assert session.game_state['enemies'][0]['spell_slots'].get('3rd', 0) == 0
    assert rolls == before_rolls
