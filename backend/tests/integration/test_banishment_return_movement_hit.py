"""Movement-hit maneuvers retain their paid parent across actual arrivals."""
import asyncio
from copy import deepcopy

import pytest

from services.combat_banishment_service import begin_banishment
from services.combat_ready_action_service import build_ready_attack_payload
from tests.integration.test_reaction_maneuvering import setup_ready, movement_choice
from tests.integration.test_reaction_sweeping import add_secondary
from tests.integration.test_ready_precision import incoming_battle  # noqa: F401
from tests.integration.test_indomitable_hazards import choice

pytestmark = pytest.mark.integration


async def setup(client, db, fixture, dice, *, mode='hazard', concentration=False):
    result = await setup_ready(client, db, fixture, dice)
    session, hero, actor, ally, combat, headers, url, move, release, command, first = result
    for obj in (session, hero, actor, ally, combat):
        await db.refresh(obj)
    ally.concentration = 'Banishment'
    ally.level = 13
    ally.class_resources = {**ally.class_resources, 'indomitable_remaining': int(concentration)}
    passenger = await add_secondary(db, session, combat, actor, {'x': 14, 'y': 8})
    passenger.level = 13
    passenger.class_resources = {**passenger.class_resources, 'native_plane': 'astral', 'indomitable_remaining': 2}
    combat.grid_data = {'14_8': {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire',
        'save_ability': 'dex', 'save_dc': 20, 'no_damage_on_save': True}}
    if mode == 'hazard':
        combat.grid_data = {**combat.grid_data, '11_4': {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'}}
    else:
        guard = {'id': 'guard', 'name': 'Guard', 'hp_current': 100, 'conditions': [],
            'derived': {'hp_max': 100, 'ac': 10, 'attack_bonus': 10, 'damage_dice': '1d6', 'damage_type': 'slashing'}}
        session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], guard]}
        combat.turn_order = [*combat.turn_order, {'character_id': 'guard', 'is_enemy': True}]
        combat.entity_positions = {**combat.entity_positions, 'guard': {'x': 9 if mode == 'opportunity' else 11, 'y': 5}}
        if mode == 'ready':
            combat.turn_states = {**combat.turn_states, 'guard': {'ready_action': build_ready_attack_payload(
                actor_id='guard', actor_name='Guard', target_id=ally.id, target_name=ally.name, is_ranged=False)}}
    await db.flush()
    await begin_banishment(db, session=session, combat=combat, caster_id=ally.id,
        target_ids=[passenger.id], spell_level=4, cast_id='movement-hit-return')
    await db.commit()
    return (*result, passenger)


@pytest.mark.parametrize('mode', ['hazard', 'opportunity', 'ready'])
@pytest.mark.parametrize('concentration', [False, True])
async def test_embedded_maneuver_waits_for_arrival_then_resumes_original_move(client, db_session,
        incoming_battle, combat_server_dice, mode, concentration):
    session, hero, actor, ally, combat, headers, url, move, release, command, first, passenger = await setup(
        client, db_session, incoming_battle, combat_server_dice, mode=mode, concentration=concentration)
    answer = movement_choice(ally, combat, first['reaction_prompt'])
    combat_server_dice(d20=[1, 1] if mode == 'hazard' else [15, 1, 1], damage=[6, 5])
    waiting = await client.post(url+'/reaction', headers=headers, json=answer)
    assert waiting.status_code == 200, waiting.text
    commands = [release, command, answer]
    if concentration:
        check = choice(ally, combat, waiting.json()['reaction_prompt'], 'decline')
        commands.append(check)
        waiting = await client.post(url+'/reaction', headers=headers, json=check)
        assert waiting.status_code == 200, waiting.text
    assert waiting.json()['reaction_prompt']['reactor_character_id'] == passenger.id, waiting.text
    assert waiting.json()['pending_movement'] and waiting.json()['return_movement']
    await db_session.refresh(combat)
    assert combat.entity_positions[ally.id] == {'x': 10 if mode == 'opportunity' else 11, 'y': 4}
    assert len(combat.grid_data['_banishment_return_command']['nested_frames']) == 2
    finish = choice(passenger, combat, waiting.json()['reaction_prompt'], 'decline')
    commands.append(finish)
    a, b = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=finish) for _ in range(2)))
    assert a.status_code == b.status_code == 200 and a.json() == b.json(), (a.text, b.text)
    assert not a.json()['reaction_prompt'] and not a.json()['pending_movement'], a.text
    for path, body in [('/move', move), *[('/reaction', body) for body in commands]]:
        replay = await client.post(url+path, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'] and not replay.json()['pending_movement'], replay.text
        assert 'return_checkpoint' not in replay.text and 'nested_frames' not in replay.text
    for obj in (hero, actor, ally, passenger, combat):
        await db_session.refresh(obj)
    assert hero.hp_current == 39 and ally.hp_current == 44 and passenger.hp_current == 45
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert combat.entity_positions[ally.id] == {'x': 12, 'y': 4}
    assert combat.turn_states[ally.id]['movement_used'] == 3 and combat.turn_states[ally.id]['reaction_used']
    assert not any(state.get('pending_movement_continuation') for state in combat.turn_states.values())


async def setup_push(client, db_session, incoming_battle, combat_server_dice, phase='hazard', *, bind=True):
    from services.combat_pushing_service import plan_push
    from tests.integration.test_ready_hit_maneuvers import stage
    from tests.integration.test_reaction_pushing import select
    session, hero, actor, combat, headers, url, move, release, prompt = await stage(
        client, db_session, incoming_battle, combat_server_dice, 'pushing')
    for row in (session, hero, actor, combat):
        await db_session.refresh(row)
    hero.concentration = 'Banishment' if bind else None
    plan = plan_push(combat, source_id=actor.id, target_id=hero.id, distance_ft=15)
    passenger = await add_secondary(db_session, session, combat, actor, {'x': 14, 'y': 8})
    passenger.level = 13
    passenger.class_resources = {**passenger.class_resources, 'native_plane': 'astral', 'indomitable_remaining': 2}
    combat.grid_data = {'14_8': {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire',
        'save_ability': 'dex', 'save_dc': 20, 'no_damage_on_save': True}}
    if phase == 'hazard':
        p = plan['path'][0]
        combat.grid_data = {**combat.grid_data, f"{p['x']}_{p['y']}": {
            'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'}}
    if phase == 'ready':
        guard = {'id': 'guard', 'name': 'Guard', 'hp_current': 100, 'conditions': [],
            'derived': {'hp_max': 100, 'ac': 10, 'attack_bonus': 10, 'damage_dice': '1d6', 'damage_type': 'slashing'}}
        session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], guard]}
        combat.turn_order = [*combat.turn_order, {'character_id': 'guard', 'is_enemy': True}]
        combat.entity_positions = {**combat.entity_positions, 'guard': {'x': 8, 'y': 6}}
        combat.turn_states = {**combat.turn_states, 'guard': {'ready_action': build_ready_attack_payload(
            actor_id='guard', actor_name='Guard', target_id=hero.id, target_name=hero.name, is_ranged=False)}}
    await db_session.flush()
    if bind:
        await begin_banishment(db_session, session=session, combat=combat, caster_id=hero.id,
            target_ids=[passenger.id], spell_level=4, cast_id='movement-push-return')
    await db_session.commit()
    command = select(actor, combat, prompt)
    return session, hero, actor, combat, headers, url, move, release, command, passenger, plan


@pytest.mark.parametrize('phase', ['primary', 'hazard', 'ready'])
async def test_embedded_push_keeps_original_hit_and_remaining_forced_route(
        client, db_session, incoming_battle, combat_server_dice, phase):
    session, hero, actor, combat, headers, url, move, release, command, passenger, plan = await setup_push(
        client, db_session, incoming_battle, combat_server_dice, phase)
    combat_server_dice(d20={'primary': [1, 1, 1], 'hazard': [1, 20, 1, 1], 'ready': [1, 20, 15, 1, 1]}[phase],
        damage=[5, 5] if phase == 'primary' else [5, 6, 5])
    waiting = await client.post(url+'/reaction', headers=headers, json=command)
    assert waiting.status_code == 200, waiting.text
    assert waiting.json()['reaction_prompt']['reactor_character_id'] == passenger.id, waiting.text
    assert waiting.json()['pending_movement'] and waiting.json()['return_movement']
    await db_session.refresh(combat)
    assert combat.entity_positions[hero.id] == (plan['from'] if phase == 'primary' else plan['path'][0])
    assert len(combat.grid_data['_banishment_return_command']['nested_frames']) == 2
    assert 'reaction:'+release['pending_reaction_id'] in [item['key'] for item in combat.grid_data['_banishment_return_command']['movement_receipts']]
    finish = choice(passenger, combat, waiting.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=finish)
    assert done.status_code == 200 and not done.json()['reaction_prompt'] and not done.json()['pending_movement'], done.text
    for row in (hero, actor, passenger, combat):
        await db_session.refresh(row)
    assert hero.hp_current == (39 if phase == 'primary' else 33) and passenger.hp_current == 45
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert combat.entity_positions[hero.id] == plan['to']
    assert combat.turn_states[hero.id]['movement_used'] == 1
    for path, body in [('/move', move), *[('/reaction', body) for body in (release, command, finish)]]:
        replay = await client.post(url+path, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'] and not replay.json()['pending_movement'], replay.text
        assert 'return_checkpoint' not in replay.text and 'nested_frames' not in replay.text


@pytest.mark.parametrize('kind', ['maneuver', 'push'])
@pytest.mark.parametrize('phase', ['launch', 'return'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_embedded_maneuver_commit_faults_preserve_paid_hit(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, kind, phase, after_commit):
    import importlib
    from services.state_revision_service import COMBAT_BATCH_KEY
    if kind == 'maneuver':
        session, hero, actor, ally, combat, headers, url, move, release, command, first, passenger = await setup(
            client, db_session, incoming_battle, combat_server_dice)
        launch = movement_choice(ally, combat, first['reaction_prompt'])
        roll = lambda: combat_server_dice(d20=[1, 1], damage=[6, 5])
        commands = [release, command, launch]
    else:
        session, hero, actor, combat, headers, url, move, release, launch, passenger, plan = await setup_push(
            client, db_session, incoming_battle, combat_server_dice)
        ally = hero
        roll = lambda: combat_server_dice(d20=[1, 20, 1, 1], damage=[5, 6, 5])
        commands = [release, launch]
    roll()
    body = launch
    if phase == 'return':
        waiting = await client.post(url+'/reaction', headers=headers, json=launch)
        assert waiting.status_code == 200, waiting.text
        body = choice(passenger, combat, waiting.json()['reaction_prompt'], 'decline')
        commands.append(body)
    module = importlib.import_module('services.state_revision_service')
    original = module.commit_revisioned
    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(COMBAT_BATCH_KEY):
            return await original(db, session, **kwargs)
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('movement hit commit fault')
    monkeypatch.setattr(module, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='movement hit commit fault'):
        await client.post(url+'/reaction', headers=headers, json=body)
    await db_session.refresh(ally)
    await db_session.refresh(passenger)
    assert ally.hp_current == ((44 if kind == 'maneuver' else 33)
        if after_commit or phase == 'return' else 50)
    assert passenger.hp_current == (45 if after_commit and phase == 'return' else 50)
    monkeypatch.setattr(module, 'commit_revisioned', original)
    roll()
    recovered = await client.post(url+'/reaction', headers=headers, json=body)
    assert recovered.status_code == 200, recovered.text
    if phase == 'launch':
        finish = choice(passenger, combat, recovered.json()['reaction_prompt'], 'decline')
        commands.append(finish)
        recovered = await client.post(url+'/reaction', headers=headers, json=finish)
    assert recovered.status_code == 200 and not recovered.json()['reaction_prompt'], recovered.text
    for row in (hero, actor, ally, passenger, combat):
        await db_session.refresh(row)
    assert hero.hp_current == (39 if kind == 'maneuver' else 33)
    assert ally.hp_current == (44 if kind == 'maneuver' else 33) and passenger.hp_current == 45
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert combat.entity_positions[ally.id] == ({'x': 12, 'y': 4} if kind == 'maneuver' else plan['to'])
    for path, request in [('/move', move), *[('/reaction', item) for item in commands]]:
        replay = await client.post(url+path, headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['pending_movement'] and not replay.json()['reaction_prompt'], replay.text


async def test_embedded_push_ready_move_waits_for_its_own_return(client, db_session,
        incoming_battle, combat_server_dice):
    from services.combat_ready_action_service import build_ready_move_payload
    session, hero, actor, combat, headers, url, move, release, command, passenger, plan = await setup_push(
        client, db_session, incoming_battle, combat_server_dice, 'primary', bind=False)
    # The moving reactor, rather than the pushed target, owns this Banishment.
    runner = await add_secondary(db_session, session, combat, actor, {'x': 10, 'y': 4})
    runner.concentration = 'Banishment'
    combat.turn_states = {**combat.turn_states, runner.id: {'ready_action': build_ready_move_payload(
        actor_id=runner.id, actor_name=runner.name, target_id=hero.id, target_name=hero.name,
        move_from={'x': 10, 'y': 4}, move_to={'x': 12, 'y': 4}, move_distance=2)}}
    combat.grid_data = {**combat.grid_data, '11_4': {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'}}
    await db_session.flush()
    await begin_banishment(db_session, session=session, combat=combat, caster_id=runner.id,
        target_ids=[passenger.id], spell_level=4, cast_id='pushing-nested-ready')
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+'/reaction', headers=headers, json=command)
    assert first.status_code == 200, first.text
    run = choice(runner, combat, first.json()['reaction_prompt'], 'ready_move')
    combat_server_dice(d20=[1, 1], damage=[6, 5])
    waiting = await client.post(url+'/reaction', headers=headers, json=run)
    assert waiting.status_code == 200, waiting.text
    assert waiting.json()['reaction_prompt']['reactor_character_id'] == passenger.id
    await db_session.refresh(combat)
    assert len(combat.grid_data['_banishment_return_command']['nested_frames']) == 3
    assert combat.entity_positions[hero.id] == plan['path'][0]
    assert combat.entity_positions[runner.id] == {'x': 11, 'y': 4}
    finish = choice(passenger, combat, waiting.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=finish)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    for row in (hero, actor, runner, passenger, combat):
        await db_session.refresh(row)
    assert hero.hp_current == 39 and runner.hp_current == 44 and passenger.hp_current == 45
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert combat.entity_positions[hero.id] == plan['to']
    assert combat.entity_positions[runner.id] == {'x': 12, 'y': 4}
    for path, body in [('/move', move), *[('/reaction', body) for body in (release, command, run, finish)]]:
        replay = await client.post(url+path, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['pending_movement'] and not replay.json()['reaction_prompt'], replay.text


@pytest.mark.parametrize('kind', ['maneuver', 'push'])
async def test_automatic_arrival_preserves_all_early_movement_receipts(client, db_session,
        incoming_battle, combat_server_dice, kind):
    if kind == 'maneuver':
        session, hero, actor, ally, combat, headers, url, move, release, command, first, passenger = await setup(
            client, db_session, incoming_battle, combat_server_dice)
        launch = movement_choice(ally, combat, first['reaction_prompt'])
        roll = lambda: combat_server_dice(d20=[1, 1], damage=[6, 5])
        commands = [release, command, launch]
    else:
        session, hero, actor, combat, headers, url, move, release, launch, passenger, plan = await setup_push(
            client, db_session, incoming_battle, combat_server_dice)
        ally = hero
        roll = lambda: combat_server_dice(d20=[1, 20, 1, 1], damage=[5, 6, 5])
        commands = [release, launch]
    passenger.class_resources = {**passenger.class_resources, 'indomitable_remaining': 0}
    await db_session.commit()
    roll()
    done = await client.post(url+'/reaction', headers=headers, json=launch)
    assert done.status_code == 200 and not done.json()['reaction_prompt'] and not done.json()['pending_movement'], done.text
    for row in (actor, hero, ally, passenger, combat):
        await db_session.refresh(row)
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert hero.hp_current == (39 if kind == 'maneuver' else 33)
    assert ally.hp_current == (44 if kind == 'maneuver' else 33) and passenger.hp_current == 45
    assert combat.entity_positions[ally.id] == ({'x': 12, 'y': 4} if kind == 'maneuver' else plan['to'])
    for path, request in [('/move', move), *[('/reaction', item) for item in commands]]:
        replay = await client.post(url+path, headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['pending_movement'] and not replay.json()['reaction_prompt'], replay.text
