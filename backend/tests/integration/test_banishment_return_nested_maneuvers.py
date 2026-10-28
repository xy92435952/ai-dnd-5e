"""Paid Maneuvering Attack routes wait for their nested Ready return chain."""
import asyncio
import importlib
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.combat_banishment_service import begin_banishment
from services.combat_ready_action_service import build_ready_attack_payload, build_ready_move_payload
from services.combat_turn_state_service import DEFAULT_TURN_STATE
from services.dnd_rules import calc_derived
from tests.integration.test_battle_master_maneuvering import maneuver_battle, trip_battle, battle, hit_to_movement  # noqa: F401
from tests.integration.test_indomitable_hazards import choice

pytestmark = pytest.mark.integration


async def setup(client, db, fixture, *, mode='opportunity', concentration=False, pay_attack=hit_to_movement):
    session, combat, hero, ally, headers, *_ = fixture
    set_character_control(session, ally, user_id=hero.user_id)
    await db.commit()
    url, damage, move, initial = await pay_attack(client, fixture)
    for row in (session, combat, hero, ally):
        await db.refresh(row)
    scores = {key: 10 for key in ('str', 'dex', 'con', 'int', 'wis', 'cha')}
    derived = {**calc_derived('Fighter', 13, scores), 'hp_max': 30, 'ac': 14}
    runner = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id, name='Ready runner',
        char_class='Fighter', race='Human', subclass='Champion', level=13, hp_current=30, is_player=False,
        ability_scores=scores, derived=derived, class_resources={'indomitable_remaining': int(concentration)},
        concentration='Banishment')
    passenger = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id, name='Return passenger',
        char_class='Fighter', race='Human', level=13, hp_current=60, is_player=False,
        ability_scores=deepcopy(scores), derived={**derived, 'hp_max': 60},
        class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'})
    db.add_all([runner, passenger])
    set_character_control(session, runner, user_id=hero.user_id)
    set_character_control(session, passenger, user_id=hero.user_id)
    guard = {'id': 'guard', 'name': 'Guard', 'hp_current': 100, 'conditions': [],
        'derived': {'ac': 10, 'hp_max': 100, 'attack_bonus': 5, 'damage_dice': '1d6', 'damage_type': 'slashing'}}
    session.game_state = {**session.game_state, 'companion_ids': [ally.id, runner.id, passenger.id],
        'enemies': [*session.game_state['enemies'], guard]}
    combat.turn_order = [*combat.turn_order, {'character_id': guard['id'], 'is_enemy': True},
        *[{'character_id': row.id, 'is_enemy': False} for row in (runner, passenger)]]
    combat.entity_positions = {**combat.entity_positions, runner.id: {'x': 10, 'y': 2},
        passenger.id: {'x': 14, 'y': 8}, 'guard': {'x': 9, 'y': 3} if mode == 'ready' else {'x': 11, 'y': 2}}
    combat.turn_states = {**combat.turn_states, runner.id: {**DEFAULT_TURN_STATE,
        'ready_action': build_ready_move_payload(actor_id=runner.id, actor_name=runner.name,
            target_id=ally.id, target_name=ally.name, move_from=combat.entity_positions[runner.id],
            move_to={'x': 8, 'y': 2}, move_distance=2)}, 'guard': {'reaction_used': mode == 'hazard'}}
    if mode == 'ready':
        combat.turn_states = {**combat.turn_states, 'guard': {'ready_action': build_ready_attack_payload(
            actor_id='guard', actor_name='Guard', target_id=runner.id, target_name=runner.name, is_ranged=False)}}
    combat.grid_data = {'14_8': {'type': 'hazard', 'label': 'Return fire', 'damage_dice': '1d6',
        'damage_type': 'fire', 'save_ability': 'dex', 'save_dc': 12, 'no_damage_on_save': True}}
    if mode == 'hazard':
        combat.grid_data = {**combat.grid_data, '9_2': {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'}}
    await db.flush()
    await begin_banishment(db, session=session, combat=combat, caster_id=runner.id,
        target_ids=[passenger.id], spell_level=4, cast_id='nested-maneuver-return')
    await db.commit()
    return url, damage, move, initial, runner, passenger


@pytest.mark.parametrize('mode', ['opportunity', 'ready', 'hazard'])
@pytest.mark.parametrize('concentration', [False, True])
async def test_nested_maneuver_waits_for_return_and_replays_paid_attack(client, db_session,
        maneuver_battle, combat_server_dice, mode, concentration):
    session, combat, hero, ally, headers, *_ = maneuver_battle
    url, damage, move, initial, runner, passenger = await setup(client, db_session, maneuver_battle,
        mode=mode, concentration=concentration)
    combat_server_dice(d20=[1, 1] if mode == 'hazard' else [15, 1, 1], damage=[6, 5])
    start = await client.post(url+'/reaction', headers=headers, json=move)
    assert start.status_code == 200, start.text
    release = {**choice(runner, combat, start.json()['reaction_prompt'], 'ready_move'), 'target_id': ally.id}
    released = await client.post(url+'/reaction', headers=headers, json=release)
    assert released.status_code == 200, released.text
    current, commands = released.json(), [move, release]
    if concentration:
        answer = choice(runner, combat, current['reaction_prompt'], 'decline')
        commands.append(answer)
        response = await client.post(url+'/reaction', headers=headers, json=answer)
        assert response.status_code == 200, response.text
        current = response.json()
    assert current['reaction_prompt']['reactor_character_id'] == passenger.id, current
    assert current['return_reaction_movement'] and current['pending_movement']
    assert all(key not in str(current) for key in ('return_checkpoint', 'nested_frames', '_movement_return_after'))
    await db_session.refresh(combat)
    assert combat.entity_positions[ally.id] == {'x': 4, 'y': 6}
    assert combat.entity_positions[runner.id] == {'x': 10 if mode == 'opportunity' else 9, 'y': 2}
    assert len(combat.grid_data['_banishment_return_command']['nested_frames']) == 2
    arrival = choice(passenger, combat, current['reaction_prompt'], 'decline')
    commands.append(arrival)
    done = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    assert not done.json()['pending_movement'], done.text
    for command in commands:
        replay = await client.post(url+'/reaction', headers=headers, json=command)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
        assert not replay.json()['reaction_prompt'], replay.text
        assert replay.json()['entity_positions'][ally.id] == {'x': 3, 'y': 6}
        assert replay.json()['entity_positions'][runner.id] == {'x': 8, 'y': 2}
    root = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert root.status_code == 200 and not root.json()['pending_movement'], root.text
    assert root.json()['damage'] == initial['damage']
    for row in (hero, ally, runner, passenger, combat):
        await db_session.refresh(row)
    assert runner.hp_current == 24 and passenger.hp_current == 55 and ally.hp_current == 30
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[ally.id]['movement_used'] == 25
    assert combat.turn_states[ally.id]['reaction_used'] and combat.turn_states[runner.id]['reaction_used']
    assert combat.turn_states[runner.id]['movement_used'] == 0
    assert not any(state.get('pending_movement_continuation') for state in combat.turn_states.values())


@pytest.mark.parametrize('stage', ['move', 'release', 'concentration', 'return'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_nested_maneuver_faults_keep_original_attack_and_reaction_costs(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, stage, after_commit):
    _, combat, hero, ally, headers, *_ = maneuver_battle
    url, damage, move, initial, runner, passenger = await setup(client, db_session, maneuver_battle, concentration=True)
    commands, current = [], None
    for phase in ('move', 'release', 'concentration', 'return'):
        if phase == 'move':
            payload = move
        else:
            payload = choice(passenger if phase == 'return' else runner, combat, current['reaction_prompt'],
                'ready_move' if phase == 'release' else 'decline')
            if phase == 'release':
                payload['target_id'] = ally.id
        commands.append(payload)
        module = importlib.import_module('services.combat_maneuvering_service' if phase == 'move' else
            'services.state_revision_service' if phase == 'return' else 'services.combat_reaction_move_continuation_service')
        commit = module.commit_revisioned
        async def fault(db, session, **options):
            from services.state_revision_service import COMBAT_BATCH_KEY
            if db.sync_session.info.get(COMBAT_BATCH_KEY):
                return await commit(db, session, **options)
            if after_commit:
                await commit(db, session, **options)
            raise RuntimeError('nested maneuver commit fault')
        combat_server_dice(d20=[15, 1] if phase == 'release' else [1], damage=[6] if phase == 'release' else [5])
        if phase == stage:
            monkeypatch.setattr(module, 'commit_revisioned', fault)
            with pytest.raises(RuntimeError, match='nested maneuver commit fault'):
                await client.post(url+'/reaction', headers=headers, json=payload)
            monkeypatch.setattr(module, 'commit_revisioned', commit)
            if not after_commit:
                combat_server_dice(d20=[15, 1] if phase == 'release' else [1], damage=[6] if phase == 'release' else [5])
        one, two = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=payload) for _ in range(2)))
        assert one.status_code == two.status_code == 200, (one.text, two.text)
        assert one.json() == two.json()
        current = one.json()
    for payload in commands:
        replay = await client.post(url+'/reaction', headers=headers, json=payload)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
        assert not replay.json()['reaction_prompt']
        assert replay.json()['entity_positions'][ally.id] == {'x': 3, 'y': 6}
        assert replay.json()['entity_positions'][runner.id] == {'x': 8, 'y': 2}
    root = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert root.status_code == 200 and not root.json()['pending_movement'], root.text
    assert root.json()['damage'] == initial['damage']
    for row in (hero, runner, passenger, combat):
        await db_session.refresh(row)
    assert runner.hp_current == 24 and passenger.hp_current == 55
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[ally.id]['movement_used'] == 25 and combat.turn_states[ally.id]['reaction_used']
    assert combat.turn_states[runner.id]['reaction_used'] and combat.turn_states[runner.id]['movement_used'] == 0


async def test_nested_maneuver_waits_for_return_ready_shield(client, db_session,
        maneuver_battle, combat_server_dice):
    session, combat, hero, ally, headers, *_ = maneuver_battle
    url, damage, move, _, runner, passenger = await setup(client, db_session, maneuver_battle)
    guard = deepcopy(next(enemy for enemy in session.game_state['enemies'] if enemy['id'] == 'guard'))
    guard.update(id='arrival-guard', name='Arrival guard')
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], guard]}
    combat.entity_positions = {**combat.entity_positions, guard['id']: {'x': 15, 'y': 8}}
    combat.turn_order = [*combat.turn_order, {'character_id': guard['id'], 'is_enemy': True}]
    combat.turn_states = {**combat.turn_states, guard['id']: {'ready_action': build_ready_attack_payload(
        actor_id=guard['id'], actor_name=guard['name'], target_id=passenger.id, target_name=passenger.name, is_ranged=False)}}
    passenger.known_spells, passenger.spell_slots = ['Shield'], {'1st': 1}
    passenger.derived = {**passenger.derived, 'ac': 12}
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1], damage=[6, 5])
    start = await client.post(url+'/reaction', headers=headers, json=move)
    assert start.status_code == 200, start.text
    release = {**choice(runner, combat, start.json()['reaction_prompt'], 'ready_move'), 'target_id': ally.id}
    released = await client.post(url+'/reaction', headers=headers, json=release)
    assert released.status_code == 200, released.text
    arrival = choice(passenger, combat, released.json()['reaction_prompt'], 'decline')
    combat_server_dice(d20=[7], damage=[3])
    ready = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert ready.status_code == 200 and ready.json()['reaction_prompt']['reactor_character_id'] == passenger.id, ready.text
    assert ready.json()['entity_positions'][runner.id] == {'x': 10, 'y': 2}
    assert ready.json()['entity_positions'][ally.id] == {'x': 4, 'y': 6}
    shield = {**choice(passenger, combat, ready.json()['reaction_prompt'], 'shield'), 'target_id': guard['id']}
    done = await client.post(url+'/reaction', headers=headers, json=shield)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    for path, command in [('/damage-roll', damage), *[('/reaction', item) for item in (move, release, arrival, shield)]]:
        replay = await client.post(url+path, headers=headers, json=command)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
        assert not replay.json()['reaction_prompt']
    await db_session.refresh(passenger)
    assert passenger.hp_current == 55 and passenger.spell_slots['1st'] == 0


async def test_nested_maneuver_current_controllers_and_private_projections(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.ws_manager import ws_manager
    session, combat, hero, ally, headers, *_ = maneuver_battle
    url, damage, move, _, runner, passenger = await setup(client, db_session, maneuver_battle)
    guest = User(id=str(uuid4()), username=f'nested-maneuver-{uuid4()}', password_hash='unused')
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
    combat_server_dice(d20=[15, 1, 1], damage=[6, 5])
    start = await client.post(url+'/reaction', headers=headers, json=move)
    assert start.status_code == 200, start.text
    release = {**choice(runner, combat, start.json()['reaction_prompt'], 'ready_move'), 'target_id': ally.id}
    released = await client.post(url+'/reaction', headers=headers, json=release)
    assert released.status_code == 200, released.text
    arrival = choice(passenger, combat, released.json()['reaction_prompt'], 'decline')
    assert (await client.post(url+'/reaction', headers=guest_headers, json=arrival)).status_code == 403
    await db_session.refresh(session)
    for actor in (ally, passenger):
        set_character_control(session, actor, user_id=guest.id)
    await db_session.commit()
    for payload in (move, arrival):
        assert (await client.post(url+'/reaction', headers=headers, json=payload)).status_code == 403
    private = await client.get(url, headers=headers)
    visible = await client.get(url, headers=guest_headers)
    assert private.status_code == visible.status_code == 200
    done = await client.post(url+'/reaction', headers=guest_headers, json=arrival)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    final = await client.post(url+'/reaction', headers=guest_headers, json=move)
    assert final.status_code == 200 and final.json()['entity_positions'][ally.id] == {'x': 3, 'y': 6}, final.text
    root = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert root.status_code == 200 and not root.json()['pending_movement'], root.text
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
async def test_nested_maneuver_cleanup_waits_for_return_and_both_routes(client, db_session,
        maneuver_battle, combat_server_dice, objective):
    session, combat, hero, ally, headers, *_ = maneuver_battle
    if objective:
        from services.combat_death_save_service import turn_token
        combat.round_number = 2
        maneuver_battle[-2]['expected_turn_token'] = turn_token(combat)
    url, damage, move, initial, runner, passenger = await setup(client, db_session, maneuver_battle, mode='hazard')
    if objective:
        combat.grid_data = {**combat.grid_data, '_authored_objective': {'scene_id': 'nested-maneuver',
            'participant_ids': [hero.id], 'reward_content': {'key_rewards': ['20 gp']},
            'definition': {'id': 'hold', 'title': '守住出口', 'kind': 'hold_rounds', 'rounds': 1,
                'resolution': 'automatic', 'reward_ids': ['loot_gold_0']}}}
    else:
        session.game_state = {**session.game_state,
            'enemies': [{**enemy, 'hp_current': 0} for enemy in session.game_state['enemies']]}
    await db_session.commit()
    combat_server_dice(d20=[1, 1], damage=[6, 5])
    start = await client.post(url+'/reaction', headers=headers, json=move)
    assert start.status_code == 200, start.text
    release = {**choice(runner, combat, start.json()['reaction_prompt'], 'ready_move'), 'target_id': ally.id}
    released = await client.post(url+'/reaction', headers=headers, json=release)
    assert released.status_code == 200 and released.json()['reaction_prompt']['reactor_character_id'] == passenger.id, released.text
    await db_session.refresh(session)
    assert session.combat_active and not released.json()['combat_over']
    arrival = choice(passenger, combat, released.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert done.status_code == 200 and done.json()['combat_over'], done.text
    assert done.json()['outcome'] == ('objective_success' if objective else 'victory')
    for payload in (move, release, arrival):
        replay = await client.post(url+'/reaction', headers=headers, json=payload)
        assert replay.status_code == 200 and replay.json()['combat_over'], replay.text
        assert not replay.json()['pending_movement'] and not replay.json()['reaction_prompt']
        assert replay.json()['entity_positions'][ally.id] == {'x': 3, 'y': 6}
        assert replay.json()['entity_positions'][runner.id] == {'x': 8, 'y': 2}
    root = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert root.status_code == 200 and root.json()['damage'] == initial['damage'] and root.json()['combat_over'], root.text
    await db_session.refresh(session)
    saved = deepcopy(session.game_state)
    if objective:
        assert saved['last_encounter_result']['reward_ids'] == ['loot_gold_0']
    assert (await client.post(url+'/reaction', headers=headers, json=arrival)).json() == done.json()
    await db_session.refresh(session)
    assert session.game_state == saved


@pytest.mark.parametrize('second_return', [False, True])
async def test_deep_maneuver_chain_and_later_return_keep_all_receipts(client, db_session,
        maneuver_battle, combat_server_dice, second_return):
    session, combat, hero, ally, headers, *_ = maneuver_battle
    url, damage, move, initial, runner, passenger = await setup(client, db_session, maneuver_battle, mode='hazard')
    combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 10, 'y': 5}}
    held = deepcopy(combat.turn_states[runner.id]['ready_action'])
    held.update(target_id=hero.id, target_name=hero.name)
    combat.turn_states = {**combat.turn_states, runner.id: {**combat.turn_states[runner.id], 'ready_action': held},
        hero.id: {**combat.turn_states[hero.id], 'reaction_used': False,
            'ready_action': build_ready_move_payload(actor_id=hero.id, actor_name=hero.name,
                target_id=ally.id, target_name=ally.name, move_from=combat.entity_positions[hero.id],
                move_to={'x': 10, 'y': 7}, move_distance=2)}}
    if second_return:
        other = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id, name='Second return',
            char_class='Fighter', race='Human', level=13, hp_current=60, is_player=False,
            ability_scores=deepcopy(passenger.ability_scores), derived=deepcopy(passenger.derived),
            class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'})
        db_session.add(other)
        set_character_control(session, other, user_id=hero.user_id)
        session.game_state = {**session.game_state, 'companion_ids': [*session.game_state['companion_ids'], other.id]}
        combat.turn_order = [*combat.turn_order, {'character_id': other.id, 'is_enemy': False}]
        combat.entity_positions = {**combat.entity_positions, other.id: {'x': 17, 'y': 8}}
        combat.grid_data = {**combat.grid_data, '10_7': deepcopy(combat.grid_data['9_2']),
            '17_8': deepcopy(combat.grid_data['14_8'])}
        hero.concentration = 'Banishment'
        hero.class_resources = {**hero.class_resources, 'indomitable_remaining': 0}
        await db_session.flush()
        await begin_banishment(db_session, session=session, combat=combat, caster_id=hero.id,
            target_ids=[other.id], spell_level=4, cast_id='second-nested-return')
    await db_session.commit()
    combat_server_dice(d20=[1, 1], damage=[6, 5])
    start = await client.post(url+'/reaction', headers=headers, json=move)
    assert start.status_code == 200, start.text
    current, commands = start.json(), [move]
    for actor, target in ((hero, ally), (runner, hero)):
        release = {**choice(actor, combat, current['reaction_prompt'], 'ready_move'), 'target_id': target.id}
        commands.append(release)
        response = await client.post(url+'/reaction', headers=headers, json=release)
        assert response.status_code == 200, response.text
        current = response.json()
    assert current['reaction_prompt']['reactor_character_id'] == passenger.id
    await db_session.refresh(combat)
    saved = combat.grid_data['_banishment_return_command']['nested_frames']
    assert [(item['owner_id'], item['frame'].get('depth', 0)) for item in saved] == [(runner.id, 2), (hero.id, 1), (ally.id, 0)]
    arrival = choice(passenger, combat, current['reaction_prompt'], 'decline')
    commands.append(arrival)
    combat_server_dice(d20=[1, 1], damage=[4, 3])
    done = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert done.status_code == 200, done.text
    if second_return:
        assert done.json()['reaction_prompt']['reactor_character_id'] == other.id, done.text
        second = choice(other, combat, done.json()['reaction_prompt'], 'decline')
        commands.append(second)
        done = await client.post(url+'/reaction', headers=headers, json=second)
    assert done.status_code == 200 and not done.json()['pending_movement'] and not done.json()['reaction_prompt'], done.text
    for command in commands:
        replay = await client.post(url+'/reaction', headers=headers, json=command)
        assert replay.status_code == 200 and not replay.json()['pending_movement'] and not replay.json()['reaction_prompt'], replay.text
        assert replay.json()['entity_positions'][ally.id] == {'x': 3, 'y': 6}
        assert replay.json()['entity_positions'][hero.id] == {'x': 10, 'y': 7}
        assert replay.json()['entity_positions'][runner.id] == {'x': 8, 'y': 2}
        assert len(replay.json()['banishment_return']['hazards']) == (2 if second_return else 1)
    root = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert root.status_code == 200 and not root.json()['pending_movement'] and root.json()['damage'] == initial['damage'], root.text
    for row in (hero, runner, passenger, combat):
        await db_session.refresh(row)
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert runner.hp_current == 24 and passenger.hp_current == 55
    assert combat.turn_states[ally.id]['movement_used'] == 25
    assert not any(state.get('pending_movement_continuation') for state in combat.turn_states.values())
    if second_return:
        await db_session.refresh(other)
        assert other.hp_current == 57


@pytest.mark.parametrize('hazard', [False, True])
async def test_nested_maneuver_automatic_arrival_resumes_in_one_transaction(client, db_session,
        maneuver_battle, combat_server_dice, hazard):
    _, combat, hero, ally, headers, *_ = maneuver_battle
    url, damage, move, initial, runner, passenger = await setup(client, db_session, maneuver_battle, mode='hazard')
    passenger.class_resources = {**passenger.class_resources, 'indomitable_remaining': 0}
    if not hazard:
        combat.grid_data = {key: value for key, value in combat.grid_data.items() if key != '14_8'}
    await db_session.commit()
    combat_server_dice(d20=[1, 1], damage=[6, 5])
    start = await client.post(url+'/reaction', headers=headers, json=move)
    assert start.status_code == 200, start.text
    release = {**choice(runner, combat, start.json()['reaction_prompt'], 'ready_move'), 'target_id': ally.id}
    done = await client.post(url+'/reaction', headers=headers, json=release)
    assert done.status_code == 200 and not done.json()['pending_movement'] and not done.json()['reaction_prompt'], done.text
    for command in (move, release):
        replay = await client.post(url+'/reaction', headers=headers, json=command)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
        assert replay.json()['entity_positions'][ally.id] == {'x': 3, 'y': 6}
        assert replay.json()['entity_positions'][runner.id] == {'x': 8, 'y': 2}
    root = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert root.status_code == 200 and root.json()['damage'] == initial['damage'] and not root.json()['pending_movement'], root.text
    for row in (hero, runner, passenger, combat):
        await db_session.refresh(row)
    assert runner.hp_current == 24 and passenger.hp_current == (55 if hazard else 60)
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[ally.id]['movement_used'] == 25


async def test_ai_maneuver_nested_route_finishes_before_original_turn_resumes(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch):
    from unittest.mock import AsyncMock
    from services import ai_combat_agent
    from services.combat_death_save_service import turn_token
    session, combat, hero, ally, headers, *_ = maneuver_battle
    decision = AsyncMock(return_value={'action_type': 'attack', 'target_id': 'target', 'reason': 'fixed',
        '_planned': True, 'attack_maneuver': 'maneuvering', 'maneuver_target_id': ally.id})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    body = {'combat_id': str(combat.id), 'expected_turn_token': turn_token(combat)}
    async def pay_attack(client, fixture):
        set_character_control(session, hero, user_id=None)
        await db_session.commit()
        combat_server_dice(d20=[15], damage=[3])
        url = f'/game/combat/{session.id}'
        attack = await client.post(url+'/ai-turn', headers=headers, json=body)
        assert attack.status_code == 200 and attack.json()['pending_movement'], attack.text
        prompt = attack.json()['reaction_prompt']
        move = {**choice(ally, combat, prompt, 'maneuver_move'), 'target_id': 'target',
            'maneuver_move_path': [{'x': 4, 'y': 6}, {'x': 3, 'y': 6}]}
        return url, {'pending_attack_id': prompt['pending_attack_id']}, move, attack.json()
    url, _, move, _, runner, passenger = await setup(client, db_session, maneuver_battle, pay_attack=pay_attack)
    combat_server_dice(d20=[15, 1, 1], damage=[6, 5])
    start = await client.post(url+'/reaction', headers=headers, json=move)
    assert start.status_code == 200, start.text
    release = {**choice(runner, combat, start.json()['reaction_prompt'], 'ready_move'), 'target_id': ally.id}
    waiting = await client.post(url+'/reaction', headers=headers, json=release)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    assert waiting.json()['reaction_prompt']['reactor_character_id'] == passenger.id
    assert not waiting.json().get('ai_turn_resumable')
    blocked = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert blocked.status_code == 409 and 'return_checkpoint' not in blocked.text, blocked.text
    arrival = choice(passenger, combat, waiting.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert done.status_code == 200 and done.json()['ai_turn_resumable'] and not done.json()['pending_movement'], done.text
    combat_server_dice(d20=[15], damage=[3])
    final = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert final.status_code == 200 and not final.json().get('pending_movement'), final.text
    assert decision.await_count == 1
    for command in (move, release, arrival):
        replay = await client.post(url+'/reaction', headers=headers, json=command)
        assert replay.status_code == 200 and not replay.json()['pending_movement'] and not replay.json()['reaction_prompt'], replay.text
    for row in (hero, runner, passenger, combat):
        await db_session.refresh(row)
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert runner.hp_current == 24 and passenger.hp_current == 55
    assert combat.entity_positions[ally.id] == {'x': 3, 'y': 6}
    assert combat.entity_positions[runner.id] == {'x': 8, 'y': 2}
