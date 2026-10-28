"""Arrival-owned Ready routes keep their parent while new arrivals resolve."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.combat_banishment_service import begin_banishment
from services.combat_banishment_return_hazard_service import _events
from services.combat_death_save_service import turn_token
from tests.integration.test_banishment_return_ready import prepare
from tests.integration.test_banishment_return_hazards import (
    refresh, event, turn_hazard_battle, hazard_battle, choice,  # noqa: F401
)

pytestmark = pytest.mark.integration


async def setup(db, battle, *, source='hazard', concentration=False, root='turn'):
    session, hero, ward, combat, _, _ = battle
    url, headers, command = await prepare(db, battle, action='move') if root == 'turn' else (battle[-1], battle[-2], None)
    if root == 'command':
        from services.combat_ready_action_service import build_ready_move_payload
        combat.grid_data = {}
        combat.turn_states = {hero.id: {'movement_used': 2, 'ready_action': build_ready_move_payload(
            actor_id=hero.id, actor_name=hero.name, target_id=ward.id, target_name=ward.name,
            move_from={'x': 1, 'y': 1}, move_to={'x': 3, 'y': 1}, move_distance=2)}}
    hero.class_resources = {**hero.class_resources, 'indomitable_remaining': int(concentration)}
    hero.concentration = 'Banishment'
    passenger = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id,
        name='Second arrival', char_class='Fighter', race='Human', level=13, hp_current=60,
        is_player=False, ability_scores=deepcopy(hero.ability_scores), derived=deepcopy(hero.derived),
        class_resources={'native_plane': 'astral', 'indomitable_remaining': 2})
    db.add(passenger)
    set_character_control(session, passenger, user_id=hero.user_id)
    session.game_state = {**session.game_state,
        'companion_ids': [*session.game_state.get('companion_ids', []), passenger.id]}
    combat.turn_order = [*combat.turn_order, {'character_id': passenger.id, 'is_enemy': False}]
    combat.entity_positions = {**combat.entity_positions, passenger.id: {'x': 8, 'y': 8}}
    state = deepcopy(combat.turn_states)
    state[hero.id]['ready_action'].update(move_to={'x': 3, 'y': 1}, move_distance=2)
    combat.turn_states = state
    combat.grid_data = {**combat.grid_data, '8_8': {'type': 'hazard', 'damage_dice': '1d6',
        'damage_type': 'fire', 'save_ability': 'dex', 'save_dc': 20, 'no_damage_on_save': True}}
    if source == 'hazard':
        combat.grid_data = {**combat.grid_data, '2_1': {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'}}
    else:
        from services.combat_ready_action_service import build_ready_attack_payload
        guard = {**session.game_state['enemies'][0], 'id': 'guard', 'name': 'Guard', 'concentration': None,
            'derived': {'hp_max': 100, 'ac': 10, 'attack_bonus': 10, 'damage_dice': '1d6', 'damage_type': 'slashing'}}
        session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], guard]}
        combat.turn_order = [*combat.turn_order, {'character_id': 'guard', 'is_enemy': True}]
        combat.entity_positions = {**combat.entity_positions, 'guard': {'x': 0 if source == 'opportunity' else 2, 'y': 2}}
        if source == 'ready':
            combat.turn_states = {**combat.turn_states, 'guard': {'ready_action': build_ready_attack_payload(
                actor_id='guard', actor_name='Guard', target_id=hero.id, target_name=hero.name, is_ranged=False)}}
    await db.flush()
    await begin_banishment(db, session=session, combat=combat, caster_id=hero.id,
        target_ids=[passenger.id], spell_level=4, cast_id='owned-movement')
    if root == 'command':
        caller = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id,
            name='Caller', char_class='Wizard', race='Human', level=7, hp_current=60,
            is_player=False, ability_scores=deepcopy(hero.ability_scores), derived=deepcopy(hero.derived),
            concentration='Banishment')
        db.add(caller)
        set_character_control(session, caller, user_id=hero.user_id)
        session.game_state = {**session.game_state, 'companion_ids': [*session.game_state['companion_ids'], caller.id]}
        combat.entity_positions = {**combat.entity_positions, caller.id: {'x': 12, 'y': 10}}
        combat.turn_order = [*combat.turn_order, {'character_id': caller.id, 'is_enemy': False}]
        ward.class_resources = {**ward.class_resources, 'native_plane': 'astral'}
        await db.flush()
        await begin_banishment(db, session=session, combat=combat, caster_id=caller.id,
            target_ids=[ward.id], spell_level=4, cast_id='return-hazard')
        command = {'character_id': caller.id, 'request_id': str(uuid4()), 'combat_id': combat.id}
    await db.commit()
    return url, headers, command, passenger


@pytest.mark.parametrize('source', ['hazard', 'opportunity', 'ready'])
@pytest.mark.parametrize('concentration', [False, True])
@pytest.mark.parametrize('root', ['turn', 'command'])
async def test_arrival_owned_route_pauses_before_next_square_and_refreshes_receipts(
        client, db_session, turn_hazard_battle, combat_server_dice, source, concentration, root):
    session, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, command, passenger = await setup(db_session, turn_hazard_battle,
        source=source, concentration=concentration, root=root)
    endpoint = 'end-turn' if root == 'turn' else 'concentration/end'
    first = await client.post(url+'/'+endpoint, headers=headers, json=command)
    assert first.status_code == 200 and first.json()['reaction_prompt'], first.text
    release = choice(hero, combat, first.json()['reaction_prompt'], 'ready_move')
    combat_server_dice(d20=[1, 1] if source == 'hazard' else [15, 1, 1], damage=[6, 5])
    second = await client.post(url+'/reaction', headers=headers, json=release)
    assert second.status_code == 200, second.text
    commands = [release]
    if concentration:
        answer = choice(hero, combat, second.json()['reaction_prompt'], 'decline')
        commands.append(answer)
        second = await client.post(url+'/reaction', headers=headers, json=answer)
        assert second.status_code == 200, second.text
    prompt = second.json()['reaction_prompt']
    assert prompt and prompt['reactor_character_id'] == passenger.id, second.text
    await refresh(db_session, turn_hazard_battle)
    token = turn_token(combat)
    assert combat.entity_positions[hero.id] == {'x': 1 if source == 'opportunity' else 2, 'y': 1}
    assert event(combat, ward)['ready_movement'] and event(combat, ward)['status'] != 'complete'
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200 and prompt['pending_reaction_id'] in snapshot.text
    assert all(key not in snapshot.text for key in ('nested_frames', 'ready_movement', 'return_checkpoint'))
    answer = choice(passenger, combat, prompt, 'decline')
    commands.append(answer)
    a, b = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=answer) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json() and not a.json()['reaction_prompt'], a.text
    for path, body in [(endpoint, command), *[('reaction', body) for body in commands]]:
        replay = await client.post(url+'/'+path, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        assert 'return_checkpoint' not in replay.text
    await refresh(db_session, turn_hazard_battle)
    await db_session.refresh(passenger)
    assert turn_token(combat) == token
    assert hero.hp_current == 54 and passenger.hp_current == 55
    assert combat.entity_positions[hero.id] == {'x': 3, 'y': 1}
    assert combat.turn_states[hero.id]['movement_used'] == 2
    assert combat.turn_states[hero.id]['reaction_used']
    assert all(row['status'] == 'complete' and not row.get('ready_movement') for row in _events(combat))
    assert not any(state.get('pending_movement_continuation') for state in combat.turn_states.values())


@pytest.mark.parametrize('root', ['turn', 'command'])
@pytest.mark.parametrize('phase', ['release', 'return'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_owned_return_commit_failure_retries_original_route(client, db_session,
        turn_hazard_battle, combat_server_dice, monkeypatch, root, phase, after_commit):
    import importlib
    from services.state_revision_service import COMBAT_BATCH_KEY
    session, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, command, passenger = await setup(db_session, turn_hazard_battle, root=root)
    endpoint = 'end-turn' if root == 'turn' else 'concentration/end'
    first = await client.post(url+'/'+endpoint, headers=headers, json=command)
    assert first.status_code == 200, first.text
    release = choice(hero, combat, first.json()['reaction_prompt'], 'ready_move')
    combat_server_dice(d20=[1, 1], damage=[6, 5])
    body = release
    if phase == 'return':
        waiting = await client.post(url+'/reaction', headers=headers, json=release)
        assert waiting.status_code == 200, waiting.text
        body = choice(passenger, combat, waiting.json()['reaction_prompt'], 'decline')
    module = importlib.import_module('services.combat_reaction_move_continuation_service'
        if phase == 'release' else 'services.state_revision_service')
    original = module.commit_revisioned
    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(COMBAT_BATCH_KEY):
            return await original(db, session, **kwargs)
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('owned arrival commit fault')
    monkeypatch.setattr(module, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='owned arrival commit fault'):
        await client.post(url+'/reaction', headers=headers, json=body)
    await refresh(db_session, turn_hazard_battle)
    await db_session.refresh(passenger)
    assert hero.hp_current == (54 if phase == 'return' or after_commit else 60)
    assert passenger.hp_current == (55 if phase == 'return' and after_commit else 60)
    monkeypatch.setattr(module, 'commit_revisioned', original)
    combat_server_dice(d20=[1, 1], damage=[6, 5])
    recovered = await client.post(url+'/reaction', headers=headers, json=body)
    assert recovered.status_code == 200, recovered.text
    if phase == 'release':
        finish = choice(passenger, combat, recovered.json()['reaction_prompt'], 'decline')
        recovered = await client.post(url+'/reaction', headers=headers, json=finish)
    assert recovered.status_code == 200 and not recovered.json()['reaction_prompt'], recovered.text
    await refresh(db_session, turn_hazard_battle)
    await db_session.refresh(passenger)
    assert hero.hp_current == 54 and passenger.hp_current == 55
    assert combat.entity_positions[hero.id] == {'x': 3, 'y': 1}
    assert combat.turn_states[hero.id]['movement_used'] == 2
    for path, request in [(endpoint, command), ('reaction', release), ('reaction', body)]:
        replay = await client.post(url+'/'+path, headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text


@pytest.mark.parametrize('root', ['turn', 'command'])
@pytest.mark.parametrize('trigger', ['arrival', 'movement'])
async def test_second_arrival_ready_creates_third_arrival_before_both_routes_resume(
        client, db_session, turn_hazard_battle, combat_server_dice, root, trigger):
    from services.combat_ready_action_service import build_ready_move_payload
    session, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, command, passenger = await setup(db_session, turn_hazard_battle, root=root)
    actors = []
    for name, concentration, position in [('Next runner', 'Banishment', {'x': 10, 'y': 2}),
            ('Third arrival', None, {'x': 14, 'y': 8})]:
        actor = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id,
            name=name, char_class='Fighter', race='Human', level=13, hp_current=60, is_player=False,
            ability_scores=deepcopy(hero.ability_scores), derived=deepcopy(hero.derived),
            class_resources={'native_plane': 'astral' if not concentration else 'material',
                'indomitable_remaining': 0 if concentration else 2}, concentration=concentration)
        db_session.add(actor)
        set_character_control(session, actor, user_id=hero.user_id)
        session.game_state = {**session.game_state, 'companion_ids': [*session.game_state['companion_ids'], actor.id]}
        combat.entity_positions = {**combat.entity_positions, actor.id: position}
        combat.turn_order = [*combat.turn_order, {'character_id': actor.id, 'is_enemy': False}]
        actors.append(actor)
    runner, third = actors
    watched = passenger if trigger == 'arrival' else hero
    combat.turn_states = {**combat.turn_states, runner.id: {'ready_action': build_ready_move_payload(
        actor_id=runner.id, actor_name=runner.name, target_id=watched.id, target_name=watched.name,
        move_from={'x': 10, 'y': 2}, move_to={'x': 8, 'y': 2}, move_distance=2)}}
    combat.grid_data = {**combat.grid_data, '9_2': deepcopy(combat.grid_data['2_1']),
        '14_8': deepcopy(combat.grid_data['8_8'])}
    await db_session.flush()
    await begin_banishment(db_session, session=session, combat=combat, caster_id=runner.id,
        target_ids=[third.id], spell_level=4, cast_id='third-arrival')
    await db_session.commit()
    endpoint = 'end-turn' if root == 'turn' else 'concentration/end'
    first = await client.post(url+'/'+endpoint, headers=headers, json=command)
    assert first.status_code == 200, first.text
    release = choice(hero, combat, first.json()['reaction_prompt'], 'ready_move')
    combat_server_dice(d20=[1, 1], damage=[6, 5])
    waiting = await client.post(url+'/reaction', headers=headers, json=release)
    assert waiting.status_code == 200, waiting.text
    arrival = choice(passenger, combat, waiting.json()['reaction_prompt'], 'decline')
    next_ready = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert next_ready.status_code == 200, next_ready.text
    assert next_ready.json()['reaction_prompt']['reactor_character_id'] == runner.id
    move = choice(runner, combat, next_ready.json()['reaction_prompt'], 'ready_move')
    combat_server_dice(d20=[1, 1], damage=[4, 3])
    final_wait = await client.post(url+'/reaction', headers=headers, json=move)
    assert final_wait.status_code == 200, final_wait.text
    assert final_wait.json()['reaction_prompt']['reactor_character_id'] == third.id
    await db_session.refresh(combat)
    assert len([row for row in _events(combat) if row.get('ready_movement')]) == (2 if trigger == 'arrival' else 1)
    assert combat.entity_positions[hero.id] == {'x': 2, 'y': 1}
    assert combat.entity_positions[runner.id] == {'x': 9, 'y': 2}
    finish = choice(third, combat, final_wait.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=finish)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    await db_session.refresh(combat)
    for actor, hp in [(hero, 54), (passenger, 55), (runner, 56), (third, 57)]:
        await db_session.refresh(actor)
        assert actor.hp_current == hp
    assert combat.entity_positions[hero.id] == {'x': 3, 'y': 1}
    assert combat.entity_positions[runner.id] == {'x': 8, 'y': 2}
    assert all(row['status'] == 'complete' and not row.get('ready_movement') for row in _events(combat))
    for path, body in [(endpoint, command), *[('reaction', body) for body in (release, arrival, move, finish)]]:
        replay = await client.post(url+'/'+path, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text


@pytest.mark.parametrize('root', ['turn', 'command'])
async def test_automatic_return_contact_continues_without_synthetic_user_prompt(
        client, db_session, turn_hazard_battle, combat_server_dice, root):
    session, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, command, passenger = await setup(db_session, turn_hazard_battle, root=root)
    passenger.class_resources = {**passenger.class_resources, 'indomitable_remaining': 0}
    await db_session.commit()
    endpoint = 'end-turn' if root == 'turn' else 'concentration/end'
    first = await client.post(url+'/'+endpoint, headers=headers, json=command)
    assert first.status_code == 200, first.text
    release = choice(hero, combat, first.json()['reaction_prompt'], 'ready_move')
    combat_server_dice(d20=[1, 1], damage=[6, 5])
    done = await client.post(url+'/reaction', headers=headers, json=release)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    await refresh(db_session, turn_hazard_battle)
    await db_session.refresh(passenger)
    assert hero.hp_current == 54 and passenger.hp_current == 55
    assert combat.entity_positions[hero.id] == {'x': 3, 'y': 1}
    assert event(combat, ward)['status'] == 'complete'
    for path, body in [(endpoint, command), ('reaction', release)]:
        replay = await client.post(url+'/'+path, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text


async def test_owned_return_current_controllers_and_private_http_ws(client, db_session,
        turn_hazard_battle, combat_server_dice, monkeypatch):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.ws_manager import ws_manager
    session, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, command, passenger = await setup(db_session, turn_hazard_battle)
    guest = User(id=str(uuid4()), username=f'owned-return-{uuid4()}', password_hash='unused')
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
    first = await client.post(url+'/end-turn', headers=headers, json=command)
    assert first.status_code == 200, first.text
    release = choice(hero, combat, first.json()['reaction_prompt'], 'ready_move')
    combat_server_dice(d20=[1, 1], damage=[6, 5])
    waiting = await client.post(url+'/reaction', headers=headers, json=release)
    assert waiting.status_code == 200, waiting.text
    arrival = choice(passenger, combat, waiting.json()['reaction_prompt'], 'decline')
    assert (await client.post(url+'/reaction', headers=guest_headers, json=arrival)).status_code == 403
    await db_session.refresh(session)
    set_character_control(session, passenger, user_id=guest.id)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=headers, json=arrival)).status_code == 403
    private = await client.get(url, headers=headers)
    visible = await client.get(url, headers=guest_headers)
    assert private.status_code == visible.status_code == 200
    assert arrival['pending_reaction_id'] not in private.text
    assert arrival['pending_reaction_id'] in visible.text
    done = await client.post(url+'/reaction', headers=guest_headers, json=arrival)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    final = await client.post(url+'/end-turn', headers=headers, json=command)
    assert final.status_code == 200 and not final.json()['reaction_prompt'], final.text
    packets = [call.args[2] for call in sent.await_args_list]
    assert packets
    for packet in [waiting.json(), private.json(), visible.json(), done.json(), final.json(), *packets]:
        assert all(key not in str(packet) for key in ('nested_frames', 'ready_movement', 'known_return_ids',
            'return_checkpoint', '_movement_return_after'))
    await refresh(db_session, turn_hazard_battle)
    assert combat.entity_positions[hero.id] == {'x': 3, 'y': 1}
