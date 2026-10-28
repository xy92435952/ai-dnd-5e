"""Actual arrivals interrupt, then resume, a paid active pushing weapon hit."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.combat_banishment_service import begin_banishment
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_pushing_indomitable_hazards import pushing_battle, trip_battle, battle, prepare_hit, HAZARD  # noqa: F401
from tests.integration.test_indomitable_hazards import choice

pytestmark = pytest.mark.integration


async def setup(client, db, fixture, dice, *, origin='hazard', choices=False):
    session, combat, hero, ward, headers, url, _ = fixture
    damage = await prepare_hit(client, fixture, dice)
    for row in (session, combat, hero, ward):
        await db.refresh(row)
    scores = dict(str=10, dex=10, con=10, int=10, wis=10, cha=10)
    passenger = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id,
        name='Returning fighter', race='Human', char_class='Fighter', level=13,
        ability_scores=scores, derived={**calc_derived('Fighter', 13, scores), 'hp_max': 60},
        hp_current=60, class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'}, is_player=False)
    db.add(passenger)
    session.game_state = {**session.game_state, 'companion_ids': [*session.game_state['companion_ids'], passenger.id]}
    set_character_control(session, passenger, user_id=hero.user_id)
    combat.turn_order = [*combat.turn_order, {'character_id': passenger.id, 'is_enemy': False}]
    combat.entity_positions = {**combat.entity_positions, passenger.id: {'x': 11, 'y': 8}}
    combat.grid_data = {**({'5_7': deepcopy(HAZARD)} if origin == 'hazard' else {}), '11_8': deepcopy(HAZARD)}
    ward.concentration = 'Banishment'
    ward.class_resources = {'indomitable_remaining': 2 if choices else 0}
    await begin_banishment(db, session=session, combat=combat, caster_id=ward.id,
        target_ids=[passenger.id], spell_level=4, cast_id='push-return')
    await db.commit()
    dice(d20=([20, 1, 1, 1] if origin == 'hazard' else [1, 1]), damage=[3])
    return passenger, damage


@pytest.mark.parametrize('origin', ['hit', 'hazard'])
@pytest.mark.parametrize('choices', [False, True])
async def test_push_returns_before_remaining_squares_and_preserves_root(client, db_session, pushing_battle,
        combat_server_dice, origin, choices):
    session, combat, hero, ward, headers, url, _ = pushing_battle
    passenger, damage = await setup(client, db_session, pushing_battle, combat_server_dice, origin=origin, choices=choices)
    token = turn_token(combat)
    first = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert first.status_code == 200, first.text
    root, current, children = first.json(), first.json(), []
    while current['reaction_prompt']['reactor_character_id'] != passenger.id:
        command = choice(ward, combat, current['reaction_prompt'], 'decline')
        children.append(command)
        reply = await client.post(url+'/reaction', headers=headers, json=command)
        assert reply.status_code == 200, reply.text
        current = reply.json()
    await db_session.refresh(combat)
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 6 if origin == 'hit' else 7}
    assert turn_token(combat) == token
    assert current['banishment_return']['pending_reaction_id'] == current['reaction_prompt']['pending_reaction_id']
    command = choice(passenger, combat, current['reaction_prompt'], 'decline')
    children.append(command)
    one, two = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=command) for _ in range(2)))
    assert one.status_code == two.status_code == 200, (one.text, two.text)
    assert one.json() == two.json()
    for endpoint, body in [('/damage-roll', damage), *[('/reaction', item) for item in children]]:
        replay = await client.post(url+endpoint, headers=headers, json=body)
        assert replay.status_code == 200, replay.text
        result = replay.json()
        assert not result['reaction_prompt'] and not result['pending_save'] and not result['pending_movement'], result
        assert result['maneuver_effect']['distance_ft'] == 15 and not result['maneuver_effect']['pending_movement'], result
        assert result['entity_positions'][ward.id] == {'x': 5, 'y': 9}
        if endpoint == '/damage-roll':
            assert result['damage_rolls'] == root['damage_rolls'] and result['total_damage'] == root['total_damage']
    for row in (session, combat, hero, ward, passenger):
        await db_session.refresh(row)
    assert ward.hp_current == 100 - root['total_damage'] - (3 if origin == 'hazard' else 0)
    assert passenger.hp_current == 57
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[hero.id]['attacks_made'] == 1
    assert combat.turn_states[ward.id]['movement_used'] == 3
    assert '_banishment_return_command' not in combat.grid_data
    assert not any(state.get('pending_active_aftermath') for state in combat.turn_states.values())


@pytest.mark.parametrize('phase', ['damage', 'concentration', 'return'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_push_return_commit_faults_replay_without_repaying(client, db_session, pushing_battle,
        combat_server_dice, monkeypatch, phase, after_commit):
    from api.combat import attack_rolls
    from services import combat_active_aftermath_service, state_revision_service
    _, combat, hero, ward, headers, url, _ = pushing_battle
    passenger, damage = await setup(client, db_session, pushing_battle, combat_server_dice, origin='hit', choices=True)
    path, body = '/damage-roll', damage
    if phase != 'damage':
        hit = await client.post(url+path, headers=headers, json=body)
        assert hit.status_code == 200, hit.text
        path, body = '/reaction', choice(ward, combat, hit.json()['reaction_prompt'], 'decline')
        if phase == 'return':
            ready = await client.post(url+path, headers=headers, json=body)
            assert ready.status_code == 200, ready.text
            body = choice(passenger, combat, ready.json()['reaction_prompt'], 'decline')
    module = {'damage': attack_rolls, 'concentration': combat_active_aftermath_service, 'return': state_revision_service}[phase]
    original = module.commit_revisioned
    async def fault(db, session, **options):
        if after_commit:
            await original(db, session, **options)
        raise RuntimeError('push return commit fault')
    monkeypatch.setattr(module, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='push return commit fault'):
        await client.post(url+path, headers=headers, json=body)
    monkeypatch.setattr(module, 'commit_revisioned', original)
    combat_server_dice(d20=[1], damage=[3])
    one, two = await asyncio.gather(*(client.post(url+path, headers=headers, json=body) for _ in range(2)))
    assert one.status_code == two.status_code == 200, (one.text, two.text)
    assert one.json() == two.json()
    current = one.json()
    for _ in range(3):
        if not current['reaction_prompt']:
            break
        reactor = ward if current['reaction_prompt']['reactor_character_id'] == ward.id else passenger
        reply = await client.post(url+'/reaction', headers=headers,
            json=choice(reactor, combat, current['reaction_prompt'], 'decline'))
        assert reply.status_code == 200, reply.text
        current = reply.json()
    assert not current['reaction_prompt'], current
    root = (await client.post(url+'/damage-roll', headers=headers, json=damage)).json()
    assert root['maneuver_effect']['distance_ft'] == 15
    for row in (hero, ward, passenger, combat):
        await db_session.refresh(row)
    assert ward.hp_current == 100 - root['total_damage'] and passenger.hp_current == 57
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[hero.id]['attacks_made'] == 1
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 9}


async def test_arrival_ready_shield_finishes_before_push_continues(client, db_session, pushing_battle,
        combat_server_dice):
    from services.combat_ready_action_service import build_ready_attack_payload
    session, combat, _, ward, headers, url, _ = pushing_battle
    passenger, damage = await setup(client, db_session, pushing_battle, combat_server_dice)
    passenger.known_spells, passenger.spell_slots = ['Shield'], {'1st': 1}
    passenger.derived = {**passenger.derived, 'ac': 12}
    session.game_state = {**session.game_state, 'enemies': [{**enemy,
        'hp_current': 100, 'derived': {'ac': 14, 'attack_bonus': 5, 'damage_dice': '1d6', 'damage_modifier': 0}}
        for enemy in session.game_state['enemies']]}
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 11, 'y': 9}}
    combat.turn_states = {**combat.turn_states, 'target': {'ready_action': build_ready_attack_payload(
        actor_id='target', actor_name='Guard', target_id=passenger.id, target_name=passenger.name, is_ranged=False)}}
    await db_session.commit()
    first = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert first.status_code == 200, first.text
    hazard = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    combat_server_dice(d20=[7], damage=[3])
    ready = await client.post(url+'/reaction', headers=headers, json=hazard)
    assert ready.status_code == 200, ready.text
    assert ready.json()['entity_positions'][ward.id] == {'x': 5, 'y': 7}
    shield = {**choice(passenger, combat, ready.json()['reaction_prompt'], 'shield'), 'target_id': 'target'}
    done = await client.post(url+'/reaction', headers=headers, json=shield)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    for path, command in [('/damage-roll', damage), ('/reaction', hazard), ('/reaction', shield)]:
        replay = await client.post(url+path, headers=headers, json=command)
        assert replay.status_code == 200 and replay.json()['maneuver_effect']['distance_ft'] == 15, replay.text
        assert not replay.json()['pending_movement'] and not replay.json()['reaction_prompt']
    await db_session.refresh(passenger)
    assert passenger.hp_current == 57 and passenger.spell_slots['1st'] == 0


async def test_arrival_ready_move_relocates_push_target_and_stops_saved_path(client, db_session, pushing_battle,
        combat_server_dice):
    from services.combat_ready_action_service import build_ready_move_payload
    _, combat, _, ward, headers, url, _ = pushing_battle
    passenger, damage = await setup(client, db_session, pushing_battle, combat_server_dice)
    combat.turn_states = {**combat.turn_states, ward.id: {**combat.turn_states[ward.id], 'movement_max': 30,
        'ready_action': build_ready_move_payload(actor_id=ward.id, actor_name=ward.name,
            target_id=passenger.id, target_name=passenger.name,
            move_from={'x': 5, 'y': 7}, move_to={'x': 4, 'y': 7}, move_distance=1)}}
    await db_session.commit()
    first = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert first.status_code == 200, first.text
    hazard = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    ready = await client.post(url+'/reaction', headers=headers, json=hazard)
    assert ready.status_code == 200, ready.text
    move = choice(ward, combat, ready.json()['reaction_prompt'], 'ready_move')
    done = await client.post(url+'/reaction', headers=headers, json=move)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    root = (await client.post(url+'/damage-roll', headers=headers, json=damage)).json()
    assert root['maneuver_effect']['distance_ft'] == 5 and root['maneuver_effect']['blocked_by'] == 'interrupted', root
    assert root['entity_positions'][ward.id] == {'x': 4, 'y': 7}
    await db_session.refresh(combat)
    assert combat.turn_states[ward.id]['reaction_used'] and combat.turn_states[ward.id]['movement_used'] == 3


async def test_return_hands_back_to_later_push_hazard_and_updates_old_choices(client, db_session,
        pushing_battle, combat_server_dice):
    _, combat, _, ward, headers, url, _ = pushing_battle
    passenger, damage = await setup(client, db_session, pushing_battle, combat_server_dice, origin='hit', choices=True)
    combat.grid_data = {**combat.grid_data, '5_8': deepcopy(HAZARD)}
    await db_session.commit()
    first = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert first.status_code == 200, first.text
    commands, current = [], first.json()
    for reactor in (ward, passenger, ward):
        assert current['reaction_prompt']['reactor_character_id'] == reactor.id, current
        command = choice(reactor, combat, current['reaction_prompt'], 'decline')
        commands.append(command)
        reply = await client.post(url+'/reaction', headers=headers, json=command)
        assert reply.status_code == 200, reply.text
        current = reply.json()
    assert not current['reaction_prompt'] and not current['pending_movement'], current
    for path, command in [('/damage-roll', damage), *[('/reaction', command) for command in commands]]:
        replay = await client.post(url+path, headers=headers, json=command)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        assert replay.json()['maneuver_effect']['distance_ft'] == 15, replay.text
        assert not replay.json()['pending_pushing'] and not replay.json()['pending_movement'], replay.text
    await db_session.refresh(ward)
    assert ward.hp_current == 100 - first.json()['total_damage'] - 3


@pytest.mark.parametrize('objective', [False, True])
async def test_push_finishes_returns_and_distance_before_victory_cleanup(client, db_session, pushing_battle,
        combat_server_dice, objective):
    from models import CombatState
    from sqlalchemy import select
    session, combat, _, ward, headers, url, _ = pushing_battle
    passenger, damage = await setup(client, db_session, pushing_battle, combat_server_dice)
    if objective:
        combat.grid_data = {**combat.grid_data, '_authored_objective': {'scene_id': 'push-return',
            'participant_ids': [ward.id], 'reward_content': {'key_rewards': ['20 gp']},
            'definition': {'id': 'reach', 'title': '抵达出口', 'kind': 'reach_zone', 'cells': [{'x': 5, 'y': 9}],
                'resolution': 'automatic', 'reward_ids': ['loot_gold_0']}}}
    else:
        session.game_state = {**session.game_state, 'enemies': [{**e, 'hp_current': 0} for e in session.game_state['enemies']]}
    await db_session.commit()
    first = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert first.status_code == 200 and not first.json()['combat_over'], first.text
    await db_session.refresh(session)
    assert session.combat_active and not session.game_state.get('last_encounter_result')
    command = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=command)
    assert done.status_code == 200 and done.json()['combat_over'], done.text
    assert done.json()['outcome'] == ('objective_success' if objective else 'victory')
    for path, payload in [('/damage-roll', damage), ('/reaction', command)]:
        replay = await client.post(url+path, headers=headers, json=payload)
        assert replay.status_code == 200 and replay.json()['combat_over'], replay.text
        assert replay.json()['maneuver_effect']['distance_ft'] == 15
    assert await db_session.scalar(select(CombatState).where(CombatState.id == combat.id)) is None


async def test_push_return_current_controller_and_public_snapshots(client, db_session, pushing_battle,
        combat_server_dice, monkeypatch):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import SessionMember, User
    from services.ws_manager import ws_manager
    session, combat, hero, _, headers, url, _ = pushing_battle
    passenger, damage = await setup(client, db_session, pushing_battle, combat_server_dice)
    guest = User(id=str(uuid4()), username=f'push-return-{uuid4()}', password_hash='unused')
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
    first = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert first.status_code == 200, first.text
    command = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    assert (await client.post(url+'/reaction', headers=guest_headers, json=command)).status_code == 403
    await db_session.refresh(session)
    set_character_control(session, passenger, user_id=guest.id)
    await db_session.commit()
    hidden = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert hidden.status_code == 200 and hidden.json()['pending_save'] and hidden.json()['reaction_prompt'] is None
    assert (await client.post(url+'/reaction', headers=headers, json=command)).status_code == 403
    done = await client.post(url+'/reaction', headers=guest_headers, json=command)
    assert done.status_code == 200 and done.json()['maneuver_effect']['distance_ft'] == 15, done.text
    packets = [call.args[2] for call in sent.await_args_list]
    assert packets and any(packet.get('banishment_return') for packet in packets)
    for packet in [first.json(), hidden.json(), done.json(), *packets]:
        assert all(key not in str(packet) for key in ('_banishment_return_command', 'attack_aftermath',
            'pushing_progress', 'after_damage_events', 'child_receipts'))


@pytest.mark.parametrize('origin', ['hit', 'hazard'])
async def test_monster_push_holds_return_consequences_before_next_square(client, db_session,
        trip_battle, combat_server_dice, origin):
    session, combat, hero, headers, attack, _ = trip_battle
    scores = dict(str=10, dex=10, con=10, int=10, wis=10, cha=10)
    passenger = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id,
        name='Rescued fighter', race='Human', char_class='Fighter', level=13,
        ability_scores=scores, derived={**calc_derived('Fighter', 13, scores), 'hp_max': 60},
        hp_current=60, class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'}, is_player=False)
    db_session.add(passenger)
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['pushing']}
    session.game_state = {**session.game_state, 'companion_ids': [passenger.id],
        'enemies': [{**e, 'hp_current': 100, 'concentration': 'Banishment', 'ability_scores': scores}
            for e in session.game_state['enemies']]}
    set_character_control(session, passenger, user_id=hero.user_id)
    combat.turn_order = [*combat.turn_order, {'character_id': passenger.id, 'is_enemy': False}]
    combat.entity_positions = {**combat.entity_positions, passenger.id: {'x': 11, 'y': 8}}
    combat.grid_data = {**({'7_5': deepcopy(HAZARD)} if origin == 'hazard' else {}), '11_8': deepcopy(HAZARD)}
    await begin_banishment(db_session, session=session, combat=combat, caster_id='target',
        target_ids=[passenger.id], spell_level=4, cast_id='monster-push-return')
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[19], damage=[3])
    hit = await client.post(url+'/attack-roll', headers=headers, json=attack)
    assert hit.status_code == 200, hit.text
    combat_server_dice(d20=[1], damage=[3])
    maneuver = {**choice(hero, combat, hit.json()['reaction_prompt'], 'pushing_attack'),
        'target_id': 'target', 'maneuver_distance_ft': 15}
    selected = await client.post(url+'/reaction', headers=headers, json=maneuver)
    assert selected.status_code == 200 and not selected.json()['pending_save'], selected.text
    combat_server_dice(d20=[20, 1, 1, 1] if origin == 'hazard' else [1, 1], damage=[3])
    damage = {'pending_attack_id': hit.json()['pending_attack_id']}
    first = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert first.status_code == 200 and first.json()['reaction_prompt']['reactor_character_id'] == passenger.id, first.text
    assert first.json()['entity_positions']['target'] == {'x': 6 if origin == 'hit' else 7, 'y': 5}
    command = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=command)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    assert done.json()['maneuver_effect']['distance_ft'] == 15 and done.json()['entity_positions']['target'] == {'x': 9, 'y': 5}
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 100 - first.json()['total_damage'] - (3 if origin == 'hazard' else 0)
