"""Monster Ready movement uses the same durable child/parent transaction."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_ready_action_service import build_ready_move_payload
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import DEFAULT_TURN_STATE
from tests.integration.test_battle_master_trip import trip_battle, battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle, hit_to_movement  # noqa: F401

pytestmark = pytest.mark.integration


async def arm_enemy(db, fixture, *, prone=False):
    session, combat, hero, headers, _, _ = fixture
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['lunging', 'precision']}
    game = deepcopy(session.game_state)
    enemy = game['enemies'][0]
    enemy.update(speed=30, conditions=['prone'] if prone else [])
    session.game_state = game
    combat.turn_states = {hero.id: {**DEFAULT_TURN_STATE, 'reaction_used': False}, 'target': {
        'movement_used': 6, 'movement_max': 6, 'action_used': True, 'reaction_used': False,
        'ready_action': build_ready_move_payload(actor_id='target', actor_name=enemy['name'],
            target_id=hero.id, target_name=hero.name, move_from={'x': 6, 'y': 5},
            move_to={'x': 8, 'y': 5}, move_distance=2)}}
    await db.commit()
    return f'/game/combat/{session.id}', {'entity_id': hero.id, 'to_x': 5, 'to_y': 3,
        'request_id': str(uuid4()), 'combat_id': combat.id, 'expected_turn_token': f'1:0:{hero.id}'}


def answer(hero, combat, prompt, kind='opportunity_attack', maneuver=None):
    return {'character_id': hero.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': prompt['target_id'],
        'reaction_type': kind, **({'attack_maneuver': maneuver} if maneuver else {})}


@pytest.mark.parametrize('roll,decline,prone', [(15, False, False), (20, False, False),
    (1, False, False), (15, True, False), (15, False, True)])
async def test_enemy_ready_move_own_turn_lunge_restores_every_receipt(client, db_session,
        trip_battle, combat_server_dice, roll, decline, prone):
    session, combat, hero, headers, _, _ = trip_battle
    url, body = await arm_enemy(db_session, trip_battle, prone=prone)
    pending = await client.post(url + '/move', headers=headers, json=body)
    assert pending.status_code == 200 and pending.json()['pending_movement'], pending.text
    prompt = pending.json()['reaction_prompt']
    assert prompt['trigger'] == 'opportunity_attack_offer'
    assert 'lunging' in [option.get('attack_maneuver') for option in prompt['options']]
    await db_session.refresh(combat)
    assert movement_frame(combat, 'target', 1)['source']['parent_owner_id'] == hero.id
    assert movement_frame(combat, hero.id, 0)
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200 and snapshot.json()['reaction_pending']
    assert 'pending_movement_continuation' not in snapshot.text
    combat_server_dice(d20=[roll], damage=[3])
    choice = answer(hero, combat, prompt, 'decline' if decline else 'opportunity_attack',
        None if decline else 'lunging')
    replies = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=choice) for _ in range(2)))
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    assert replies[0].json() == replies[1].json()
    assert not replies[0].json()['pending_movement'], replies[0].text
    replay = await client.post(url + '/move', headers=headers, json=body)
    assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert combat.entity_positions['target'] == {'x': 8, 'y': 5}, combat.turn_states['target']['ready_action_resolved']
    assert combat.entity_positions[hero.id] == {'x': 5, 'y': 3}

    assert not movement_frame(combat, 'target', 1) and not movement_frame(combat, hero.id, 0)
    enemy_state = combat.turn_states['target']
    assert enemy_state['movement_used'] == 6 and enemy_state['reaction_used']
    assert 'ready_action' not in enemy_state
    result = enemy_state['ready_action_resolved']
    assert result['actor_is_enemy'] and result['cost_ft'] == (25 if prone else 10)
    assert result['actor_state']['is_enemy']
    assert hero.class_resources['superiority_dice_remaining'] == (3 if decline else 2)
    damage = 0 if decline or roll == 1 else 21 if roll == 20 else 12
    assert session.game_state['enemies'][0]['hp_current'] == 100 - damage
    assert result['actor_state']['hp_current'] == 100 - damage
    assert not session.game_state['enemies'][0].get('conditions')


@pytest.mark.parametrize('maneuver', ['precision', 'pushing'])
async def test_nested_opportunity_postroll_choices_use_the_enemy_frame_depth(client, db_session,
        trip_battle, combat_server_dice, maneuver):
    session, combat, hero, headers, _, _ = trip_battle
    url, body = await arm_enemy(db_session, trip_battle)
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': [maneuver]}
    game = deepcopy(session.game_state)
    game['enemies'][0]['derived']['ac'] = 20 if maneuver == 'precision' else 10
    session.game_state = game
    await db_session.commit()
    pending = await client.post(url + '/move', headers=headers, json=body)
    combat_server_dice(d20=[10 if maneuver == 'precision' else 15], damage=[3])
    release = answer(hero, combat, pending.json()['reaction_prompt'])
    waiting = await client.post(url + '/reaction', headers=headers, json=release)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    await db_session.refresh(combat)
    assert combat.turn_states[hero.id]['movement_attack_continuation']['movement_depth'] == 1
    command = answer(hero, combat, waiting.json()['reaction_prompt'], maneuver + '_attack')
    if maneuver == 'pushing':
        command['maneuver_distance_ft'] = 5
    combat_server_dice(d20=[1], damage=[5])
    done = await client.post(url + '/reaction', headers=headers, json=command)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    for path, request in [('/move', body), ('/reaction', release), ('/reaction', command)]:
        replay = await client.post(url + path, headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.class_resources['superiority_dice_remaining'] == 2
    resolved = combat.turn_states['target']['ready_action_resolved']
    if maneuver == 'pushing':
        assert resolved['movement_stop']['reason'] == 'displaced'
        assert resolved['distance_ft'] == 0
        assert combat.entity_positions['target'] == {'x': 7, 'y': 6}
        assert not combat.turn_states['target'].get('sentinel_stop_turn_token')
    else:
        assert combat.entity_positions['target'] == {'x': 8, 'y': 5}
    assert combat.entity_positions[hero.id] == {'x': 5, 'y': 3}


@pytest.mark.parametrize('after_commit', [False, True])
async def test_enemy_child_retry_after_commit_failure(client, db_session, trip_battle,
        combat_server_dice, monkeypatch, after_commit):
    from services import combat_reaction_move_continuation_service as continuation, state_revision_service
    session, combat, hero, headers, _, _ = trip_battle
    url, body = await arm_enemy(db_session, trip_battle)
    pending = await client.post(url + '/move', headers=headers, json=body)
    command = answer(hero, combat, pending.json()['reaction_prompt'], maneuver='lunging')
    commit = continuation.commit_revisioned

    async def fail(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await commit(db, session, **kwargs)
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('enemy Ready response lost')

    monkeypatch.setattr(continuation, 'commit_revisioned', fail)
    combat_server_dice(d20=[15], damage=[3])
    with pytest.raises(RuntimeError, match='enemy Ready response lost'):
        await client.post(url + '/reaction', headers=headers, json=command)
    monkeypatch.setattr(continuation, 'commit_revisioned', commit)
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == (2 if after_commit else 3)
    done = await client.post(url + '/reaction', headers=headers, json=command)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    assert not (await client.post(url + '/move', headers=headers, json=body)).json()['pending_movement']
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 88


async def test_enemy_ready_movement_inside_maneuvering_resumes_damage_parent(client, db_session,
        maneuver_battle, combat_server_dice):
    session, combat, hero, ally, headers, body, calls = maneuver_battle
    # A paid Maneuvering Attack grants an ally movement on the fighter's turn.
    await arm_enemy(db_session, (session, combat, hero, headers, body, calls))
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['maneuvering', 'lunging']}
    states = deepcopy(combat.turn_states)
    states['target']['ready_action']['target_id'] = ally.id
    states['target']['ready_action']['target_name'] = ally.name
    combat.turn_states = states
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    url, damage, move, original = await hit_to_movement(client, maneuver_battle)
    waiting = await client.post(url + '/reaction', headers=headers, json=move)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    prompt = waiting.json()['reaction_prompt']
    assert prompt['reactor_character_id'] == hero.id and prompt['trigger'] == 'opportunity_attack_offer'
    command = answer(hero, combat, prompt, maneuver='lunging')
    done = await client.post(url + '/reaction', headers=headers, json=command)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    for path, request in [('/reaction', move), ('/damage-roll', damage)]:
        replay = await client.post(url + path, headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    await db_session.refresh(combat)
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == 1
    assert combat.entity_positions[ally.id] == {'x': 3, 'y': 6}
    assert combat.entity_positions['target'] == {'x': 8, 'y': 5}
    assert session.game_state['enemies'][0]['hp_current'] == 100 - original['total_damage'] - 12


@pytest.mark.parametrize('mode', ['hazards', 'sentinel', 'last_enemy', 'disengaged'])
async def test_enemy_ready_environment_and_stops_keep_current_monster_state(client, db_session,
        trip_battle, combat_server_dice, monkeypatch, mode):
    session, combat, hero, headers, _, _ = trip_battle
    url, body = await arm_enemy(db_session, trip_battle)
    if mode == 'hazards':
        combat.grid_data = {f'{x}_5': {'terrain': 'hazard', 'damage_dice': '1d4', 'damage_type': 'fire'} for x in (7, 8)}
        monkeypatch.setattr('services.combat_hazard_service.roll_dice', lambda _: {'total': 2, 'rolls': [2]})
    if mode == 'sentinel':
        hero.feats = ['Sentinel']
    if mode == 'last_enemy':
        game = deepcopy(session.game_state)
        game['enemies'][0]['hp_current'] = 1
        session.game_state = game
    if mode == 'disengaged':
        combat.turn_states = {**combat.turn_states, 'target': {**combat.turn_states['target'], 'disengaged': True}}
    await db_session.commit()
    pending = await client.post(url + '/move', headers=headers, json=body)
    assert pending.status_code == 200 and pending.json()['pending_movement'], pending.text
    combat_server_dice(d20=[15], damage=[3])
    command = answer(hero, combat, pending.json()['reaction_prompt'], maneuver='lunging')
    done = await client.post(url + '/reaction', headers=headers, json=command)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    assert (await client.post(url + '/reaction', headers=headers, json=command)).json() == done.json()
    await db_session.refresh(session)
    enemy = session.game_state['enemies'][0]
    assert enemy['hp_current'] == (0 if mode == 'last_enemy' else 84 if mode == 'hazards' else 88)
    if mode == 'last_enemy':
        assert done.json()['combat_over'] and not session.combat_active
    else:
        await db_session.refresh(combat)
        result = combat.turn_states['target']['ready_action_resolved']
        assert result['actor_state']['hp_current'] == enemy['hp_current']
        assert combat.entity_positions['target'] == {'x': 6 if mode == 'sentinel' else 8, 'y': 5}
        if mode == 'sentinel':
            assert result['movement_stop']['reason'] == 'sentinel'
            assert combat.turn_states['target']['sentinel_stop_turn_token'] == f'1:0:{hero.id}'
        if mode == 'hazards':
            assert len(result['hazards']) == 2


@pytest.mark.parametrize('handoff', [False, True])
async def test_enemy_ready_child_choice_follows_current_controller(client, db_session, trip_battle,
        combat_server_dice, monkeypatch, handoff):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, combat, hero, host, _, _ = trip_battle
    url, body = await arm_enemy(db_session, trip_battle)
    guest = User(id=str(uuid4()), username='ready-enemy-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    set_character_control(session, hero, user_id=hero.user_id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    pending = await client.post(url + '/move', headers=host, json=body)
    assert pending.status_code == 200 and pending.json()['pending_movement'], pending.text
    command = answer(hero, combat, pending.json()['reaction_prompt'], maneuver='lunging')
    assert (await client.post(url + '/reaction', headers=guest_headers, json=command)).status_code == 403
    snapshot = await client.get(url, headers=guest_headers)
    assert snapshot.status_code == 200 and 'pending_opportunity_trigger' not in snapshot.text
    assert all('pending_opportunity_trigger' not in str(call.args[2])
        for call in sent.await_args_list if call.args[1] == guest.id)
    operator = host
    if handoff:
        await db_session.refresh(session)
        set_character_control(session, hero, user_id=guest.id)
        await db_session.commit()
        assert (await client.post(url + '/reaction', headers=host, json=command)).status_code == 403
        operator = guest_headers
    combat_server_dice(d20=[15], damage=[3])
    done = await client.post(url + '/reaction', headers=operator, json=command)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    assert (await client.post(url + '/reaction', headers=operator, json=command)).json() == done.json()


@pytest.mark.parametrize('kind', ['indomitable', 'decline'])
async def test_enemy_dragged_character_hazard_choice_returns_to_both_moves(client, db_session,
        trip_battle, combat_server_dice, kind):
    from models import Character
    from services.character_control_service import set_character_control
    session, combat, hero, headers, _, _ = trip_battle
    url, body = await arm_enemy(db_session, trip_battle)
    ward = Character(id=str(uuid4()), user_id=hero.user_id, session_id=session.id, name='Dragged fighter',
        char_class='Fighter', race='Human', level=10, hp_current=40, is_player=False,
        ability_scores={'str': 10, 'dex': 10, 'con': 10, 'int': 10, 'wis': 10, 'cha': 10},
        derived={'ac': 10, 'hp_max': 40, 'base_speed': 30}, conditions=['grappled'],
        condition_durations={'grappled': {'source_id': 'target'}}, class_resources={'indomitable_remaining': 1})
    db_session.add(ward)
    game = deepcopy(session.game_state)
    game['enemies'][0]['speed'] = 60
    game['companion_ids'] = [ward.id]
    session.game_state = game
    set_character_control(session, ward, user_id=hero.user_id)
    combat.turn_order = [*combat.turn_order, {'character_id': ward.id, 'name': ward.name, 'is_enemy': False}]
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 6, 'y': 6}}
    combat.grid_data = {'7_6': {'terrain': 'hazard', 'damage_dice': '1d4', 'damage_type': 'fire',
        'save_dc': 12, 'save_ability': 'dex', 'half_on_save': True}}
    await db_session.commit()
    pending = await client.post(url + '/move', headers=headers, json=body)
    combat_server_dice(d20=[1], damage=[4])
    release = answer(hero, combat, pending.json()['reaction_prompt'], 'decline')
    waiting = await client.post(url + '/reaction', headers=headers, json=release)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    prompt = waiting.json()['reaction_prompt']
    assert prompt['reactor_character_id'] == ward.id and prompt['trigger'] == 'failed_saving_throw'
    await db_session.refresh(combat)
    assert movement_frame(combat, 'target', 1)['phase'] == 'hazard'
    command = answer(ward, combat, prompt, kind)
    combat_server_dice(d20=[20], damage=[3])
    done = await client.post(url + '/reaction', headers=headers, json=command)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    for path, request in [('/move', body), ('/reaction', release), ('/reaction', command)]:
        replay = await client.post(url + path, headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == (38 if kind == 'indomitable' else 36)
    assert ward.class_resources['indomitable_remaining'] == (0 if kind == 'indomitable' else 1)
    assert combat.entity_positions['target'] == {'x': 8, 'y': 5}
    assert combat.entity_positions[ward.id] == {'x': 8, 'y': 6}
    assert combat.entity_positions[hero.id] == {'x': 5, 'y': 3}


async def test_enemy_ready_inside_character_ready_keeps_second_child_depth(client, db_session,
        maneuver_battle, combat_server_dice):
    from services.character_control_service import set_character_control
    session, combat, hero, ally, headers, attack, calls = maneuver_battle
    url, body = await arm_enemy(db_session, (session, combat, hero, headers, attack, calls))
    set_character_control(session, ally, user_id=hero.user_id)
    combat.entity_positions = {**combat.entity_positions, ally.id: {'x': 1, 'y': 3}}
    states = deepcopy(combat.turn_states)
    states['target']['ready_action']['target_id'] = ally.id
    states['target']['ready_action']['target_name'] = ally.name
    states[ally.id] = {**DEFAULT_TURN_STATE, 'ready_action': build_ready_move_payload(
        actor_id=ally.id, actor_name=ally.name, target_id=hero.id, target_name=hero.name,
        move_from={'x': 1, 'y': 3}, move_to={'x': 1, 'y': 2}, move_distance=1)}
    combat.turn_states = states
    await db_session.commit()
    first = await client.post(url + '/move', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    ready = answer(ally, combat, first.json()['reaction_prompt'], 'ready_move')
    waiting = await client.post(url + '/reaction', headers=headers, json=ready)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    await db_session.refresh(combat)
    assert movement_frame(combat, 'target', 2)['source']['parent_owner_id'] == ally.id
    combat_server_dice(d20=[15], damage=[3])
    command = answer(hero, combat, waiting.json()['reaction_prompt'], maneuver='lunging')
    done = await client.post(url + '/reaction', headers=headers, json=command)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    for path, request in [('/move', body), ('/reaction', ready), ('/reaction', command)]:
        replay = await client.post(url + path, headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    await db_session.refresh(combat)
    assert combat.entity_positions[hero.id] == {'x': 5, 'y': 3}
    assert combat.entity_positions[ally.id] == {'x': 1, 'y': 2}
    assert combat.entity_positions['target'] == {'x': 8, 'y': 5}
