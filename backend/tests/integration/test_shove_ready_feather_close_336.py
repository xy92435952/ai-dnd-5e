"""A paid Feather Fall closes the Ready move released after an ordinary shove."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state
from services.instant_counterspell_service import windows
from services.long_casting_clock_service import finish_combat_clock
from tests.integration.test_player_ready_feather_close_335 import assert_closed
from tests.integration.test_player_reaction_group_feather_close_335 import BACKUP, add_paid_counterspell
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401
from tests.integration.test_reaction_move_group_feather_payment_245 import enable_counter_chain
from tests.integration.test_reaction_move_simultaneous_feather_fall_245 import (
    CARRIER_DROP, PASSENGER_DROP, add_carrier_ledge, fall_choice, grouped_prompt, native,
)


async def live(client, url, route, headers, body=None):
    response = await (client.get(url + route, headers=headers) if body is None
        else client.post(url + route, headers=headers, json=body))
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.integration
@pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)
@pytest.mark.parametrize('pay_counter', [False, True], ids=['enemy-counter', 'paid-human-counter'])
async def test_closed_shove_retains_original_contest_and_paid_ready_move(
        client, db_session, authored_reaction_drop, pay_counter):
    fixture = authored_reaction_drop
    _, session, combat, hero, carrier, caster, passenger, host, guest, queues, rolls = fixture
    await add_carrier_ledge(db_session, fixture)
    guard, helper = await enable_counter_chain(db_session, session, combat, hero, caster)
    combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 6, 'y': 4, 'z': 20}}
    original_turn = combat.current_turn_index
    combat.current_turn_index = next(i for i, entry in enumerate(combat.turn_order)
        if entry['character_id'] == carrier.id)
    combat.turn_states = {**combat.turn_states,
        carrier.id: {**combat.turn_states[carrier.id], 'action_used': False}}
    await db_session.commit()

    url = f'/game/combat/{session.id}'
    declare = {'entity_id': carrier.id, 'action_type': 'move', 'target_id': guard,
        'trigger': 'target_moves', 'move_to_x': 3, 'move_to_y': 6, 'combat_id': combat.id,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    declared = await native(client, url, '/ready-action', guest, declare)
    combat.current_turn_index = original_turn
    await db_session.commit()

    queues[20].append(1)
    shove = {'action_type': 'shove', 'shove_type': 'push', 'target_id': guard, 'combat_id': combat.id,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    shoved = await native(client, url, '/grapple-shove', host, shove)
    assert shoved['success'] and shoved['pending_movement']
    assert shoved['target_state']['position'] == {'x': 7, 'y': 5, 'z': 20}
    assert shoved['turn_state']['attacks_made'] == 1
    assert rolls[-2:] == [(20, 16), (20, 1)]
    assert await native(client, url, '/grapple-shove', host, shove) == shoved

    ready = (await live(client, url, '', guest))['turn_states'][carrier.id]['pending_ready_trigger']
    release = {'character_id': carrier.id, 'combat_id': combat.id, 'target_id': guard,
        'pending_reaction_id': ready['pending_reaction_id'], 'reaction_type': 'ready_move'}
    released = await live(client, url, '/reaction', guest, release)
    assert released['pending_movement'] and released['shove_result']['request_id'] == shove['request_id']
    prompt = grouped_prompt(await live(client, url, '', host), caster, carrier, passenger)
    cast = fall_choice(caster, combat, prompt, [passenger])
    await native(client, url, '/reaction', guest, cast, status=403)
    paid = await live(client, url, '/reaction', host, cast)
    assert paid['pending_movement']
    pending_states = [(label, tuple(view.get(key) for key in (
        'pending_counterspell', 'pending_defense', 'pending_damage')))
        for label, view in (('paid shove child', paid), ('paid shove parent', paid['shove_result']),
            ('in-flight shove replay', await live(client, url, '/grapple-shove', host, shove)))]
    assert paid['reaction_prompt']['caster_id'] == guard
    await db_session.refresh(session)
    await db_session.refresh(combat)
    window, = windows(session).values()
    public_counter = (await live(client, url, '', host))['turn_states'][helper.id]['pending_spell_reaction']
    assert public_counter['pending_reaction_id'] == window.reaction_id
    assert public_counter['instant_spell_id'] == window.pending_spell_id
    assert window.reactor_id == helper.id and window.stack[-1].caster_id == guard
    assert window.cast_state['payment']['target_ids'] == [passenger.id]
    counter = {'character_id': helper.id, 'target_id': guard, 'combat_id': combat.id,
        'pending_reaction_id': public_counter['pending_reaction_id'], 'reaction_type': 'counterspell',
        'spell_slot_level': 3}
    witness = None
    if pay_counter:
        await native(client, url, '/reaction', guest, counter, status=403)
        witness = await add_paid_counterspell(db_session, client, url, session, combat, helper, host, counter)
    positions = deepcopy(combat.entity_positions)
    assert positions[carrier.id] == CARRIER_DROP and positions[passenger.id] == PASSENGER_DROP
    assert positions[guard] == {'x': 7, 'y': 5, 'z': 20}
    original_rolls = list(rolls)

    await finish_combat_clock(db_session, session, combat)
    stored = get_turn_state(combat, carrier.id)['ready_action_resolved']
    stopped = (movement_frame(combat, guard, 0), movement_frame(combat, carrier.id, 1))
    assert combat.entity_positions == positions
    assert get_turn_state(combat, hero.id)['attacks_made'] == 1
    assert not get_turn_state(combat, guard).get('movement_used')
    assert all(get_turn_state(combat, member.id)['reaction_used'] for member in (carrier, caster))
    assert bool(get_turn_state(combat, helper.id).get('reaction_used')) is pay_counter
    if witness:
        assert not get_turn_state(combat, witness.id).get('reaction_used')
    await db_session.delete(combat)
    await db_session.commit()

    assert await native(client, url, '/ready-action', guest, declare) == declared
    await native(client, url, '/reaction', host, {**cast, 'feather_fall_target_ids': [carrier.id]}, status=409)
    commands = (('shove', '/grapple-shove', host, shove), ('release', '/reaction', guest, release),
        ('cast', '/reaction', host, cast))
    if pay_counter:
        commands += (('counter', '/reaction', host, counter),)
    responses, stale = {}, [] if stopped == (None, None) else ['movement frames remain']
    for label, route, auth, body in commands:
        raw = await client.post(url + route, headers=auth, json=body)
        response = raw.json()
        if raw.status_code != 200:
            stale.append((label, raw.status_code, response.get('detail')))
            continue
        responses[label] = response
        assert await native(client, url, route, auth, body) == response
        if (not response.get('combat_over') or response.get('reaction_prompt')
                or response.get('pending_movement') or response.get('pending_counterspell')):
            stale.append((label, {key: response.get(key) for key in ('combat_over', 'pending_movement',
                'pending_counterspell')}, bool(response.get('reaction_prompt'))))

    await native(client, url, '/reaction', guest, cast, status=403)
    if pay_counter:
        await native(client, url, '/reaction', guest, counter, status=403)
    await db_session.refresh(session)
    for actor in (carrier, passenger, caster, helper):
        await db_session.refresh(actor)
    assert not session.combat_active and not windows(session)
    assert carrier.hp_current == passenger.hp_current == 30
    assert caster.spell_slots == {'1st': 1}
    assert helper.spell_slots.get('3rd', 0) == (0 if pay_counter else 1)
    if witness:
        await db_session.refresh(witness)
        assert witness.spell_slots == {'3rd': 1}
    slots = {enemy['id']: enemy['spell_slots'].get('3rd', 0) for enemy in session.game_state['enemies']}
    assert slots == ({guard: 0, BACKUP: 0} if pay_counter else {guard: 0})
    assert rolls == original_rolls

    stale.extend((label, flags) for label, flags in pending_states if flags != (True, True, True))
    assert not stale, stale
    for label, response in responses.items():
        assert_closed(response, positions)
        result = response if label == 'shove' else response['shove_result']
        assert_closed(result, positions)
        for key in ('attacker_roll', 'target_roll', 'dice_result', 'condition_result'):
            assert result[key] == shoved[key]
        ready_result, = result['ready_action_results']
        for entry in (ready_result, stored):
            assert not entry.get('pending_movement') and not entry.get('reaction_prompt')
            assert entry['path'] == [{'x': 4, 'y': 6}] and entry['distance_ft'] == entry['cost_ft'] == 5
            assert entry['movement_stop']['reason'] == 'combat_ended'
    assert responses['cast']['reaction_effect']['target_ids'] == [passenger.id]
    assert responses['cast']['reaction_effect']['outcome'] == 'cancelled'
    assert responses['cast']['reaction_effect']['feather_fall_descents'] == []
    if pay_counter:
        assert responses['counter']['reaction_effect'] == responses['cast']['reaction_effect']
