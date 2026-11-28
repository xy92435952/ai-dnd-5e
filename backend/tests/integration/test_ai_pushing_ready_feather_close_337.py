"""The original delegated Pushing Attack turn survives a paid Ready-move Feather Fall close."""

from collections import deque
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.character_control_service import set_character_control
from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.instant_counterspell_service import windows
from services.long_casting_clock_service import finish_combat_clock
from tests.integration.test_player_reaction_group_feather_close_335 import BACKUP, add_paid_counterspell
from tests.integration.test_player_ready_feather_close_335 import assert_closed
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401
from tests.integration.test_reaction_move_group_feather_payment_245 import enable_counter_chain
from tests.integration.test_reaction_move_simultaneous_feather_fall_245 import (
    CARRIER_DROP, PASSENGER_DROP, add_carrier_ledge, fall_choice, grouped_prompt, native,
)
from tests.integration.test_shove_ready_feather_close_336 import live


@pytest.mark.integration
@pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)
@pytest.mark.parametrize('pay_counter', [False, True], ids=['enemy-counter', 'paid-human-counter'])
async def test_closed_ai_push_keeps_token_damage_ready_and_feather_fall(
        client, db_session, authored_reaction_drop, monkeypatch, pay_counter):
    from services import ai_combat_agent

    fixture = authored_reaction_drop
    _, session, combat, fighter, runner, caster, passenger, host, guest, queues, rolls = fixture
    await add_carrier_ledge(db_session, fixture)
    guard, helper = await enable_counter_chain(db_session, session, combat, fighter, caster)
    set_character_control(session, fighter, user_id=None)
    fighter.level = 3
    fighter.derived = calc_derived('Fighter', 3, fighter.ability_scores, 'Battle Master')
    fighter.hp_current = fighter.derived['hp_max']
    fighter.class_resources = {**fighter.class_resources, 'maneuvers_known': ['pushing']}
    combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 6, 'y': 4, 'z': 20}}
    own_turn = combat.current_turn_index
    combat.current_turn_index = next(i for i, entry in enumerate(combat.turn_order)
        if entry['character_id'] == runner.id)
    combat.turn_states = {**combat.turn_states,
        runner.id: {**get_turn_state(combat, runner.id), 'action_used': False}}
    await db_session.commit()

    url = f'/game/combat/{session.id}'
    declare = {'entity_id': runner.id, 'action_type': 'move', 'target_id': guard,
        'trigger': 'target_moves', 'move_to_x': 3, 'move_to_y': 6, 'combat_id': combat.id,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    declaration = await native(client, url, '/ready-action', guest, declare)
    combat.current_turn_index = own_turn
    await db_session.commit()

    plan = AsyncMock(return_value={'action_type': 'attack', 'target_id': guard,
        '_planned': True, 'attack_maneuver': 'pushing', 'maneuver_distance_ft': 5, 'reason': 'Fixed legal hit'})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', plan)
    monkeypatch.setattr('api.combat.ai_turn_attack.narrate_batch', AsyncMock(return_value=['']))
    queues[20].append(1)
    queues[8] = deque([5])
    start_rolls = len(rolls)
    command = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat),
        'request_id': str(uuid4())}
    opened = await live(client, url, '/ai-turn', host, command)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    await db_session.refresh(fighter)
    assert opened['pending_pushing'] and opened['pending_movement']
    assert opened['damage'] == 15 and opened['attack_result']['d20'] == 16
    assert opened['maneuver_effect']['save']['d20'] == 1
    assert opened['maneuver_effect']['path'] == [{'x': 7, 'y': 5, 'z': 20}]
    assert opened['maneuver_results'][0]['damage_roll']['rolls'] == [5]
    assert fighter.class_resources['superiority_dice_remaining'] == 2
    assert get_turn_state(combat, fighter.id)['attacks_made'] == 1
    assert rolls[start_rolls:] == [(20, 16), (6, 3), (6, 4), (20, 1), (8, 5)]
    await native(client, url, '/ai-turn', guest, command, status=403)
    attack_id = get_turn_state(combat, fighter.id)['ai_attack_continuation']['ai_aftermath_id']
    damage_key = f'damage:{attack_id}'
    opened_damage = deepcopy(combat_receipt(session, damage_key).response)
    assert opened_damage['damage'] == opened['damage'] and opened_damage['pending_pushing']

    ready = (await live(client, url, '', guest))['turn_states'][runner.id]['pending_ready_trigger']
    release = {'character_id': runner.id, 'combat_id': combat.id, 'target_id': guard,
        'pending_reaction_id': ready['pending_reaction_id'], 'reaction_type': 'ready_move'}
    released = await live(client, url, '/reaction', guest, release)
    assert released['pending_pushing'] and released['pending_movement']
    fall = grouped_prompt(await live(client, url, '', host), caster, runner, passenger)
    cast = fall_choice(caster, combat, fall, [passenger])
    await native(client, url, '/reaction', guest, cast, status=403)
    paid = await live(client, url, '/reaction', host, cast)

    await db_session.refresh(session)
    await db_session.refresh(combat)
    window, = windows(session).values()
    assert window.caster_id == caster.id and window.reactor_id == helper.id
    assert window.stack[-1].caster_id == guard
    assert window.cast_state['payment']['target_ids'] == [passenger.id]
    stale = []
    for label, endpoint, headers, body in (
            ('paid Feather Fall', '/reaction', host, cast),
            ('Ready while paid', '/reaction', guest, release),
            ('AI while paid', '/ai-turn', host, command)):
        retried = await client.post(url + endpoint, headers=headers, json=body)
        answer = retried.json()
        active = tuple(bool(answer.get(key)) for key in (
            'pending_pushing', 'pending_movement', 'pending_counterspell', 'pending_defense', 'pending_damage'))
        if retried.status_code != 200 or active != (True, True, True, True, True):
            stale.append((label, retried.status_code, active, answer.get('detail')))
        elif label == 'paid Feather Fall':
            assert answer == paid
        elif label == 'Ready while paid':
            assert not answer.get('reaction_prompt')
        else:
            assert answer['damage'] == opened['damage'] and not answer.get('ai_turn_resumable')
    pending_counter = (await live(client, url, '', host))['turn_states'][helper.id]['pending_spell_reaction']
    assert pending_counter['pending_reaction_id'] == window.reaction_id
    assert pending_counter['instant_spell_id'] == window.pending_spell_id
    assert not (await live(client, url, '', guest))['turn_states'][helper.id].get('pending_spell_reaction')
    counter = {'character_id': helper.id, 'target_id': guard, 'combat_id': combat.id,
        'pending_reaction_id': pending_counter['pending_reaction_id'], 'reaction_type': 'counterspell',
        'spell_slot_level': 3}
    witness = None
    if pay_counter:
        await native(client, url, '/reaction', guest, counter, status=403)
        witness = await add_paid_counterspell(db_session, client, url, session, combat, helper, host, counter)
        next_turn_read = await live(client, url, '/ai-turn', host, command)
        assert next_turn_read['pending_pushing'] and next_turn_read['pending_counterspell']
        assert next_turn_read['reaction_prompt']['caster_id'] == BACKUP
        assert next_turn_read['reaction_prompt']['reactor_character_id'] == witness.id
        assert next_turn_read['damage'] == opened['damage'] and not next_turn_read.get('ai_turn_resumable')
        assert await live(client, url, '/ai-turn', host, command) == next_turn_read
    assert combat.entity_positions[runner.id] == CARRIER_DROP
    assert combat.entity_positions[passenger.id] == PASSENGER_DROP
    assert combat.entity_positions[guard] == {'x': 7, 'y': 5, 'z': 20}
    positions = deepcopy(combat.entity_positions)
    old_rolls = list(rolls)
    assert movement_frame(combat, guard, 0)['kind'] == 'pushing'
    assert movement_frame(combat, runner.id, 1)['source']['parent_owner_id'] == guard

    await finish_combat_clock(db_session, session, combat)
    stored_ready = get_turn_state(combat, runner.id)['ready_action_resolved']
    frames = (movement_frame(combat, guard, 0), movement_frame(combat, runner.id, 1))
    assert combat.entity_positions == positions
    assert get_turn_state(combat, fighter.id)['attacks_made'] == 1
    assert all(get_turn_state(combat, actor.id)['reaction_used'] for actor in (runner, caster))
    assert bool(get_turn_state(combat, helper.id).get('reaction_used')) is pay_counter
    if witness:
        assert not get_turn_state(combat, witness.id).get('reaction_used')
    await db_session.delete(combat)
    await db_session.commit()
    await db_session.refresh(session)

    assert await native(client, url, '/ready-action', guest, declare) == declaration
    calls = [('ai', '/ai-turn', host, command), ('ready', '/reaction', guest, release),
        ('feather', '/reaction', host, cast)]
    if pay_counter:
        calls.append(('counter', '/reaction', host, counter))
    responses = {}
    if frames != (None, None):
        stale.append('movement frames remain')
    for label, route, headers, body in calls:
        returned = await client.post(url + route, headers=headers, json=body)
        result = returned.json()
        if returned.status_code != 200:
            stale.append((label, returned.status_code, result.get('detail')))
            continue
        responses[label] = result
        assert await native(client, url, route, headers, body) == result
        if (result.get('combat_over') is not True or result.get('pending_pushing')
                or result.get('pending_movement') or result.get('reaction_prompt')):
            stale.append((label, {key: result.get(key) for key in (
                'combat_over', 'pending_pushing', 'pending_movement', 'pending_counterspell')},
                bool(result.get('reaction_prompt'))))
    damage = combat_receipt(session, damage_key).response
    if (damage.get('combat_over') is not True or damage.get('pending_pushing')
            or damage.get('pending_movement') or damage.get('reaction_prompt')):
        stale.append(('damage', {key: damage.get(key) for key in (
            'combat_over', 'pending_pushing', 'pending_movement', 'pending_counterspell')},
            bool(damage.get('reaction_prompt'))))
    await native(client, url, '/reaction', guest, cast, status=403)
    await native(client, url, '/reaction', host,
        {**cast, 'feather_fall_target_ids': [runner.id]}, status=409)
    await native(client, url, '/ai-turn', guest, command, status=403)
    await db_session.refresh(session)
    for actor in (fighter, runner, passenger, caster, helper):
        await db_session.refresh(actor)
    assert not session.combat_active and not windows(session)
    assert fighter.class_resources['superiority_dice_remaining'] == 2
    assert runner.hp_current == passenger.hp_current == 30
    assert caster.spell_slots == {'1st': 1}
    assert helper.spell_slots.get('3rd', 0) == (0 if pay_counter else 1)
    if witness:
        await db_session.refresh(witness)
        assert witness.spell_slots == {'3rd': 1}
    enemies = {enemy['id']: enemy for enemy in session.game_state['enemies']}
    assert enemies[guard]['hp_current'] == 85 and enemies[guard]['spell_slots'].get('3rd', 0) == 0
    if pay_counter:
        assert enemies[BACKUP]['spell_slots'].get('3rd', 0) == 0
    assert rolls == old_rolls
    plan.assert_awaited_once()

    assert not stale, '\n'.join(map(str, stale))
    for response in responses.values():
        assert_closed(response, positions)
        assert not response.get('pending_pushing') and not response.get('ai_turn_resumable')
    assert_closed(damage, positions)
    for hit in (damage, responses['ai']):
        assert hit['damage'] == 15 and hit['attack_result']['d20'] == 16
        assert hit['maneuver_results'][0]['damage_roll']['rolls'] == [5]
        effect = hit['maneuver_effect']
        assert not effect.get('pending_movement') and not effect.get('reaction_prompt')
        assert effect['path'] == [{'x': 7, 'y': 5, 'z': 20}]
        assert effect['save']['d20'] == 1 and not effect['save']['success']
        move, = effect['ready_action_results']
        for item in (move, stored_ready):
            assert not item.get('pending_movement') and not item.get('reaction_prompt')
            assert item['path'] == [{'x': 4, 'y': 6}] and item['distance_ft'] == item['cost_ft'] == 5
            assert item['movement_stop']['reason'] == 'combat_ended'
    assert responses['feather']['reaction_effect']['target_ids'] == [passenger.id]
    assert responses['feather']['reaction_effect']['outcome'] == 'cancelled'
    if pay_counter:
        assert responses['counter']['reaction_effect'] == responses['feather']['reaction_effect']
