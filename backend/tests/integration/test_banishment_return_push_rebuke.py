"""A pushing route finishes actual arrivals before offering its Ready injury's Rebuke."""
import asyncio
from copy import deepcopy

import pytest

from tests.integration.test_banishment_return_pushing import setup as setup_return
from tests.integration.test_pushing_indomitable_hazards import pushing_battle, trip_battle, battle  # noqa: F401
from tests.integration.test_indomitable_hazards import choice

pytestmark = pytest.mark.integration


async def setup(client, db, fixture, dice, *, defense=False, concentration=False):
    from services.combat_ready_action_service import build_ready_attack_payload
    session, combat, _, ward, *_ = fixture
    passenger, damage = await setup_return(client, db, fixture, dice, origin='hit', choices=concentration)
    ward.known_spells = ['Hellish Rebuke', *(['Shield'] if defense else [])]
    ward.spell_slots = {'1st': 2}
    guard = {'id': 'guard', 'name': 'Ready guard', 'hp_current': 100,
        'derived': {'ac': 12, 'hp_max': 100, 'attack_bonus': 5, 'damage_dice': '1d6', 'damage_modifier': 0},
        'ability_scores': dict(str=10, dex=10, con=10, int=10, wis=10, cha=10),
        'actions': [{'name': 'Bow', 'damage': '1d6', 'attack_bonus': 5, 'range': 60}]}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], guard]}
    combat.turn_order = [*combat.turn_order, {'character_id': 'guard', 'is_enemy': True}]
    combat.entity_positions = {**combat.entity_positions, 'guard': {'x': 6, 'y': 8}}
    combat.turn_states = {**combat.turn_states, 'guard': {'ready_action': build_ready_attack_payload(
        actor_id='guard', actor_name=guard['name'], target_id=ward.id, target_name=ward.name, is_ranged=True)}}
    await db.commit()
    dice(d20=[20, 10, 1, 1], damage=[3])
    return passenger, damage


async def to_return(client, fixture, passenger, damage, *, defense=False, concentration=False):
    _, combat, _, ward, headers, url, _ = fixture
    first = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert first.status_code == 200, first.text
    current, commands = first.json(), []
    for _ in range(int(defense) + int(concentration)):
        assert current['reaction_prompt']['reactor_character_id'] == ward.id, current
        command = choice(ward, combat, current['reaction_prompt'], 'decline')
        commands.append(command)
        reply = await client.post(url+'/reaction', headers=headers, json=command)
        assert reply.status_code == 200, reply.text
        current = reply.json()
    assert current['reaction_prompt']['reactor_character_id'] == passenger.id, current
    assert current['entity_positions'][ward.id] == {'x': 5, 'y': 7}
    return first.json(), current, commands


@pytest.mark.parametrize('hazard', [False, True])
async def test_automatic_arrival_still_restores_rebuke_before_push(client, db_session,
        pushing_battle, combat_server_dice, hazard):
    _, combat, _, ward, headers, url, _ = pushing_battle
    passenger, damage = await setup(client, db_session, pushing_battle, combat_server_dice)
    passenger.class_resources = {**passenger.class_resources, 'indomitable_remaining': 0}
    if not hazard:
        grid = deepcopy(combat.grid_data)
        grid.pop('11_8')
        combat.grid_data = grid
    await db_session.commit()
    first = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert first.status_code == 200, first.text
    prompt = first.json()['reaction_prompt']
    assert prompt['reactor_character_id'] == ward.id and prompt['attacker_id'] == 'guard', first.text
    # A return without contacts completes inline and keeps the ordinary damage
    # response shape. The refreshed public combat is authoritative for position.
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200, snapshot.text
    assert snapshot.json()['entity_positions'][ward.id] == {'x': 5, 'y': 7}
    rebuke = {**choice(ward, combat, prompt, 'hellish_rebuke'), 'target_id': 'guard'}
    combat_server_dice(d20=[1], damage=[5])
    done = await client.post(url+'/reaction', headers=headers, json=rebuke)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    assert done.json()['maneuver_effect']['distance_ft'] == 15
    for row in (passenger, ward, combat):
        await db_session.refresh(row)
    assert passenger.hp_current == (57 if hazard else 60)
    assert ward.spell_slots['1st'] == 1
    assert '_movement_return_after' not in combat.turn_states[ward.id]
    replay = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
    assert replay.json()['damage_rolls'] == first.json()['damage_rolls']


async def test_first_ready_arrival_precedes_second_ready_on_same_push_square(client, db_session,
        pushing_battle, combat_server_dice):
    session, combat, _, ward, headers, url, _ = pushing_battle
    passenger, damage = await setup(client, db_session, pushing_battle, combat_server_dice)
    guard = next(enemy for enemy in session.game_state['enemies'] if enemy['id'] == 'guard')
    second = {**deepcopy(guard), 'id': 'guard2', 'name': 'Second guard'}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], second]}
    combat.turn_order = [*combat.turn_order, {'character_id': 'guard2', 'is_enemy': True}]
    combat.entity_positions = {**combat.entity_positions, 'guard2': {'x': 6, 'y': 9}}
    held = deepcopy(combat.turn_states['guard'])
    held['ready_action'].update(actor_id='guard2', actor_name=second['name'])
    combat.turn_states = {**combat.turn_states, 'guard2': held}
    await db_session.commit()
    combat_server_dice(d20=[20, 10, 1, 1], damage=[3])
    first, current, _ = await to_return(client, pushing_battle, passenger, damage)
    await db_session.refresh(combat)
    assert not combat.turn_states['guard2'].get('reaction_used')
    arrival = choice(passenger, combat, current['reaction_prompt'], 'decline')
    ready = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert ready.status_code == 200 and ready.json()['reaction_prompt']['attacker_id'] == 'guard', ready.text
    rebuke = {**choice(ward, combat, ready.json()['reaction_prompt'], 'hellish_rebuke'), 'target_id': 'guard'}
    combat_server_dice(d20=[1, 10], damage=[5, 5, 3])
    done = await client.post(url+'/reaction', headers=headers, json=rebuke)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    assert done.json()['maneuver_effect']['distance_ft'] == 15
    for row in (ward, combat, session):
        await db_session.refresh(row)
    assert combat.turn_states['guard2']['reaction_used']
    assert ward.hp_current == 100 - first['total_damage'] - 6
    assert ward.spell_slots['1st'] == 1
    assert next(e for e in session.game_state['enemies'] if e['id'] == 'guard')['hp_current'] == 90


@pytest.mark.parametrize('defense', [False, True])
@pytest.mark.parametrize('concentration', [False, True])
@pytest.mark.parametrize('accept', [False, True])
async def test_ready_injury_returns_before_optional_rebuke_and_remaining_push(client, db_session,
        pushing_battle, combat_server_dice, defense, concentration, accept):
    session, combat, hero, ward, headers, url, _ = pushing_battle
    passenger, damage = await setup(client, db_session, pushing_battle, combat_server_dice,
        defense=defense, concentration=concentration)
    first, current, commands = await to_return(client, pushing_battle, passenger, damage,
        defense=defense, concentration=concentration)
    await db_session.refresh(ward)
    assert ward.hp_current == 100 - first['total_damage'] - 3 and ward.spell_slots['1st'] == 2
    arrival = choice(passenger, combat, current['reaction_prompt'], 'decline')
    commands.append(arrival)
    ready = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert ready.status_code == 200, ready.text
    prompt = ready.json()['reaction_prompt']
    assert prompt['reactor_character_id'] == ward.id and prompt['attacker_id'] == 'guard', ready.text
    assert ready.json()['entity_positions'][ward.id] == {'x': 5, 'y': 7}
    assert ready.json()['pending_movement']
    rebuke = {**choice(ward, combat, prompt, 'hellish_rebuke' if accept else 'decline'), 'target_id': 'guard'}
    commands.append(rebuke)
    combat_server_dice(d20=[1], damage=[5])
    one, two = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=rebuke) for _ in range(2)))
    assert one.status_code == two.status_code == 200, (one.text, two.text)
    assert one.json() == two.json()
    current = one.json()
    if not accept:
        # Declining this Ready injury leaves the original weapon's distinct
        # after-damage reaction available once its push has finished.
        assert current['reaction_prompt']['attacker_id'] == hero.id, current
        close = {**choice(ward, combat, current['reaction_prompt'], 'decline'), 'target_id': hero.id}
        commands.append(close)
        reply = await client.post(url+'/reaction', headers=headers, json=close)
        assert reply.status_code == 200, reply.text
        current = reply.json()
    assert not current['reaction_prompt'] and not current['pending_movement'], current
    for path, payload in [('/damage-roll', damage), *[('/reaction', item) for item in commands]]:
        replay = await client.post(url+path, headers=headers, json=payload)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        assert not replay.json()['pending_movement'] and replay.json()['maneuver_effect']['distance_ft'] == 15, replay.text
        assert replay.json()['entity_positions'][ward.id] == {'x': 5, 'y': 9}
        if path == '/damage-roll':
            assert replay.json()['damage_rolls'] == first['damage_rolls'] and replay.json()['total_damage'] == first['total_damage']
    for item in (session, combat, hero, ward, passenger):
        await db_session.refresh(item)
    assert ward.hp_current == 100 - first['total_damage'] - 3 and passenger.hp_current == 57
    assert ward.spell_slots['1st'] == (1 if accept else 2)
    assert next(e for e in session.game_state['enemies'] if e['id'] == 'guard')['hp_current'] == (90 if accept else 100)
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[ward.id]['movement_used'] == 3
    assert not any(row.get('_movement_return_after') or row.get('pending_active_aftermath')
        or row.get('pending_movement_continuation') for row in combat.turn_states.values())


@pytest.mark.parametrize('phase', ['damage', 'defense', 'concentration', 'return', 'rebuke'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_push_return_rebuke_transaction_faults_keep_all_receipts(client, db_session, pushing_battle,
        combat_server_dice, monkeypatch, phase, after_commit):
    from api.combat import attack_rolls
    from services import combat_pushing_move_continuation_service as pushing, state_revision_service
    session, combat, hero, ward, headers, url, _ = pushing_battle
    passenger, damage = await setup(client, db_session, pushing_battle, combat_server_dice, defense=True, concentration=True)
    current, commands = None, []
    for step in ('damage', 'defense', 'concentration', 'return', 'rebuke'):
        reactor = passenger if step == 'return' else ward
        endpoint = '/damage-roll' if step == 'damage' else '/reaction'
        command = damage if step == 'damage' else choice(reactor, combat, current['reaction_prompt'],
            'hellish_rebuke' if step == 'rebuke' else 'decline')
        if step == 'rebuke':
            command['target_id'] = 'guard'
            combat_server_dice(d20=[1], damage=[5])
        commands.append((endpoint, command))
        if step == phase:
            module = attack_rolls if step == 'damage' else state_revision_service if step == 'return' else pushing
            original = module.commit_revisioned
            async def fail(db, session, **options):
                if after_commit:
                    await original(db, session, **options)
                raise RuntimeError('push rebuke commit fault')
            monkeypatch.setattr(module, 'commit_revisioned', fail)
            with pytest.raises(RuntimeError, match='push rebuke commit fault'):
                await client.post(url+endpoint, headers=headers, json=command)
            monkeypatch.setattr(module, 'commit_revisioned', original)
            if not after_commit:
                combat_server_dice(d20=[20, 10, 1, 1] if step == 'damage' else [1], damage=[5 if step == 'rebuke' else 3])
        one, two = await asyncio.gather(*(client.post(url+endpoint, headers=headers, json=command) for _ in range(2)))
        assert one.status_code == two.status_code == 200, (one.text, two.text)
        assert one.json() == two.json()
        current = one.json()
    assert not current['reaction_prompt'] and current['maneuver_effect']['distance_ft'] == 15, current
    for endpoint, command in commands:
        replay = await client.post(url+endpoint, headers=headers, json=command)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        assert not replay.json()['pending_save'] and not replay.json()['pending_movement'], replay.text
        assert replay.json()['maneuver_effect']['distance_ft'] == 15
    root = (await client.post(url+'/damage-roll', headers=headers, json=damage)).json()
    for item in (session, combat, hero, ward, passenger):
        await db_session.refresh(item)
    assert ward.hp_current == 100 - root['total_damage'] - 3 and passenger.hp_current == 57
    assert ward.spell_slots['1st'] == 1 and hero.class_resources['superiority_dice_remaining'] == 2
    assert next(e for e in session.game_state['enemies'] if e['id'] == 'guard')['hp_current'] == 90


async def test_return_ready_consumes_reaction_before_rebuke_is_offered(client, db_session, pushing_battle,
        combat_server_dice):
    from services.combat_ready_action_service import build_ready_attack_payload
    _, combat, _, ward, headers, url, _ = pushing_battle
    passenger, damage = await setup(client, db_session, pushing_battle, combat_server_dice)
    combat.turn_states = {**combat.turn_states, ward.id: {**combat.turn_states[ward.id],
        'ready_action': build_ready_attack_payload(actor_id=ward.id, actor_name=ward.name,
            target_id=passenger.id, target_name=passenger.name, is_ranged=False)}}
    # Keep the actual return within this Ready weapon's reach.
    from services.combat_banishment_service import LEDGER_KEY
    grid = deepcopy(combat.grid_data)
    target = grid[LEDGER_KEY]['casts']['push-return']['targets'][passenger.id]
    target['origin'] = {'x': 4, 'y': 7}
    grid['4_7'] = grid.pop('11_8')
    combat.grid_data = grid
    await db_session.commit()
    _, current, _ = await to_return(client, pushing_battle, passenger, damage)
    arrival = choice(passenger, combat, current['reaction_prompt'], 'decline')
    ready = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert ready.status_code == 200, ready.text
    release = choice(ward, combat, ready.json()['reaction_prompt'], 'ready_attack')
    combat_server_dice(d20=[1], damage=[3])
    done = await client.post(url+'/reaction', headers=headers, json=release)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    assert done.json()['maneuver_effect']['distance_ft'] == 15
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.spell_slots['1st'] == 2 and combat.turn_states[ward.id]['reaction_used']


@pytest.mark.parametrize('lethal', [False, True])
async def test_rebuke_causes_second_return_before_push_and_cleanup(client, db_session, pushing_battle,
        combat_server_dice, lethal):
    from uuid import uuid4
    from models import Character
    from services.character_control_service import set_character_control
    from services.combat_banishment_service import begin_banishment
    session, combat, hero, ward, headers, url, _ = pushing_battle
    passenger, damage = await setup(client, db_session, pushing_battle, combat_server_dice)
    other = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id,
        name='Second return', race='Human', char_class='Fighter', level=13, hp_current=60,
        ability_scores=deepcopy(passenger.ability_scores), derived=deepcopy(passenger.derived), is_player=False,
        class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'})
    db_session.add(other)
    session.game_state = {**session.game_state, 'companion_ids': [*session.game_state['companion_ids'], other.id],
        'enemies': [{**e, 'hp_current': 5 if lethal else 100, 'concentration': 'Banishment'} if e['id'] == 'guard'
            else {**e, 'hp_current': 0 if lethal else e['hp_current']} for e in session.game_state['enemies']]}
    set_character_control(session, other, user_id=hero.user_id)
    combat.turn_order = [*combat.turn_order, {'character_id': other.id, 'is_enemy': False}]
    combat.entity_positions = {**combat.entity_positions, other.id: {'x': 12, 'y': 8}}
    combat.grid_data = {**combat.grid_data, '12_8': deepcopy(combat.grid_data['11_8'])}
    await begin_banishment(db_session, session=session, combat=combat, caster_id='guard',
        target_ids=[other.id], spell_level=4, cast_id='guard-return')
    await db_session.commit()
    first, current, commands = await to_return(client, pushing_battle, passenger, damage)
    arrival = choice(passenger, combat, current['reaction_prompt'], 'decline')
    commands.append(arrival)
    ready = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert ready.status_code == 200, ready.text
    rebuke = {**choice(ward, combat, ready.json()['reaction_prompt'], 'hellish_rebuke'), 'target_id': 'guard'}
    commands.append(rebuke)
    combat_server_dice(d20=[1], damage=[5])
    second = await client.post(url+'/reaction', headers=headers, json=rebuke)
    assert second.status_code == 200 and not second.json()['combat_over'], second.text
    assert second.json()['reaction_prompt']['reactor_character_id'] == other.id, second.text
    assert second.json()['entity_positions'][ward.id] == {'x': 5, 'y': 7}
    second_arrival = choice(other, combat, second.json()['reaction_prompt'], 'decline')
    commands.append(second_arrival)
    done = await client.post(url+'/reaction', headers=headers, json=second_arrival)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    assert done.json()['combat_over'] == lethal and done.json()['maneuver_effect']['distance_ft'] == 15
    assert len(done.json()['banishment_return']['hazards']) == 2
    for endpoint, command in [('/damage-roll', damage), *[('/reaction', item) for item in commands]]:
        replay = await client.post(url+endpoint, headers=headers, json=command)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        assert len(replay.json()['banishment_return']['hazards']) == 2 and replay.json()['combat_over'] == lethal, replay.text
    for item in (session, hero, ward, passenger, other):
        await db_session.refresh(item)
    assert ward.hp_current == 100 - first['total_damage'] - 3 and passenger.hp_current == 57 and other.hp_current == 55
    assert ward.spell_slots['1st'] == 1 and hero.class_resources['superiority_dice_remaining'] == 2


@pytest.mark.parametrize('absent', ['dead', 'banished'])
async def test_delayed_rebuke_rechecks_attacker_after_intervening_state_change(client, db_session,
        pushing_battle, combat_server_dice, absent):
    from services.combat_banishment_service import begin_banishment
    session, combat, hero, ward, headers, url, _ = pushing_battle
    passenger, damage = await setup(client, db_session, pushing_battle, combat_server_dice)
    _, current, _ = await to_return(client, pushing_battle, passenger, damage)
    for item in (session, combat, hero, ward):
        await db_session.refresh(item)
    if absent == 'dead':
        session.game_state = {**session.game_state, 'enemies': [{**e, 'hp_current': 0} if e['id'] == 'guard' else e
            for e in session.game_state['enemies']]}
    else:
        hero.concentration = 'Banishment'
        await begin_banishment(db_session, session=session, combat=combat, caster_id=hero.id,
            target_ids=['guard'], spell_level=4, cast_id='intervening-guard-banishment')
    await db_session.commit()
    arrival = choice(passenger, combat, current['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert done.status_code == 200 and done.json()['maneuver_effect']['distance_ft'] == 15, done.text
    # The original weapon can still offer a different, legal after-damage window.
    assert done.json()['reaction_prompt']['attacker_id'] == hero.id, done.text
    close = {**choice(ward, combat, done.json()['reaction_prompt'], 'decline'), 'target_id': hero.id}
    final = await client.post(url+'/reaction', headers=headers, json=close)
    assert final.status_code == 200 and not final.json()['reaction_prompt'], final.text
    await db_session.refresh(ward)
    assert ward.spell_slots['1st'] == 2


async def test_return_then_rebuke_follow_current_controllers_and_hide_saved_injury(client, db_session,
        pushing_battle, combat_server_dice, monkeypatch):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from uuid import uuid4
    from api.auth import create_token
    from models import SessionMember, User
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, combat, hero, ward, headers, url, _ = pushing_battle
    passenger, damage = await setup(client, db_session, pushing_battle, combat_server_dice)
    guest = User(id=str(uuid4()), username=f'push-rebuke-{uuid4()}', password_hash='unused')
    db_session.add(guest)
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    now = datetime.utcnow()
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id,
        character_id=hero.id, role='host', last_seen_at=now), SessionMember(session_id=session.id,
        user_id=guest.id, role='player', last_seen_at=now)])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    first, current, _ = await to_return(client, pushing_battle, passenger, damage)
    await db_session.refresh(combat)
    assert combat.turn_states[ward.id]['_movement_return_after']['pending_hit']['attacker_id'] == 'guard'
    await db_session.refresh(session)
    set_character_control(session, passenger, user_id=guest.id)
    await db_session.commit()
    arrival = choice(passenger, combat, current['reaction_prompt'], 'decline')
    assert (await client.post(url+'/reaction', headers=headers, json=arrival)).status_code == 403
    ready = await client.post(url+'/reaction', headers=guest_headers, json=arrival)
    assert ready.status_code == 200 and ready.json()['reaction_prompt'] is None, ready.text
    mine = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert mine.status_code == 200 and mine.json()['reaction_prompt']['reactor_character_id'] == ward.id, mine.text
    rebuke = {**choice(ward, combat, mine.json()['reaction_prompt'], 'hellish_rebuke'), 'target_id': 'guard'}
    assert (await client.post(url+'/reaction', headers=guest_headers, json=rebuke)).status_code == 403
    await db_session.refresh(session)
    set_character_control(session, ward, user_id=guest.id)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=headers, json=rebuke)).status_code == 403
    hidden = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert hidden.status_code == 200 and hidden.json()['reaction_prompt'] is None, hidden.text
    combat_server_dice(d20=[1], damage=[5])
    done = await client.post(url+'/reaction', headers=guest_headers, json=rebuke)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    assert done.json()['maneuver_effect']['distance_ft'] == 15
    packets = [call.args[2] for call in sent.await_args_list]
    assert packets and any(packet.get('banishment_return') for packet in packets)
    for packet in [first, ready.json(), mine.json(), hidden.json(), done.json(), *packets]:
        assert all(key not in str(packet) for key in ('_movement_return_after', '_banishment_return_command',
            'attack_aftermath', 'pushing_progress', 'after_damage_events', 'child_receipts', 'pending_hit'))
