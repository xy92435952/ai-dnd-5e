"""Native readied weapon push followed by a second Ready movement and paid Feather Fall."""

from collections import deque
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_command_service import combat_receipt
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
    CARRIER_DROP, PASSENGER_DROP, add_carrier_ledge, fall_choice, grouped_prompt,
)
from tests.integration.test_shove_ready_feather_close_336 import live


_WAITING_FIELDS = {
    'reaction_prompt', 'pending_attack_reaction', 'pending_spell_reaction',
    'pending_movement', 'pending_counterspell', 'pending_defense', 'pending_damage',
    'pending_concentration', 'pending_save',
}


def _terminal_wait_paths(value, path=()):
    if isinstance(value, dict):
        for key, child in value.items():
            child_path = (*path, key)
            if key in _WAITING_FIELDS and child:
                yield '.'.join(child_path)
            yield from _terminal_wait_paths(child, child_path)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _terminal_wait_paths(child, (*path, str(index)))


@pytest.mark.integration
@pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)
@pytest.mark.parametrize('pay_counter', [False, True], ids=['enemy-counter', 'paid-human-counter'])
async def test_closed_linked_ready_weapon_preserves_the_original_move_and_paid_children(
        client, db_session, authored_reaction_drop, pay_counter):
    fixture = authored_reaction_drop
    _, session, combat, hero, carrier, caster, passenger, host, guest, queues, rolls = fixture
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['pushing']}
    hero.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 10}]}
    await add_carrier_ledge(db_session, fixture)
    guard, mover = await enable_counter_chain(db_session, session, combat, hero, caster)
    combat.entity_positions = {**combat.entity_positions,
        hero.id: {'x': 5, 'y': 2, 'z': 20},
        mover.id: {'x': 5, 'y': 3, 'z': 20},
        guard: {'x': 8, 'y': 4, 'z': 20}}
    indices = {entry['character_id']: idx for idx, entry in enumerate(combat.turn_order)}
    combat.current_turn_index = indices[carrier.id]
    combat.turn_states = {**combat.turn_states,
        carrier.id: {**get_turn_state(combat, carrier.id), 'action_used': False}}
    await db_session.commit()

    url = f'/game/combat/{session.id}'
    move_ready = {'entity_id': carrier.id, 'action_type': 'move', 'target_id': mover.id,
        'trigger': 'target_moves', 'trigger_match': 'enters_reach', 'move_to_x': 3, 'move_to_y': 6,
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    declared_move = await live(client, url, '/ready-action', guest, move_ready)
    assert declared_move['turn_state']['ready_action']['trigger_match'] == 'enters_reach'
    combat.current_turn_index = indices[hero.id]
    await db_session.commit()
    weapon_ready = {'entity_id': hero.id, 'action_type': 'attack', 'target_id': mover.id,
        'trigger': 'target_moves', 'trigger_match': 'any_movement', 'is_ranged': True,
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    declared_weapon = await live(client, url, '/ready-action', host, weapon_ready)
    assert declared_weapon['turn_state']['action_used']
    combat.current_turn_index = indices[mover.id]
    await db_session.commit()

    original_move = {'entity_id': mover.id, 'combat_id': combat.id, 'to_x': 5, 'to_y': 5,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    opening = await live(client, url, '/move', host, original_move)
    assert opening['pending_movement'] and opening['movement_used'] == 1
    assert opening['reaction_prompt']['trigger'] == 'readied_attack'
    weapon = {'character_id': hero.id, 'target_id': mover.id, 'combat_id': combat.id,
        'pending_reaction_id': opening['reaction_prompt']['pending_reaction_id'], 'reaction_type': 'ready_attack'}
    before_dice = len(rolls)
    queues[8] = deque([3])
    queues[20].append(2)
    launched = await live(client, url, '/reaction', host, weapon)
    hit = launched['reaction_prompt']
    assert hit['maneuver_stage'] == 'hit' and hit['attack_source'] == 'ready'
    assert hit['attack_result']['d20'] == 16 and hit['attack_result']['hit']
    push = {'character_id': hero.id, 'target_id': mover.id, 'combat_id': combat.id,
        'pending_reaction_id': hit['pending_reaction_id'], 'reaction_type': 'pushing_attack', 'maneuver_distance_ft': 15}
    pushed = await live(client, url, '/reaction', host, push)
    assert pushed['pending_movement']
    push_positions = (await live(client, url, '', host))['entity_positions']
    assert push_positions[mover.id] == {'x': 5, 'y': 5, 'z': 20}
    assert sorted(rolls[before_dice:]) == sorted([(20, 16), (20, 2), (8, 3), (10, 5)])
    await db_session.refresh(mover)
    pushed_hp = mover.hp_current
    assert pushed_hp < 30

    guest_board = await live(client, url, '', guest)
    ready = guest_board['turn_states'][carrier.id].get('pending_ready_trigger')
    assert ready and ready['trigger'] == 'readied_move'
    release = {'character_id': carrier.id, 'target_id': mover.id, 'combat_id': combat.id,
        'pending_reaction_id': ready['pending_reaction_id'], 'reaction_type': 'ready_move'}
    released = await live(client, url, '/reaction', guest, release)
    assert released['pending_movement']
    prompt = grouped_prompt(await live(client, url, '', host), caster, carrier, passenger)
    cast = fall_choice(caster, combat, prompt, [passenger])
    denial = await client.post(url + '/reaction', headers=guest, json=cast)
    assert denial.status_code == 403
    paid = await live(client, url, '/reaction', host, cast)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    window, = windows(session).values()
    assert window.stack[-1].caster_id == guard and window.reactor_id == mover.id
    assert window.cast_state['payment']['target_ids'] == [passenger.id]
    counter_prompt = (await live(client, url, '', host))['turn_states'][mover.id]['pending_spell_reaction']
    counter = {'character_id': mover.id, 'target_id': guard, 'combat_id': combat.id,
        'pending_reaction_id': counter_prompt['pending_reaction_id'], 'reaction_type': 'counterspell',
        'spell_slot_level': 3}
    witness = await add_paid_counterspell(db_session, client, url, session, combat, mover, host, counter) \
        if pay_counter else None

    commands = [('move', '/move', host, original_move), ('weapon', '/reaction', host, weapon),
        ('push', '/reaction', host, push), ('ready move', '/reaction', guest, release),
        ('feather fall', '/reaction', host, cast)]
    if pay_counter:
        commands.append(('counterspell', '/reaction', host, counter))
    stale = []
    for label, endpoint, headers, body in commands:
        reply = await client.post(url + endpoint, headers=headers, json=body)
        view = reply.json()
        if reply.status_code != 200 or not (view.get('pending_movement') and view.get('pending_counterspell')):
            stale.append((label, 'while waiting', reply.status_code, view.get('detail'),
                bool(view.get('pending_movement')), bool(view.get('pending_counterspell'))))
        if label == 'ready move' and view.get('reaction_prompt'):
            stale.append((label, 'private counterspell prompt visible to a different controller'))

    positions = deepcopy(combat.entity_positions)
    assert positions[carrier.id] == CARRIER_DROP and positions[passenger.id] == PASSENGER_DROP
    assert positions[mover.id] == {'x': 5, 'y': 5, 'z': 20}
    prior_rolls = list(rolls)
    assert get_turn_state(combat, mover.id)['movement_used'] == 1
    assert all((movement_frame(combat, mover.id, 0), movement_frame(combat, mover.id, 1),
        movement_frame(combat, carrier.id, 2)))

    await finish_combat_clock(db_session, session, combat)
    if any((movement_frame(combat, mover.id, 0), movement_frame(combat, mover.id, 1),
            movement_frame(combat, carrier.id, 2))):
        stale.append('movement frames remain')
    assert combat.entity_positions == positions
    assert get_turn_state(combat, mover.id)['movement_used'] == 1
    assert all(get_turn_state(combat, actor.id)['reaction_used'] for actor in (hero, carrier, caster))
    await db_session.delete(combat)
    await db_session.commit()
    await db_session.refresh(session)
    saved_move = combat_receipt(session, f"move:{original_move['request_id']}").response
    assert saved_move['combat_over'] is True
    saved_move_waits = list(_terminal_wait_paths(saved_move))

    assert await live(client, url, '/ready-action', guest, move_ready) == declared_move
    assert await live(client, url, '/ready-action', host, weapon_ready) == declared_weapon
    terminal = {}
    for label, endpoint, headers, body in commands:
        reply = await client.post(url + endpoint, headers=headers, json=body)
        result = reply.json()
        if reply.status_code != 200 or not result.get('combat_over') or result.get('pending_movement'):
            stale.append((label, 'after close', reply.status_code, result.get('detail'),
                bool(result.get('pending_movement')), bool(result.get('combat_over'))))
            continue
        assert await live(client, url, endpoint, headers, body) == result
        terminal[label] = result
    await db_session.refresh(session)
    for actor in (hero, carrier, caster, passenger, mover):
        await db_session.refresh(actor)
    assert not session.combat_active and not windows(session)
    assert carrier.hp_current == passenger.hp_current == 30 and mover.hp_current == pushed_hp
    assert caster.spell_slots == {'1st': 1} and hero.class_resources['superiority_dice_remaining'] == 2
    assert hero.equipment['weapons'][0]['ammo'] == 9
    assert mover.spell_slots.get('3rd', 0) == (0 if pay_counter else 1)
    if witness:
        await db_session.refresh(witness)
        assert witness.spell_slots == {'3rd': 1}
    assert {enemy['id']: enemy['spell_slots'].get('3rd', 0) for enemy in session.game_state['enemies']} == (
        {guard: 0, BACKUP: 0} if pay_counter else {guard: 0})
    assert rolls == prior_rolls
    if stale:
        pytest.fail(str(stale), pytrace=False)

    for result in terminal.values():
        assert_closed(result, positions)
    saved_weapon, = terminal['move']['ready_action_results']
    assert saved_weapon['actor_id'] == hero.id and saved_weapon['attack_result'] == hit['attack_result']
    assert saved_weapon['maneuver_damage']['total'] == 5
    effect = saved_weapon['maneuver_effect']
    assert effect['path'] == [{'x': 5, 'y': 5, 'z': 20}] and effect['distance_ft'] == 5
    assert effect['save']['d20'] == 2 and not effect['save']['success']
    saved_ready, = effect['ready_action_results']
    assert saved_ready['path'] == [{'x': 4, 'y': 6}] and saved_ready['distance_ft'] == saved_ready['cost_ft'] == 5
    assert not effect.get('pending_movement') and not saved_ready.get('pending_movement')
    assert not saved_ready.get('reaction_prompt')
    assert terminal['feather fall']['reaction_effect']['target_ids'] == [passenger.id]
    assert terminal['feather fall']['reaction_effect']['outcome'] == 'cancelled'
    assert paid['pending_counterspell']

    # Replaying a finished command also exposes saved nested turn states.
    # A private window in one of those states can still offer the paid action again.
    active_windows = {label: paths for label, result in terminal.items()
                      if (paths := list(_terminal_wait_paths(result)))}
    if saved_move_waits:
        active_windows['stored move'] = saved_move_waits
    assert not active_windows, '\n'.join(f"{label}: {', '.join(paths)}"
                                         for label, paths in active_windows.items())
