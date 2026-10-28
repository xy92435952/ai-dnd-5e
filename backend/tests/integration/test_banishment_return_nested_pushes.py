"""Nested Ready movement belongs to the original paid push across arrivals."""
import asyncio
import importlib
from copy import deepcopy

import pytest

from tests.integration.test_banishment_return_nested_maneuvers import setup as setup_nested
from tests.integration.test_battle_master_maneuvering import maneuver_battle, trip_battle, battle  # noqa: F401
from tests.integration.test_pushing_indomitable_hazards import pushing_battle, prepare_hit  # noqa: F401
from tests.integration.test_indomitable_hazards import choice

pytestmark = pytest.mark.integration


async def setup(client, db, fixture, dice, *, mode='opportunity', concentration=False):
    async def prepare(client, fixture):
        damage = await prepare_hit(client, fixture, dice)
        return fixture[-2], damage, damage, {}
    url, damage, _, _, runner, passenger = await setup_nested(client, db, fixture,
        mode=mode, concentration=concentration, pay_attack=prepare)
    return url, damage, runner, passenger


@pytest.mark.parametrize('mode', ['opportunity', 'ready', 'hazard'])
@pytest.mark.parametrize('concentration', [False, True])
async def test_push_waits_for_nested_ready_return_then_resumes_original_hit(client, db_session,
        pushing_battle, combat_server_dice, mode, concentration):
    session, combat, hero, ward, headers, *_ = pushing_battle
    url, damage, runner, passenger = await setup(client, db_session, pushing_battle, combat_server_dice,
        mode=mode, concentration=concentration)
    combat_server_dice(d20=[15], damage=[3])
    start = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert start.status_code == 200, start.text
    initial = start.json()
    release = {**choice(runner, combat, initial['reaction_prompt'], 'ready_move'), 'target_id': ward.id}
    combat_server_dice(d20=[1, 1] if mode == 'hazard' else [15, 1, 1], damage=[6, 5])
    released = await client.post(url+'/reaction', headers=headers, json=release)
    assert released.status_code == 200, released.text
    current, commands = released.json(), [release]
    if concentration:
        answer = choice(runner, combat, current['reaction_prompt'], 'decline')
        commands.append(answer)
        response = await client.post(url+'/reaction', headers=headers, json=answer)
        assert response.status_code == 200, response.text
        current = response.json()
    assert current['reaction_prompt']['reactor_character_id'] == passenger.id, current
    await db_session.refresh(combat)
    assert current['return_attack'] and current['pending_movement']
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 7}
    assert combat.entity_positions[runner.id] == {'x': 10 if mode == 'opportunity' else 9, 'y': 2}
    assert len(combat.grid_data['_banishment_return_command']['nested_frames']) == 2
    arrival = choice(passenger, combat, current['reaction_prompt'], 'decline')
    commands.append(arrival)
    done = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert done.status_code == 200 and not done.json()['reaction_prompt'] and not done.json()['pending_movement'], done.text
    for path, body in [('/damage-roll', damage), *[('/reaction', item) for item in commands]]:
        replay = await client.post(url+path, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['pending_movement'] and not replay.json()['reaction_prompt'], replay.text
        assert replay.json()['maneuver_effect']['distance_ft'] == 15
        assert replay.json()['entity_positions'][ward.id] == {'x': 5, 'y': 9}
        assert replay.json()['entity_positions'][runner.id] == {'x': 8, 'y': 2}
        assert all(key not in str(replay.json()) for key in ('return_checkpoint', 'nested_frames', 'push_nested_receipts'))
        if path == '/damage-roll':
            assert replay.json()['damage_rolls'] == initial['damage_rolls']
            assert replay.json()['total_damage'] == initial['total_damage']
    for row in (hero, ward, runner, passenger, combat):
        await db_session.refresh(row)
    assert ward.hp_current == 100 - initial['total_damage']
    assert runner.hp_current == 24 and passenger.hp_current == 55
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[ward.id]['movement_used'] == 3
    assert combat.turn_states[runner.id]['reaction_used'] and combat.turn_states[runner.id]['movement_used'] == 0
    assert not any(state.get('pending_movement_continuation') or state.get('pending_active_aftermath')
        for state in combat.turn_states.values())


@pytest.mark.parametrize('hazard', [False, True])
async def test_nested_push_automatic_return_finishes_without_a_stale_choice(client, db_session,
        pushing_battle, combat_server_dice, hazard):
    _, combat, hero, ward, headers, *_ = pushing_battle
    url, damage, runner, passenger = await setup(client, db_session, pushing_battle, combat_server_dice, mode='hazard')
    passenger.class_resources = {**passenger.class_resources, 'indomitable_remaining': 0}
    if not hazard:
        combat.grid_data = {key: value for key, value in combat.grid_data.items() if key != '14_8'}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    first = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert first.status_code == 200, first.text
    release = {**choice(runner, combat, first.json()['reaction_prompt'], 'ready_move'), 'target_id': ward.id}
    combat_server_dice(d20=[1, 1], damage=[6, 5])
    done = await client.post(url+'/reaction', headers=headers, json=release)
    assert done.status_code == 200 and not done.json()['pending_movement'] and not done.json()['reaction_prompt'], done.text
    for path, body in [('/damage-roll', damage), ('/reaction', release)]:
        replay = await client.post(url+path, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
        assert replay.json()['maneuver_effect']['distance_ft'] == 15
        assert replay.json()['entity_positions'][runner.id] == {'x': 8, 'y': 2}
    for row in (hero, runner, passenger):
        await db_session.refresh(row)
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert runner.hp_current == 24 and passenger.hp_current == (55 if hazard else 60)


@pytest.mark.parametrize('shield', [False, True])
async def test_nested_push_hands_back_new_ready_or_finishes_arrival_shield(client, db_session,
        pushing_battle, combat_server_dice, shield):
    from services.combat_ready_action_service import build_ready_attack_payload, build_ready_move_payload
    session, combat, hero, ward, headers, *_ = pushing_battle
    url, damage, runner, passenger = await setup(client, db_session, pushing_battle, combat_server_dice)
    if shield:
        guard = deepcopy(next(enemy for enemy in session.game_state['enemies'] if enemy['id'] == 'guard'))
        guard.update(id='arrival-guard', name='Arrival guard')
        session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], guard]}
        combat.entity_positions = {**combat.entity_positions, guard['id']: {'x': 15, 'y': 8}}
        combat.turn_order = [*combat.turn_order, {'character_id': guard['id'], 'is_enemy': True}]
        combat.turn_states = {**combat.turn_states, guard['id']: {'ready_action': build_ready_attack_payload(
            actor_id=guard['id'], actor_name=guard['name'], target_id=passenger.id, target_name=passenger.name, is_ranged=False)}}
        passenger.known_spells, passenger.spell_slots = ['Shield'], {'1st': 1}
        passenger.derived = {**passenger.derived, 'ac': 12}
    else:
        combat.turn_states = {**combat.turn_states,
            'target': {**combat.turn_states.get('target', {}), 'reaction_used': True},
            hero.id: {**combat.turn_states[hero.id], 'reaction_used': False,
                'ready_action': build_ready_move_payload(actor_id=hero.id, actor_name=hero.name, target_id=runner.id,
                    target_name=runner.name, move_from=combat.entity_positions[hero.id], move_to={'x': 3, 'y': 5}, move_distance=2)}}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    first = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert first.status_code == 200, first.text
    release = {**choice(runner, combat, first.json()['reaction_prompt'], 'ready_move'), 'target_id': ward.id}
    combat_server_dice(d20=[15, 1, 1], damage=[6, 5])
    waiting = await client.post(url+'/reaction', headers=headers, json=release)
    assert waiting.status_code == 200, waiting.text
    arrival = choice(passenger, combat, waiting.json()['reaction_prompt'], 'decline')
    combat_server_dice(d20=[7], damage=[3])
    next_choice = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert next_choice.status_code == 200 and next_choice.json()['pending_movement'], next_choice.text
    expected_actor = passenger if shield else hero
    assert next_choice.json()['reaction_prompt']['reactor_character_id'] == expected_actor.id, next_choice.text
    assert next_choice.json()['entity_positions'][ward.id] == {'x': 5, 'y': 7}
    finish = {**choice(expected_actor, combat, next_choice.json()['reaction_prompt'], 'shield' if shield else 'ready_move'),
        'target_id': 'arrival-guard' if shield else runner.id}
    done = await client.post(url+'/reaction', headers=headers, json=finish)
    assert done.status_code == 200 and not done.json()['reaction_prompt'] and not done.json()['pending_movement'], done.text
    for path, body in [('/damage-roll', damage), *[('/reaction', item) for item in (release, arrival, finish)]]:
        replay = await client.post(url+path, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['pending_movement'] and not replay.json()['reaction_prompt'], replay.text
        assert replay.json()['entity_positions'][ward.id] == {'x': 5, 'y': 9}
        assert replay.json()['entity_positions'][runner.id] == {'x': 8, 'y': 2}
    await db_session.refresh(passenger)
    assert passenger.hp_current == 55
    if shield:
        assert passenger.spell_slots['1st'] == 0


async def test_nested_push_current_controllers_and_private_http_ws(client, db_session,
        pushing_battle, combat_server_dice, monkeypatch):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, combat, hero, ward, headers, *_ = pushing_battle
    url, damage, runner, passenger = await setup(client, db_session, pushing_battle, combat_server_dice)
    guest = User(id=str(uuid4()), username=f'nested-push-{uuid4()}', password_hash='unused')
    db_session.add(guest)
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    now = datetime.utcnow()
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id,
        character_id=hero.id, role='host', last_seen_at=now), SessionMember(session_id=session.id,
        user_id=guest.id, role='player', last_seen_at=now)])
    await db_session.commit()
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    combat_server_dice(d20=[15], damage=[3])
    first = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert first.status_code == 200, first.text
    release = {**choice(runner, combat, first.json()['reaction_prompt'], 'ready_move'), 'target_id': ward.id}
    combat_server_dice(d20=[15, 1, 1], damage=[6, 5])
    waiting = await client.post(url+'/reaction', headers=headers, json=release)
    assert waiting.status_code == 200, waiting.text
    arrival = choice(passenger, combat, waiting.json()['reaction_prompt'], 'decline')
    assert (await client.post(url+'/reaction', headers=guest_headers, json=arrival)).status_code == 403
    await db_session.refresh(session)
    for actor in (hero, passenger):
        set_character_control(session, actor, user_id=guest.id)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=headers, json=arrival)).status_code == 403
    assert (await client.post(url+'/damage-roll', headers=headers, json=damage)).status_code == 403
    private = await client.get(url, headers=headers)
    visible = await client.get(url, headers=guest_headers)
    assert private.status_code == visible.status_code == 200
    done = await client.post(url+'/reaction', headers=guest_headers, json=arrival)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    final = await client.post(url+'/damage-roll', headers=guest_headers, json=damage)
    assert final.status_code == 200 and final.json()['entity_positions'][ward.id] == {'x': 5, 'y': 9}, final.text
    packets = [call.args[2] for call in sent.await_args_list]
    assert packets and any(packet.get('banishment_return') for packet in packets)
    def fields(value):
        if isinstance(value, list):
            return set().union(*(fields(item) for item in value))
        if isinstance(value, dict):
            return set(value).union(*(fields(item) for item in value.values()))
        return set()
    for packet in [waiting.json(), private.json(), visible.json(), done.json(), final.json(), *packets]:
        hidden = fields(packet) & {'nested_frames', 'after_damage', 'outer_frames', 'push_nested_receipts',
            '_movement_return_after', '_banishment_return_command'}
        assert not hidden, hidden
        assert 'return_checkpoint' not in str(packet)


@pytest.mark.parametrize('objective', [False, True])
async def test_nested_push_cleanup_and_deleted_combat_replay(client, db_session,
        pushing_battle, combat_server_dice, objective):
    from services.combat_death_save_service import turn_token
    session, combat, hero, ward, headers, *_ = pushing_battle
    if objective:
        combat.round_number = 2
        pushing_battle[-1]['expected_turn_token'] = turn_token(combat)
    url, damage, runner, passenger = await setup(client, db_session, pushing_battle, combat_server_dice, mode='hazard')
    if objective:
        combat.grid_data = {**combat.grid_data, '_authored_objective': {'scene_id': 'nested-push',
            'participant_ids': [hero.id], 'reward_content': {'key_rewards': ['20 gp']},
            'definition': {'id': 'hold', 'title': '守住出口', 'kind': 'hold_rounds', 'rounds': 1,
                'resolution': 'automatic', 'reward_ids': ['loot_gold_0']}}}
    else:
        session.game_state = {**session.game_state,
            'enemies': [{**enemy, 'hp_current': 0} for enemy in session.game_state['enemies']]}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    first = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert first.status_code == 200, first.text
    release = {**choice(runner, combat, first.json()['reaction_prompt'], 'ready_move'), 'target_id': ward.id}
    combat_server_dice(d20=[1, 1], damage=[6, 5])
    waiting = await client.post(url+'/reaction', headers=headers, json=release)
    assert waiting.status_code == 200 and not waiting.json()['combat_over'], waiting.text
    assert waiting.json()['reaction_prompt']['reactor_character_id'] == passenger.id
    arrival = choice(passenger, combat, waiting.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert done.status_code == 200 and done.json()['combat_over'], done.text
    assert done.json()['outcome'] == ('objective_success' if objective else 'victory')
    for path, body in [('/damage-roll', damage), ('/reaction', release), ('/reaction', arrival)]:
        replay = await client.post(url+path, headers=headers, json=body)
        assert replay.status_code == 200 and replay.json()['combat_over'], replay.text
        assert not replay.json()['pending_movement'] and not replay.json()['reaction_prompt']
        assert replay.json()['entity_positions'][ward.id] == {'x': 5, 'y': 9}
        assert replay.json()['entity_positions'][runner.id] == {'x': 8, 'y': 2}
    await db_session.refresh(session)
    saved = deepcopy(session.game_state)
    if objective:
        assert saved['last_encounter_result']['reward_ids'] == ['loot_gold_0']
    assert (await client.post(url+'/reaction', headers=headers, json=arrival)).json() == done.json()
    await db_session.refresh(session)
    assert session.game_state == saved


@pytest.mark.parametrize('stage', ['damage', 'release', 'concentration', 'return'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_nested_push_actual_commit_faults_preserve_original_dice_and_costs(client, db_session,
        pushing_battle, combat_server_dice, monkeypatch, stage, after_commit):
    _, combat, hero, ward, headers, *_ = pushing_battle
    url, damage, runner, passenger = await setup(client, db_session, pushing_battle, combat_server_dice, concentration=True)
    commands, current = [], None
    for phase in ('damage', 'release', 'concentration', 'return'):
        if phase == 'damage':
            path, payload = '/damage-roll', damage
        else:
            path = '/reaction'
            payload = choice(passenger if phase == 'return' else runner, combat, current['reaction_prompt'],
                'ready_move' if phase == 'release' else 'decline')
            if phase == 'release':
                payload['target_id'] = ward.id
        commands.append((path, payload))
        module = importlib.import_module('api.combat.attack_rolls' if phase == 'damage' else
            'services.state_revision_service' if phase == 'return' else 'services.combat_pushing_move_continuation_service')
        commit = module.commit_revisioned
        async def fault(db, session, **options):
            from services.state_revision_service import COMBAT_BATCH_KEY
            if db.sync_session.info.get(COMBAT_BATCH_KEY):
                return await commit(db, session, **options)
            if after_commit:
                await commit(db, session, **options)
            raise RuntimeError('nested push commit fault')
        dice = {'d20': [15, 1] if phase == 'release' else [1],
            'damage': [6] if phase == 'release' else [3] if phase == 'damage' else [5]}
        combat_server_dice(**dice)
        if phase == stage:
            monkeypatch.setattr(module, 'commit_revisioned', fault)
            with pytest.raises(RuntimeError, match='nested push commit fault'):
                await client.post(url+path, headers=headers, json=payload)
            monkeypatch.setattr(module, 'commit_revisioned', commit)
            if not after_commit:
                combat_server_dice(**dice)
        one, two = await asyncio.gather(*(client.post(url+path, headers=headers, json=payload) for _ in range(2)))
        assert one.status_code == two.status_code == 200, (one.text, two.text)
        assert one.json() == two.json()
        current = one.json()
        if phase == 'damage':
            initial = current
    for path, payload in commands:
        replay = await client.post(url+path, headers=headers, json=payload)
        assert replay.status_code == 200 and not replay.json()['pending_movement'] and not replay.json()['reaction_prompt'], replay.text
        assert replay.json()['entity_positions'][ward.id] == {'x': 5, 'y': 9}
        assert replay.json()['entity_positions'][runner.id] == {'x': 8, 'y': 2}
        assert replay.json()['maneuver_effect']['distance_ft'] == 15
        if path == '/damage-roll':
            assert replay.json()['damage_rolls'] == initial['damage_rolls']
    for row in (hero, ward, runner, passenger, combat):
        await db_session.refresh(row)
    assert hero.class_resources['superiority_dice_remaining'] == 2 and ward.hp_current == 100 - initial['total_damage']
    assert runner.hp_current == 24 and passenger.hp_current == 55
    assert combat.turn_states[ward.id]['movement_used'] == 3 and combat.turn_states[runner.id]['reaction_used']


@pytest.mark.parametrize('second_source', ['hazard', 'ready'])
async def test_three_layer_push_can_pause_for_second_arrival_in_same_command(client, db_session,
        pushing_battle, combat_server_dice, second_source):
    from uuid import uuid4
    from models import Character
    from services.combat_ready_action_service import build_ready_move_payload, build_ready_attack_payload
    from services.combat_banishment_service import begin_banishment
    from services.character_control_service import set_character_control
    session, combat, hero, ward, headers, *_ = pushing_battle
    url, damage, runner, passenger = await setup(client, db_session, pushing_battle, combat_server_dice, mode='hazard')
    held = deepcopy(combat.turn_states[runner.id]['ready_action'])
    held.update(target_id=hero.id, target_name=hero.name)
    combat.turn_states = {**combat.turn_states, runner.id: {**combat.turn_states[runner.id], 'ready_action': held},
        hero.id: {**combat.turn_states[hero.id], 'reaction_used': False,
            'ready_action': build_ready_move_payload(actor_id=hero.id, actor_name=hero.name, target_id=ward.id,
                target_name=ward.name, move_from=combat.entity_positions[hero.id], move_to={'x': 5, 'y': 3}, move_distance=2)},
        'target': {**combat.turn_states.get('target', {}), 'reaction_used': True}}
    other = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id, name='Second return',
        char_class='Fighter', race='Human', level=13, hp_current=60, is_player=False,
        ability_scores=deepcopy(passenger.ability_scores), derived=deepcopy(passenger.derived),
        class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'})
    db_session.add(other)
    set_character_control(session, other, user_id=hero.user_id)
    session.game_state = {**session.game_state, 'companion_ids': [*session.game_state['companion_ids'], other.id]}
    combat.turn_order = [*combat.turn_order, {'character_id': other.id, 'is_enemy': False}]
    combat.entity_positions = {**combat.entity_positions, other.id: {'x': 17, 'y': 8}}
    combat.grid_data = {**combat.grid_data, '5_3': deepcopy(combat.grid_data['9_2']), '17_8': deepcopy(combat.grid_data['14_8'])}
    hero_hp = hero.hp_current
    if second_source == 'ready':
        combat.grid_data = {key: value for key, value in combat.grid_data.items() if key != '5_3'}
        hero.derived = {**hero.derived, 'ac': 14}
        for number, x in ((1, 4), (2, 6)):
            guard = deepcopy(next(enemy for enemy in session.game_state['enemies'] if enemy['id'] == 'guard'))
            guard.update(id=f'second-guard-{number}', name=f'Second guard {number}')
            session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], guard]}
            combat.turn_order = [*combat.turn_order, {'character_id': guard['id'], 'is_enemy': True}]
            combat.entity_positions = {**combat.entity_positions, guard['id']: {'x': x, 'y': 2}}
            combat.turn_states = {**combat.turn_states, guard['id']: {'ready_action': build_ready_attack_payload(
                actor_id=guard['id'], actor_name=guard['name'], target_id=hero.id, target_name=hero.name, is_ranged=False)}}
    hero.concentration = 'Banishment'
    hero.class_resources = {**hero.class_resources, 'indomitable_remaining': 0}
    await db_session.flush()
    await begin_banishment(db_session, session=session, combat=combat, caster_id=hero.id,
        target_ids=[other.id], spell_level=4, cast_id='nested-push-second')
    await db_session.commit()
    combat_server_dice(d20=[1, 1], damage=[3])
    first = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert first.status_code == 200, first.text
    current, commands = first.json(), []
    combat_server_dice(d20=[1, 1], damage=[6, 5])
    for actor, target in ((hero, ward), (runner, hero)):
        release = {**choice(actor, combat, current['reaction_prompt'], 'ready_move'), 'target_id': target.id}
        commands.append(release)
        response = await client.post(url+'/reaction', headers=headers, json=release)
        assert response.status_code == 200, response.text
        current = response.json()
    assert current['reaction_prompt']['reactor_character_id'] == passenger.id
    command_id = current['banishment_return']['command_id']
    await db_session.refresh(combat)
    assert len(combat.grid_data['_banishment_return_command']['nested_frames']) == 3
    arrival = choice(passenger, combat, current['reaction_prompt'], 'decline')
    commands.append(arrival)
    combat_server_dice(d20=[15, 1, 1] if second_source == 'ready' else [1, 1], damage=[4, 3])
    second = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert second.status_code == 200 and second.json()['reaction_prompt']['reactor_character_id'] == other.id, second.text
    assert second.json()['banishment_return']['command_id'] == command_id
    await db_session.refresh(combat)
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 7}
    assert len(combat.grid_data['_banishment_return_command']['nested_frames']) == 2
    if second_source == 'ready':
        assert not combat.turn_states['second-guard-2'].get('reaction_used')
    finish = choice(other, combat, second.json()['reaction_prompt'], 'decline')
    commands.append(finish)
    combat_server_dice(d20=[15], damage=[2])
    done = await client.post(url+'/reaction', headers=headers, json=finish)
    assert done.status_code == 200 and not done.json()['pending_movement'] and not done.json()['reaction_prompt'], done.text
    for path, body in [('/damage-roll', damage), *[('/reaction', item) for item in commands]]:
        replay = await client.post(url+path, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['pending_movement'] and not replay.json()['reaction_prompt'], replay.text
        assert len(replay.json()['banishment_return']['hazards']) == 2
        assert replay.json()['entity_positions'][ward.id] == {'x': 5, 'y': 9}
        assert replay.json()['entity_positions'][hero.id] == {'x': 5, 'y': 3}
        assert replay.json()['entity_positions'][runner.id] == {'x': 8, 'y': 2}
    for row in (hero, runner, passenger, other):
        await db_session.refresh(row)
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert hero.hp_current == hero_hp - (6 if second_source == 'ready' else 4)
    assert runner.hp_current == 24 and passenger.hp_current == 55 and other.hp_current == 57


@pytest.mark.parametrize('fault_stage', ['none', 'before_commit', 'after_commit'])
async def test_ai_nested_push_keeps_plan_and_return_transaction(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, fault_stage):
    from services import state_revision_service
    from tests.integration.test_ai_pushing import setup_push
    session, combat, hero, actor, headers, *_ = maneuver_battle
    config = {}
    async def prepare(client, fixture):
        from services.character_control_service import set_character_control
        set_character_control(session, actor, user_id=None)
        url, body, decision, plan = await setup_push(db_session, fixture, monkeypatch, level=3)
        config.update(body=body, decision=decision, plan=plan)
        return url, body, body, {}
    url, body, _, _, runner, passenger = await setup_nested(client, db_session, maneuver_battle,
        mode='hazard', pay_attack=prepare)
    held = deepcopy(combat.turn_states[runner.id]['ready_action'])
    held.update(target_id='target', target_name='Enemy')
    combat.turn_states = {**combat.turn_states, runner.id: {**combat.turn_states[runner.id], 'ready_action': held}}
    await db_session.commit()
    combat_server_dice(d20=[15, 1], damage=[3])
    first = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert first.json()['reaction_prompt']['reactor_character_id'] == runner.id
    release = {**choice(runner, combat, first.json()['reaction_prompt'], 'ready_move'), 'target_id': 'target'}
    combat_server_dice(d20=[1, 1], damage=[6, 5])
    waiting = await client.post(url+'/reaction', headers=headers, json=release)
    assert waiting.status_code == 200 and waiting.json()['reaction_prompt']['reactor_character_id'] == passenger.id, waiting.text
    assert waiting.json()['pending_movement'] and not waiting.json()['ai_turn_resumable']
    arrival = choice(passenger, combat, waiting.json()['reaction_prompt'], 'decline')
    commit = state_revision_service.commit_revisioned
    async def fault(db, session, **options):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await commit(db, session, **options)
        if fault_stage == 'after_commit':
            await commit(db, session, **options)
        raise RuntimeError('ai nested push commit fault')
    if fault_stage != 'none':
        monkeypatch.setattr(state_revision_service, 'commit_revisioned', fault)
        with pytest.raises(RuntimeError, match='ai nested push commit fault'):
            await client.post(url+'/reaction', headers=headers, json=arrival)
        monkeypatch.setattr(state_revision_service, 'commit_revisioned', commit)
    one, two = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=arrival) for _ in range(2)))
    assert one.status_code == two.status_code == 200 and one.json() == two.json(), (one.text, two.text)
    assert one.json()['ai_turn_resumable'] and one.json()['maneuver_effect']['distance_ft'] == 15
    done = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert done.status_code == 200 and done.json()['ai_return_complete'], done.text
    assert done.json()['damage'] == first.json()['damage'] and config['decision'].await_count == 1
    for command in (release, arrival):
        replay = await client.post(url+'/reaction', headers=headers, json=command)
        assert replay.status_code == 200 and replay.json()['ai_return_complete'], replay.text
        assert not replay.json()['pending_movement'] and not replay.json()['reaction_prompt']
    for row in (actor, runner, passenger, combat):
        await db_session.refresh(row)
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert combat.entity_positions['target'] == config['plan']['to']
    assert combat.entity_positions[runner.id] == {'x': 8, 'y': 2}
    assert runner.hp_current == 24 and passenger.hp_current == 55
