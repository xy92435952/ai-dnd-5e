"""A linked opportunity push retains its paid receipts when a later Ready move falls."""
from copy import deepcopy
from unittest.mock import AsyncMock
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
from tests.integration.test_shove_ready_feather_close_336 import live


PUSH_STOP = {'x': 6, 'y': 4, 'z': 20}
WAITING_FLAGS = ('pending_movement', 'pending_counterspell', 'pending_defense', 'pending_damage')


@pytest.mark.integration
@pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)
@pytest.mark.parametrize('pay_counter', [False, True], ids=['enemy-counter', 'paid-human-counter'])
async def test_linked_opportunity_keeps_paid_attack_and_ready_move_after_feather_exit(
        client, db_session, authored_reaction_drop, pay_counter, monkeypatch):
    fixture = authored_reaction_drop
    _, session, combat, hero, carrier, caster, passenger, host, guest, queues, rolls = fixture
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['pushing']}
    await add_carrier_ledge(db_session, fixture)
    guard, helper = await enable_counter_chain(db_session, session, combat, hero, caster)
    combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 8, 'y': 6, 'z': 20},
        guard: {'x': 7, 'y': 5, 'z': 20}, caster.id: {'x': 7, 'y': 4, 'z': 20},
        helper.id: {'x': 8, 'y': 4, 'z': 20}}
    combat.current_turn_index = next(i for i, row in enumerate(combat.turn_order)
        if row['character_id'] == carrier.id)
    combat.turn_states = {**combat.turn_states,
        carrier.id: {**get_turn_state(combat, carrier.id), 'action_used': False}}
    await db_session.commit()

    url = f'/game/combat/{session.id}'
    declare = {'entity_id': carrier.id, 'action_type': 'move', 'target_id': guard,
        'trigger': 'target_moves', 'move_to_x': 3, 'move_to_y': 6, 'combat_id': combat.id,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    declared = await native(client, url, '/ready-action', guest, declare)
    combat.current_turn_index = next(i for i, row in enumerate(combat.turn_order)
        if row['character_id'] == guard)
    await db_session.commit()

    move = {'entity_id': guard, 'combat_id': combat.id, 'to_x': 6, 'to_y': 5,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    ai_turn = decision = None
    if pay_counter:
        decision = AsyncMock(return_value={'action_type': 'dash', 'target_id': carrier.id,
            '_destination': {'x': 6, 'y': 6}, 'reason': 'Continue the patrol', '_planned': True})
        monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decision)
        monkeypatch.setattr('api.combat.ai_turn_attack.narrate_batch', AsyncMock(return_value=['']))
        ai_turn = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
        offered = await live(client, url, '/ai-turn', host, ai_turn)
        await db_session.refresh(combat)
        move = deepcopy(movement_frame(combat, guard, 0)['request'])
        assert move['to_x'] == 6 and move['to_y'] == 6
    else:
        offered = await live(client, url, '/move', host, move)
    assert offered['pending_movement'] and not get_turn_state(combat, guard).get('movement_used')
    prompt = offered['reaction_prompt']
    assert prompt['trigger'] == 'opportunity_attack_offer' and prompt['reactor_character_id'] == hero.id
    weapon = {'character_id': hero.id, 'target_id': guard, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'opportunity_attack'}
    hit = await live(client, url, '/reaction', host, weapon)
    prompt = hit['reaction_prompt']
    assert prompt['attack_source'] == 'opportunity' and prompt['attack_result']['d20'] == 16
    assert prompt['attack_result']['hit']
    queues[20].append(1)
    push = {'character_id': hero.id, 'target_id': guard, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'pushing_attack',
        'maneuver_distance_ft': 15}
    pushed = await live(client, url, '/reaction', host, push)
    assert pushed['pending_movement']
    attack, = pushed['movement_result']['opportunity_attacks']
    effect = attack['maneuver_effect']
    assert attack['attack_result'] == prompt['attack_result'] and attack['maneuver_damage']['total'] == 5
    assert effect['distance_ft'] == 5 and effect['path'] == [PUSH_STOP]
    assert effect['save']['d20'] == 1 and not effect['save']['success']
    assert sorted(rolls[-5:]) == sorted([(20, 16), (20, 1), (6, 3), (6, 4), (10, 5)])

    ready = (await live(client, url, '', guest))['turn_states'][carrier.id]['pending_ready_trigger']
    release = {'character_id': carrier.id, 'combat_id': combat.id, 'target_id': guard,
        'pending_reaction_id': ready['pending_reaction_id'], 'reaction_type': 'ready_move'}
    released = await live(client, url, '/reaction', guest, release)
    assert released['pending_movement']
    prompt = grouped_prompt(await live(client, url, '', host), caster, carrier, passenger)
    fall = fall_choice(caster, combat, prompt, [passenger])
    await native(client, url, '/reaction', guest, fall, status=403)
    paid = await live(client, url, '/reaction', host, fall)
    assert paid['reaction_prompt']['caster_id'] == guard
    await db_session.refresh(session)
    await db_session.refresh(combat)
    window, = windows(session).values()
    assert window.reactor_id == helper.id and window.cast_state['payment']['target_ids'] == [passenger.id]
    counter = {'character_id': helper.id, 'target_id': guard, 'combat_id': combat.id,
        'pending_reaction_id': window.reaction_id, 'reaction_type': 'counterspell', 'spell_slot_level': 3}
    assert not (await live(client, url, '', guest))['turn_states'][helper.id].get('pending_spell_reaction')

    commands = [('move', '/move', host, move), ('weapon', '/reaction', host, weapon),
        ('push', '/reaction', host, push), ('Ready', '/reaction', guest, release), ('Feather Fall', '/reaction', host, fall)]
    if ai_turn:
        commands.append(('AI turn', '/ai-turn', host, ai_turn))
    problems = []
    for label, route, headers, command in commands:
        raw = await client.post(url + route, headers=headers, json=command)
        result = raw.json()
        if raw.status_code != 200:
            problems.append((label, 'waiting', raw.status_code, result.get('detail')))
            continue
        if not all(result.get(flag) for flag in WAITING_FLAGS):
            problems.append((label, 'waiting flags', [result.get(flag) for flag in WAITING_FLAGS]))
        if label == 'Ready':
            if result.get('reaction_prompt'):
                problems.append((label, 'private prompt'))
            for row in (result.get('movement_result') or {}).get('opportunity_attacks', []):
                for entry in (row.get('maneuver_effect') or {}).get('ready_action_results', []):
                    if entry.get('reaction_prompt'):
                        problems.append((label, 'nested private prompt'))

    witness = None
    if pay_counter:
        await native(client, url, '/reaction', guest, counter, status=403)
        witness = await add_paid_counterspell(db_session, client, url, session, combat, helper, host, counter)
        commands.append(('Counterspell', '/reaction', host, counter))
        raw = await client.post(url + '/ai-turn', headers=host, json=ai_turn)
        after_counter = raw.json()
        if raw.status_code != 200:
            problems.append(('AI turn', 'after paid counter', raw.status_code, after_counter.get('detail')))
        else:
            assert after_counter['reaction_prompt']['caster_id'] == BACKUP
            assert await live(client, url, '/ai-turn', host, ai_turn) == after_counter
    await db_session.refresh(combat)
    positions = deepcopy(combat.entity_positions)
    assert positions[guard] == PUSH_STOP
    assert positions[carrier.id] == CARRIER_DROP and positions[passenger.id] == PASSENGER_DROP
    for actor, depth, source in ((guard, 0, None), (guard, 1, 'movement_hit'), (carrier.id, 2, 'ready')):
        assert (movement_frame(combat, actor, depth).get('source') or {}).get('kind') == source
    dice = list(rolls)
    await finish_combat_clock(db_session, session, combat)
    ready_resolved = get_turn_state(combat, carrier.id)['ready_action_resolved']
    for label, actor, depth in (('move', guard, 0), ('push', guard, 1), ('Ready', carrier.id, 2)):
        if movement_frame(combat, actor, depth) is not None:
            problems.append((label, 'closed frame remained'))
    assert combat.entity_positions == positions
    assert not get_turn_state(combat, guard).get('movement_used')
    assert all(get_turn_state(combat, actor.id).get('reaction_used') for actor in (hero, carrier, caster))
    assert bool(get_turn_state(combat, helper.id).get('reaction_used')) is pay_counter
    if witness:
        assert not get_turn_state(combat, witness.id).get('reaction_used')
    await db_session.delete(combat)
    await db_session.commit()

    assert await native(client, url, '/ready-action', guest, declare) == declared
    results = {}
    for label, route, headers, command in commands:
        raw = await client.post(url + route, headers=headers, json=command)
        result = raw.json()
        if raw.status_code != 200:
            problems.append((label, 'closed', raw.status_code, result.get('detail')))
            continue
        results[label] = result
        assert await live(client, url, route, headers, command) == result
        if not result.get('combat_over') or any(result.get(flag) for flag in (*WAITING_FLAGS, 'reaction_prompt')):
            problems.append((label, 'closed flags', {flag: result.get(flag) for flag in ('combat_over', *WAITING_FLAGS)}))

    await native(client, url, '/reaction', guest, fall, status=403)
    for actor in (hero, carrier, caster, passenger, helper, session):
        await db_session.refresh(actor)
    assert not session.combat_active and not windows(session)
    assert carrier.hp_current == passenger.hp_current == 30
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert caster.spell_slots == {'1st': 1} and helper.spell_slots.get('3rd', 0) == (0 if pay_counter else 1)
    assert {enemy['id']: enemy['spell_slots'].get('3rd', 0) for enemy in session.game_state['enemies']} == (
        {guard: 0, BACKUP: 0} if pay_counter else {guard: 0})
    assert next(enemy['hp_current'] for enemy in session.game_state['enemies'] if enemy['id'] == guard) == 100 - attack['damage']
    assert rolls == dice and not any(queues.values())
    if decision:
        assert decision.await_count == 1
        await native(client, url, '/ai-turn', guest, ai_turn, status=403)
    if problems:
        pytest.fail(str(problems), pytrace=False)

    for label, response in results.items():
        assert_closed(response, positions)
        closed_move = response if label == 'move' else response.get('movement_result')
        if label == 'AI turn' and closed_move is None:
            closed_move = results['move']
            assert response['opportunity_attacks'] == closed_move['opportunity_attacks']
        assert_closed(closed_move, positions)
        closed_attack, = closed_move['opportunity_attacks']
        assert closed_attack['damage'] == attack['damage']
        assert closed_attack['attack_result'] == attack['attack_result']
        assert closed_attack['maneuver_damage'] == attack['maneuver_damage']
        closed_push = closed_attack['maneuver_effect']
        assert closed_push['path'] == [PUSH_STOP] and closed_push['distance_ft'] == 5
        assert not closed_push.get('pending_movement') and not closed_push.get('reaction_prompt')
        ready_move, = closed_push['ready_action_results']
        for entry in (ready_resolved, ready_move):
            assert entry['path'] == [{'x': 4, 'y': 6}] and entry['distance_ft'] == 5
            assert entry['movement_stop']['reason'] == 'combat_ended'
            assert not entry.get('pending_movement') and not entry.get('reaction_prompt')
    effect = results['Feather Fall']['reaction_effect']
    assert effect['target_ids'] == [passenger.id] and effect['outcome'] == 'cancelled'
    assert effect['feather_fall_descents'] == []
    if pay_counter:
        assert results['Counterspell']['reaction_effect'] == effect
