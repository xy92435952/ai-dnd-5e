"""Actual arrivals suspend and restore the complete ordinary/Ready movement chain."""
from copy import deepcopy
from uuid import uuid4
import asyncio
import importlib

import pytest

from services.combat_death_save_service import turn_token
from services.combat_ready_action_service import build_ready_move_payload
from services.combat_turn_state_service import DEFAULT_TURN_STATE
from tests.integration.test_banishment_return_reaction_moves import setup as setup_reaction
from tests.integration.test_battle_master_maneuvering import maneuver_battle, trip_battle, battle  # noqa: F401
from tests.integration.test_indomitable_hazards import choice

pytestmark = pytest.mark.integration


async def setup(client, db, fixture, *, mode='opportunity', concentration=False):
    session, combat, hero, ally, headers, *_ = fixture
    url, passenger = await setup_reaction(client, db, fixture, mode=mode,
        concentration=concentration, defer_hit=True)
    combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 10, 'y': 2}, 'target': {'x': 19, 'y': 11}}
    state = deepcopy(combat.turn_states[ally.id])
    state.update(reaction_used=False, ready_action=build_ready_move_payload(actor_id=ally.id, actor_name=ally.name,
        target_id=hero.id, target_name=hero.name, move_from=combat.entity_positions[ally.id],
        move_to={'x': 3, 'y': 6}, move_distance=2))
    combat.turn_states = {**combat.turn_states, ally.id: {**DEFAULT_TURN_STATE, **state},
        hero.id: {**DEFAULT_TURN_STATE, **combat.turn_states[hero.id]}}
    await db.commit()
    body = {'entity_id': hero.id, 'to_x': 10, 'to_y': 4, 'combat_id': str(combat.id),
        'request_id': str(uuid4()), 'expected_turn_token': turn_token(combat)}
    return url, body, passenger


@pytest.mark.parametrize('mode', ['opportunity', 'ready', 'hazard'])
@pytest.mark.parametrize('concentration', [False, True])
async def test_nested_ready_waits_for_actual_return_before_both_routes_continue(client, db_session,
        maneuver_battle, combat_server_dice, mode, concentration):
    session, combat, hero, ally, headers, *_ = maneuver_battle
    url, body, passenger = await setup(client, db_session, maneuver_battle, mode=mode, concentration=concentration)
    combat_server_dice(d20=[1, 1] if mode == 'hazard' else [15, 1, 1], damage=[6, 5])
    start = await client.post(url+'/move', headers=headers, json=body)
    assert start.status_code == 200, start.text
    release = {**choice(ally, combat, start.json()['reaction_prompt'], 'ready_move'), 'target_id': hero.id}
    released = await client.post(url+'/reaction', headers=headers, json=release)
    assert released.status_code == 200, released.text
    current, commands = released.json(), [release]
    if concentration:
        command = choice(ally, combat, current['reaction_prompt'], 'decline')
        commands.append(command)
        response = await client.post(url+'/reaction', headers=headers, json=command)
        assert response.status_code == 200, response.text
        current = response.json()
    assert current['reaction_prompt']['reactor_character_id'] == passenger.id, current
    assert all(key not in str(current) for key in ('return_checkpoint', 'nested_frames', '_movement_return_after'))
    await db_session.refresh(combat)
    assert combat.entity_positions[hero.id] == {'x': 10, 'y': 3}
    assert combat.entity_positions[ally.id] == {'x': 5 if mode == 'opportunity' else 4, 'y': 6}
    arrival = choice(passenger, combat, current['reaction_prompt'], 'decline')
    commands.append(arrival)
    done = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    assert not done.json()['pending_movement'], done.text
    root = await client.post(url+'/move', headers=headers, json=body)
    assert root.status_code == 200 and not root.json()['pending_movement'], root.text
    assert root.json()['entity_positions'][hero.id] == {'x': 10, 'y': 4}
    assert root.json()['entity_positions'][ally.id] == {'x': 3, 'y': 6}
    ready = root.json()['ready_action_results'][0]
    assert ready['distance_ft'] == 10 and ready['cost_ft'] == 10
    assert not ready['pending_movement'] and not ready.get('reaction_prompt')
    for command in commands:
        replay = await client.post(url+'/reaction', headers=headers, json=command)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
        assert not replay.json()['reaction_prompt'], replay.text
    for row in (hero, ally, passenger, combat):
        await db_session.refresh(row)
    assert ally.hp_current == 24 and passenger.hp_current == 55
    assert combat.turn_states[ally.id]['reaction_used']
    assert combat.turn_states[ally.id]['movement_used'] == 25
    assert combat.turn_states[hero.id]['movement_used'] == 2
    assert not any(state.get('pending_movement_continuation') for state in combat.turn_states.values())


@pytest.mark.parametrize('stage', ['move', 'release', 'concentration', 'return'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_nested_return_transaction_faults_preserve_paid_frames(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, stage, after_commit):
    _, combat, hero, ally, headers, *_ = maneuver_battle
    url, body, passenger = await setup(client, db_session, maneuver_battle, concentration=True)
    commands = []
    current = None
    for phase in ('move', 'release', 'concentration', 'return'):
        if phase == 'move':
            path, payload = '/move', body
        else:
            actor = passenger if phase == 'return' else ally
            payload = choice(actor, combat, current['reaction_prompt'], 'ready_move' if phase == 'release' else 'decline')
            if phase == 'release':
                payload['target_id'] = hero.id
            path = '/reaction'
        commands.append((path, payload))
        module = importlib.import_module({'move': 'api.combat.movement', 'release': 'services.state_revision_service',
            'concentration': 'services.combat_reaction_move_continuation_service', 'return': 'services.state_revision_service'}[phase])
        commit = module.commit_revisioned
        async def fault(db, session, **options):
            from services.state_revision_service import COMBAT_BATCH_KEY
            if db.sync_session.info.get(COMBAT_BATCH_KEY):
                return await commit(db, session, **options)
            if after_commit:
                await commit(db, session, **options)
            raise RuntimeError('nested arrival commit fault')
        combat_server_dice(d20=[15, 1, 1] if phase == 'release' else [1], damage=[6, 5] if phase == 'release' else [5])
        if phase == stage:
            monkeypatch.setattr(module, 'commit_revisioned', fault)
            with pytest.raises(RuntimeError, match='nested arrival commit fault'):
                await client.post(url+path, headers=headers, json=payload)
            monkeypatch.setattr(module, 'commit_revisioned', commit)
            if not after_commit:
                combat_server_dice(d20=[15, 1, 1] if phase == 'release' else [1], damage=[6, 5] if phase == 'release' else [5])
        one, two = await asyncio.gather(*(client.post(url+path, headers=headers, json=payload) for _ in range(2)))
        assert one.status_code == two.status_code == 200, (one.text, two.text)
        assert one.json() == two.json()
        current = one.json()
    for path, payload in commands:
        replay = await client.post(url+path, headers=headers, json=payload)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
        assert not replay.json()['reaction_prompt']
        assert replay.json()['entity_positions'][ally.id] == {'x': 3, 'y': 6}
    for row in (ally, passenger, combat):
        await db_session.refresh(row)
    assert ally.hp_current == 24 and passenger.hp_current == 55
    assert combat.turn_states[ally.id]['movement_used'] == 25 and combat.turn_states[ally.id]['reaction_used']
    assert combat.turn_states[hero.id]['movement_used'] == 2


async def test_same_creature_inner_ready_and_outer_route_survive_return(client, db_session,
        maneuver_battle, combat_server_dice):
    _, combat, hero, ally, headers, *_ = maneuver_battle
    url, _, passenger = await setup(client, db_session, maneuver_battle, mode='hazard')
    combat.current_turn_index = next(i for i, row in enumerate(combat.turn_order) if row['character_id'] == ally.id)
    def held(actor, target, destination):
        return build_ready_move_payload(actor_id=actor.id, actor_name=actor.name, target_id=target.id,
            target_name=target.name, move_from=combat.entity_positions[actor.id], move_to=destination, move_distance=2)
    combat.turn_states = {**combat.turn_states,
        hero.id: {**DEFAULT_TURN_STATE, 'ready_action': held(hero, ally, {'x': 10, 'y': 4})},
        ally.id: {**DEFAULT_TURN_STATE, 'ready_action': held(ally, hero, {'x': 4, 'y': 4})}}
    grid = deepcopy(combat.grid_data)
    grid['4_5'] = grid.pop('4_6')
    combat.grid_data = grid
    await db_session.commit()
    body = {'entity_id': ally.id, 'to_x': 3, 'to_y': 6, 'combat_id': str(combat.id),
        'request_id': str(uuid4()), 'expected_turn_token': turn_token(combat)}
    combat_server_dice(d20=[1, 1], damage=[6, 5])
    first = await client.post(url+'/move', headers=headers, json=body)
    assert first.status_code == 200, first.text
    commands = []
    current = first.json()
    for actor, target in ((hero, ally), (ally, hero)):
        release = {**choice(actor, combat, current['reaction_prompt'], 'ready_move'), 'target_id': target.id}
        commands.append(release)
        response = await client.post(url+'/reaction', headers=headers, json=release)
        assert response.status_code == 200, response.text
        current = response.json()
    assert current['reaction_prompt']['reactor_character_id'] == passenger.id, current
    await db_session.refresh(combat)
    saved = combat.grid_data['_banishment_return_command']['nested_frames']
    assert [(item['owner_id'], item['frame'].get('depth', 0)) for item in saved] == [(ally.id, 2), (hero.id, 1), (ally.id, 0)]
    arrival = choice(passenger, combat, current['reaction_prompt'], 'decline')
    commands.append(arrival)
    done = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    root = await client.post(url+'/move', headers=headers, json=body)
    assert root.status_code == 200, root.text
    assert root.json()['movement_stop']['reason'] == 'displaced'
    assert root.json()['entity_positions'][ally.id] == {'x': 4, 'y': 4}
    assert root.json()['entity_positions'][hero.id] == {'x': 10, 'y': 4}
    for command in commands:
        replay = await client.post(url+'/reaction', headers=headers, json=command)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
        assert not replay.json()['reaction_prompt']
    for row in (combat, ally, passenger):
        await db_session.refresh(row)
    assert ally.hp_current == 24 and passenger.hp_current == 55
    assert combat.turn_states[ally.id]['movement_used'] == 1
    assert combat.turn_states[hero.id]['reaction_used'] and combat.turn_states[ally.id]['reaction_used']
    assert all(not state.get('pending_movement_continuation') for state in combat.turn_states.values())


async def test_arrival_ready_defense_finishes_before_restoring_nested_routes(client, db_session,
        maneuver_battle, combat_server_dice):
    from services.combat_ready_action_service import build_ready_attack_payload
    session, combat, hero, ally, headers, *_ = maneuver_battle
    url, body, passenger = await setup(client, db_session, maneuver_battle)
    guard = deepcopy(next(enemy for enemy in session.game_state['enemies'] if enemy['id'] == 'guard'))
    guard.update(id='arrival-guard', name='Arrival guard')
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], guard]}
    combat.entity_positions = {**combat.entity_positions, guard['id']: {'x': 11, 'y': 8}}
    combat.turn_order = [*combat.turn_order, {'character_id': guard['id'], 'is_enemy': True}]
    combat.turn_states = {**combat.turn_states, guard['id']: {'ready_action': build_ready_attack_payload(
        actor_id=guard['id'], actor_name=guard['name'], target_id=passenger.id, target_name=passenger.name, is_ranged=False)}}
    passenger.known_spells, passenger.spell_slots = ['Shield'], {'1st': 1}
    passenger.derived = {**passenger.derived, 'ac': 12}
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1], damage=[6, 5])
    start = await client.post(url+'/move', headers=headers, json=body)
    assert start.status_code == 200, start.text
    release = {**choice(ally, combat, start.json()['reaction_prompt'], 'ready_move'), 'target_id': hero.id}
    released = await client.post(url+'/reaction', headers=headers, json=release)
    assert released.status_code == 200, released.text
    arrival = choice(passenger, combat, released.json()['reaction_prompt'], 'decline')
    combat_server_dice(d20=[7], damage=[3])
    ready = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert ready.status_code == 200 and ready.json()['reaction_prompt']['reactor_character_id'] == passenger.id, ready.text
    assert ready.json()['entity_positions'][ally.id] == {'x': 5, 'y': 6}
    shield = {**choice(passenger, combat, ready.json()['reaction_prompt'], 'shield'), 'target_id': guard['id']}
    done = await client.post(url+'/reaction', headers=headers, json=shield)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    for path, command in [('/move', body), *[('/reaction', item) for item in (release, arrival, shield)]]:
        replay = await client.post(url+path, headers=headers, json=command)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
        assert not replay.json()['reaction_prompt']
    await db_session.refresh(passenger)
    assert passenger.hp_current == 55 and passenger.spell_slots['1st'] == 0


async def test_nested_return_follows_current_root_and_reactor_control_without_private_frames(client,
        db_session, maneuver_battle, combat_server_dice, monkeypatch):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, combat, hero, ally, headers, *_ = maneuver_battle
    url, body, passenger = await setup(client, db_session, maneuver_battle)
    guest = User(id=str(uuid4()), username=f'nested-return-{uuid4()}', password_hash='unused')
    db_session.add(guest)
    now = datetime.utcnow()
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    passenger.is_player = False
    set_character_control(session, passenger, user_id=hero.user_id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id,
        character_id=hero.id, role='host', last_seen_at=now), SessionMember(session_id=session.id,
        user_id=guest.id, role='player', last_seen_at=now)])
    await db_session.commit()
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    combat_server_dice(d20=[15, 1, 1], damage=[6, 5])
    start = await client.post(url+'/move', headers=headers, json=body)
    assert start.status_code == 200, start.text
    release = {**choice(ally, combat, start.json()['reaction_prompt'], 'ready_move'), 'target_id': hero.id}
    released = await client.post(url+'/reaction', headers=headers, json=release)
    assert released.status_code == 200, released.text
    arrival = choice(passenger, combat, released.json()['reaction_prompt'], 'decline')
    assert (await client.post(url+'/reaction', headers=guest_headers, json=arrival)).status_code == 403
    await db_session.refresh(session)
    set_character_control(session, hero, user_id=guest.id)
    set_character_control(session, passenger, user_id=guest.id)
    await db_session.commit()
    assert (await client.post(url+'/move', headers=headers, json=body)).status_code == 403
    assert (await client.post(url+'/reaction', headers=headers, json=arrival)).status_code == 403
    private = await client.get(url, headers=headers)
    visible = await client.get(url, headers=guest_headers)
    assert private.status_code == visible.status_code == 200
    done = await client.post(url+'/reaction', headers=guest_headers, json=arrival)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    final = await client.post(url+'/move', headers=guest_headers, json=body)
    assert final.status_code == 200 and final.json()['entity_positions'][hero.id] == {'x': 10, 'y': 4}, final.text
    packets = [call.args[2] for call in sent.await_args_list]
    assert packets and any(packet.get('banishment_return') for packet in packets)
    def fields(value):
        if isinstance(value, list):
            return set().union(*(fields(item) for item in value))
        if isinstance(value, dict):
            return set(value).union(*(fields(item) for item in value.values()))
        return set()
    for packet in [released.json(), private.json(), visible.json(), done.json(), final.json(), *packets]:
        hidden = fields(packet) & {'nested_frames', 'after_damage', 'outer_frames',
            '_movement_return_after', '_banishment_return_command'}
        assert not hidden, hidden
        assert 'return_checkpoint' not in str(packet)


@pytest.mark.parametrize('objective', [False, True])
async def test_nested_return_finishes_both_routes_before_combat_cleanup(client, db_session,
        maneuver_battle, combat_server_dice, objective):
    session, combat, hero, ally, headers, *_ = maneuver_battle
    url, body, passenger = await setup(client, db_session, maneuver_battle, mode='hazard')
    if objective:
        combat.round_number = 2
        body['expected_turn_token'] = turn_token(combat)
        combat.grid_data = {**combat.grid_data, '_authored_objective': {'scene_id': 'nested-return',
            'participant_ids': [hero.id], 'reward_content': {'key_rewards': ['20 gp']},
            'definition': {'id': 'hold', 'title': '守住出口', 'kind': 'hold_rounds', 'rounds': 1,
                'resolution': 'automatic', 'reward_ids': ['loot_gold_0']}}}
    else:
        session.game_state = {**session.game_state,
            'enemies': [{**enemy, 'hp_current': 0} for enemy in session.game_state['enemies']]}
    await db_session.commit()
    combat_server_dice(d20=[1, 1], damage=[6, 5])
    start = await client.post(url+'/move', headers=headers, json=body)
    assert start.status_code == 200, start.text
    release = {**choice(ally, combat, start.json()['reaction_prompt'], 'ready_move'), 'target_id': hero.id}
    released = await client.post(url+'/reaction', headers=headers, json=release)
    assert released.status_code == 200 and released.json()['reaction_prompt']['reactor_character_id'] == passenger.id, released.text
    await db_session.refresh(session)
    assert session.combat_active and not released.json()['combat_over']
    arrival = choice(passenger, combat, released.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert done.status_code == 200 and done.json()['combat_over'], done.text
    assert done.json()['outcome'] == ('objective_success' if objective else 'victory')
    for path, payload in [('/move', body), ('/reaction', release), ('/reaction', arrival)]:
        replay = await client.post(url+path, headers=headers, json=payload)
        assert replay.status_code == 200 and replay.json()['combat_over'], replay.text
        assert not replay.json()['pending_movement'] and not replay.json()['reaction_prompt']
        assert replay.json()['entity_positions'][hero.id] == {'x': 10, 'y': 4}
        assert replay.json()['entity_positions'][ally.id] == {'x': 3, 'y': 6}
    await db_session.refresh(session)
    if objective:
        assert session.game_state['last_encounter_result']['reward_ids'] == ['loot_gold_0']
    saved = deepcopy(session.game_state)
    assert (await client.post(url+'/reaction', headers=headers, json=arrival)).json() == done.json()
    await db_session.refresh(session)
    assert session.game_state == saved


async def test_two_ready_attacks_on_nested_route_do_not_overtake_actual_return(client, db_session,
        maneuver_battle, combat_server_dice):
    session, combat, hero, ally, headers, *_ = maneuver_battle
    url, body, passenger = await setup(client, db_session, maneuver_battle, mode='ready')
    guard = deepcopy(next(enemy for enemy in session.game_state['enemies'] if enemy['id'] == 'guard'))
    guard.update(id='guard2', name='Second guard')
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], guard]}
    combat.entity_positions = {**combat.entity_positions, 'guard2': {'x': 3, 'y': 7}}
    combat.turn_order = [*combat.turn_order, {'character_id': 'guard2', 'is_enemy': True}]
    held = deepcopy(combat.turn_states['guard'])
    held['ready_action'].update(actor_id='guard2', actor_name=guard['name'])
    combat.turn_states = {**combat.turn_states, 'guard2': held}
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1], damage=[6, 5])
    start = await client.post(url+'/move', headers=headers, json=body)
    assert start.status_code == 200, start.text
    release = {**choice(ally, combat, start.json()['reaction_prompt'], 'ready_move'), 'target_id': hero.id}
    released = await client.post(url+'/reaction', headers=headers, json=release)
    assert released.status_code == 200, released.text
    assert released.json()['reaction_prompt']['reactor_character_id'] == passenger.id
    await db_session.refresh(combat)
    assert not combat.turn_states['guard2'].get('reaction_used')
    combat_server_dice(d20=[15], damage=[4])
    arrival = choice(passenger, combat, released.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    for row in (combat, ally, passenger):
        await db_session.refresh(row)
    assert combat.turn_states['guard2']['reaction_used']
    assert ally.hp_current == 20 and passenger.hp_current == 55
