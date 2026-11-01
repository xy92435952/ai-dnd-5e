"""Established touch follows real walking, not a returned final coordinate."""
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from schemas.physical_damage import TouchPosition
from services.gameplay_domain import read_gameplay_state, write_gameplay_state, public_gameplay_state
from services.long_casting_clock_service import world_tick, enter_combat_clock
from tests.integration.test_long_casting_player import player_cast, view, body, post  # noqa: F401
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_mending_precontact import touch, start_and_finish
from tests.integration.test_mending_perception import arrange
from tests.integration.test_exploration_approach import intent, post as approach
from tests.integration.test_movement_incoming_reactions import incoming_battle, choice  # noqa: F401

pytestmark = pytest.mark.integration


def contacts(s, c, casting=None):
    state = read_gameplay_state(s).adjudication
    return (state.long_castings[casting].execution.contacts if casting else
        state.mending_contacts[c.id].contacts if c.id in state.mending_contacts else [])


async def move(client, setup, x, y, **extra):
    s, c, combat, h = setup
    request = {'request_id': str(uuid4()), 'combat_id': combat.id, 'entity_id': c.id,
        'expected_turn_token': f'{combat.round_number}:0:{c.id}', 'to_x': x, 'to_y': y, **extra}
    response = await client.post(f'/game/combat/{s.id}/move', headers=h, json=request)
    assert response.status_code == 200, response.text
    return request, response.json()


@pytest.mark.parametrize('holder', ['world', 'peer', 'ground'])
@pytest.mark.parametrize('active', [False, True])
async def test_blind_http_walk_rebases_existing_touch_and_replays_once(client, db_session, fighter_battle, holder, active):
    s, c, combat, h = fighter_battle
    from tests.integration.test_mending_executor import equip
    equip(c)
    target = await arrange(db_session, s, c, holder)
    state = read_gameplay_state(s)
    combat.entity_positions = {key: point.model_dump() for key, point in state.world.physical_scene.positions.items()}
    # Ground touch in combat also requires the item's trusted encounter anchor.
    if holder == 'ground':
        ground = deepcopy(s.game_state['ground_items'])
        ground[0].update(combat_id=combat.id, position={'x': 6, 'y': 5})
        s.game_state = {**s.game_state, 'ground_items': ground}
    enter_combat_clock(s, combat)
    await db_session.commit()
    casting = None
    if active:
        first = await post(client, s, h, 'start', body(c, await view(client, s, c, h), spell_name='Mending', target=target))
        casting = first['casting_id']
    else:
        await touch(client, (s, c, h), target)
    for entity in (s, c, combat): await db_session.refresh(entity)
    assert contacts(s, c, casting)
    c.conditions = ['blinded']
    await db_session.commit()
    before = deepcopy((c.equipment, c.spell_slots))
    request, result = await move(client, fighter_battle, 5, 6)
    retry = await client.post(f'/game/combat/{s.id}/move', headers=h, json=request)
    assert retry.status_code == 200 and retry.json() == result
    for entity in (s, c, combat): await db_session.refresh(entity)
    assert combat.turn_states[c.id]['movement_used'] == 1
    assert contacts(s, c, casting)[0].origin == TouchPosition(x=5, y=6)
    assert (c.equipment, c.spell_slots) == before
    async with AsyncSession(db_session.bind, expire_on_commit=False) as cold:
        saved = await cold.get(type(s), s.id)
        assert contacts(saved, c, casting) == contacts(s, c, casting)
        assert 'contacts' not in str(public_gameplay_state(saved, viewer_character_id=c.id))
    fresh = await view(client, s, c, h)
    if active:
        assert fresh['casting']['touch_confirmed'] and not fresh['casting'].get('interrupted_reason')
        # A real new casting action in the next round consumes the relocated evidence.
        from services.long_casting_clock_service import advance_combat_clock
        from services.combat_turn_state_service import save_turn_state
        combat.round_number += 1
        await advance_combat_clock(db_session, s, combat, previous_round=1)
        save_turn_state(combat, c.id, {'action_used': False, 'attacks_made': 0})
        await db_session.commit()
        continued = await post(client, s, h, 'continue', body(c, await view(client, s, c, h), casting_id=casting))
        assert continued['credited_rounds'] == 2 and continued['phase'] == 'casting'
    else:
        assert next(row for row in fresh['targets'] if row['target'] == target)['touch_prepared']


@pytest.mark.parametrize('kind', ['leave', 'jump'])
async def test_real_walk_return_or_jump_does_not_reacquire_contact(client, db_session, fighter_battle, kind):
    s, c, combat, h = fighter_battle
    target = await arrange(db_session, s, c, 'world')
    combat.entity_positions = {c.id: {'x': 5, 'y': 5}, 'physical-1': {'x': 6, 'y': 5}}
    enter_combat_clock(s, combat)
    await db_session.commit()
    old, _ = await touch(client, (s, c, h), target)
    await db_session.refresh(c)
    c.conditions = ['blinded']
    await db_session.commit()
    await move(client, fighter_battle, 5, 6 if kind == 'jump' else 7, **({'jump_mode': 'standing'} if kind == 'jump' else {}))
    await move(client, fighter_battle, 5, 5)
    await db_session.refresh(s)
    assert not contacts(s, c)
    await post(client, s, h, 'touch', old)
    assert not (await view(client, s, c, h))['targets']


async def walking_scene(db, s, c):
    target = await arrange(db, s, c, 'world')
    state = read_gameplay_state(s)
    state.world.entities['waypoint'] = state.world.entities['physical-1'].model_copy(
        update={'id': 'waypoint', 'name': 'Known waypoint', 'physical_damage': None})
    scene = state.world.physical_scene
    scene.width, scene.height = 12, 12
    scene.positions['waypoint'] = TouchPosition(x=7, y=7)
    write_gameplay_state(s, state)
    await db.commit()
    return target


async def test_voluntary_reaction_walk_keeps_contact_but_holder_movement_breaks_it(client, db_session, fighter_battle):
    from services.combat_reaction_movement_service import execute_reaction_movement
    from services.mending_contact_events_service import forget_displaced_contacts
    s, c, combat, h = fighter_battle
    target = await arrange(db_session, s, c, 'world')
    combat.entity_positions = {c.id: {'x': 5, 'y': 5}, 'physical-1': {'x': 6, 'y': 5}}
    enter_combat_clock(s, combat)
    await db_session.commit()
    await touch(client, (s, c, h), target)
    for entity in (s, c, combat): await db_session.refresh(entity)
    result = await execute_reaction_movement(db_session, session=s, combat=combat, actor=c,
        path=[{'x': 5, 'y': 6}, {'x': 6, 'y': 6}], protected_target_id=None)
    assert result['distance_ft'] == 10
    assert contacts(s, c)[0].origin == TouchPosition(x=6, y=6)
    await db_session.commit()
    await db_session.refresh(s)
    assert contacts(s, c)[0].origin == TouchPosition(x=6, y=6)
    # A separately moving holder is not evidence that the caster followed it.
    forget_displaced_contacts(s, combat.entity_positions,
        {**combat.entity_positions, 'physical-1': {'x': 7, 'y': 5}})
    assert not contacts(s, c)


@pytest.mark.parametrize('leave_reach', [False, True])
async def test_ready_pause_saves_relocated_contact_and_resumes_actual_remaining_route(
        client, db_session, incoming_battle, combat_server_dice, leave_reach):
    from tests.integration.test_ready_incoming_reactions import prepare_ready
    s, c, combat, h, _ = incoming_battle
    request = await prepare_ready(db_session, incoming_battle)
    fighter = {key: deepcopy(getattr(c, key)) for key in ('char_class', 'subclass', 'level', 'derived', 'equipment')}
    target = await arrange(db_session, s, c, 'world')
    for key, value in fighter.items(): setattr(c, key, value)
    combat.entity_positions = {c.id: {'x': 7, 'y': 5}, 'enemy': {'x': 5, 'y': 6}, 'physical-1': {'x': 7, 'y': 6}}
    enter_combat_clock(s, combat)
    request['to_x'] = 5 if leave_reach else 6
    await db_session.commit()
    await touch(client, (s, c, h), target)
    combat_server_dice(d20=[19], damage=[4])
    url = f'/game/combat/{s.id}'
    response = await client.post(url + '/move', headers=h, json=request)
    assert response.status_code == 200, response.text
    pending = response.json()
    assert pending['pending_movement'] and pending['x'] == 6
    await db_session.refresh(s)
    assert contacts(s, c)[0].origin == TouchPosition(x=6, y=5)
    assert (await client.post(url + '/move', headers=h, json=request)).json() == pending
    async with AsyncSession(db_session.bind, expire_on_commit=False) as cold:
        saved = await cold.get(type(s), s.id)
        assert contacts(saved, c)[0].origin == TouchPosition(x=6, y=5)
    combat_server_dice(d20=[1], damage=[3])
    decision = choice(c, combat, pending['reaction_prompt'])
    resumed = await client.post(url + '/reaction', headers=h, json=decision)
    assert resumed.status_code == 200, resumed.text
    final = resumed.json()['movement_result']
    assert final['x'] == (5 if leave_reach else 6)
    assert final['movement_cost'] == (2 if leave_reach else 1)
    await db_session.refresh(s)
    assert bool(contacts(s, c)) is not leave_reach
    assert (await client.post(url + '/reaction', headers=h, json=decision)).json() == resumed.json()
    assert (await client.post(url + '/move', headers=h, json=request)).json() == final


async def test_moved_contact_follows_formal_control_handoff_and_original_receipt(client, db_session, player_cast, sample_user):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    s, c, h = player_cast
    target = await walking_scene(db_session, s, c)
    guest = User(id=str(uuid4()), username='contact-walk-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    s.is_multiplayer, s.host_user_id = True, sample_user.id
    host = SessionMember(session_id=s.id, user_id=sample_user.id, character_id=c.id, role='host', last_seen_at=datetime.utcnow())
    seat = SessionMember(session_id=s.id, user_id=guest.id, role='player', last_seen_at=datetime.utcnow())
    db_session.add_all([host, seat])
    await db_session.commit()
    await touch(client, player_cast, target)
    request = await intent(client, player_cast, target='waypoint')
    first = await approach(client, player_cast, request)
    for entity in (s, c): await db_session.refresh(entity)
    set_character_control(s, c, user_id=guest.id)
    host.character_id, seat.character_id = None, c.id
    c.conditions = ['blinded']
    await db_session.commit()
    await approach(client, player_cast, request, 403)
    new_setup = (s, c, {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'})
    assert (await approach(client, new_setup, request))['distance_feet'] == first['distance_feet']
    assert (await start_and_finish(client, new_setup, target))['phase'] == 'completed'
    await db_session.refresh(s)
    assert world_tick(s) == 12


@pytest.mark.parametrize('active', [False, True])
async def test_exploration_walk_shared_time_and_blind_completion(client, db_session, player_cast, active):
    s, c, h = player_cast
    target = await walking_scene(db_session, s, c)
    first = None
    if active:
        first = await post(client, s, h, 'start', body(c, await view(client, s, c, h), spell_name='Mending', target=target))
    else:
        await touch(client, player_cast, target)
    request = await intent(client, player_cast, target='waypoint')
    result = await approach(client, player_cast, request)
    assert result['status'] == 'moved' and result['elapsed_seconds'] == 6 and result['distance_feet'] == 5
    assert await approach(client, player_cast, request) == result
    for entity in (s, c): await db_session.refresh(entity)
    assert world_tick(s) == 2
    assert contacts(s, c, first['casting_id'] if first else None)[0].origin == TouchPosition(x=6, y=6)
    c.conditions = ['blinded']
    await db_session.commit()
    if active:
        for _ in range(8):
            result = await post(client, s, h, 'continue', body(c, await view(client, s, c, h), casting_id=first['casting_id']))
    else:
        result = await start_and_finish(client, player_cast, target)
    assert result['phase'] == 'completed'
    await db_session.refresh(s)
    assert world_tick(s) == (10 if active else 12)
    assert read_gameplay_state(s).world.entities['physical-1'].physical_damage.breaks[0].repaired


@pytest.mark.parametrize('after_commit', [False, True])
async def test_walk_commit_uncertainty_restores_one_contact_and_one_interval(client, db_session, player_cast, monkeypatch, after_commit):
    s, c, _ = player_cast
    target = await walking_scene(db_session, s, c)
    await touch(client, player_cast, target)
    await db_session.refresh(s)
    original = deepcopy(s.game_state)
    request = await intent(client, player_cast, target='waypoint')
    real_commit = AsyncSession.commit
    armed = True
    async def fail_once(db):
        nonlocal armed
        if armed:
            armed = False
            if after_commit: await real_commit(db)
            raise RuntimeError('injected contact walk commit uncertainty')
        await real_commit(db)
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, 'commit', fail_once)
        with pytest.raises(RuntimeError, match='injected contact walk'):
            await client.post(f'/game/sessions/{s.id}/approach', headers=player_cast[2], json=request)
    await db_session.refresh(s)
    await db_session.refresh(c)
    if not after_commit: assert s.game_state == original
    restored = await approach(client, player_cast, request)
    assert restored['elapsed_seconds'] == 6
    await db_session.refresh(s)
    assert world_tick(s) == 2 and contacts(s, c)[0].origin == TouchPosition(x=6, y=6)


@pytest.mark.parametrize('change', ['none', 'terrain_object', 'detour', 'closed_detour', 'teleport', 'height',
    'holder', 'wall', 'malformed', 'stale_origin', 'stale_copy'])
async def test_path_relocation_is_monotonic_and_checks_every_step(client, db_session, player_cast, change):
    from services.mending_contact_walk_service import walk_contacts
    s, c, _ = player_cast
    target = await walking_scene(db_session, s, c)
    await touch(client, player_cast, target)
    await db_session.refresh(s)
    stale = read_gameplay_state(s)
    before = {key: point.model_dump() for key, point in stale.world.physical_scene.positions.items()}
    path = [{'x': 5, 'y': 6}]
    grid = {}
    if change == 'detour': path = [{'x': 4, 'y': 5}, {'x': 5, 'y': 6}]
    if change == 'closed_detour': path = [{'x': 4, 'y': 5}, {'x': 5, 'y': 5}]
    if change == 'terrain_object': grid = {'5_6': {'terrain': 'difficult'}}
    if change == 'teleport': path = [{'x': 7, 'y': 6}]
    if change == 'height': path[0]['z'] = 1
    if change == 'wall': grid = {'6_5': 'wall'}
    if change == 'malformed': path = [{'x': 'unknown', 'y': 6}]
    if change == 'stale_origin': before[c.id] = {'x': 4, 'y': 6}
    after = {**before, c.id: path[-1]}
    if change == 'holder': after['physical-1'] = {'x': 6, 'y': 6}
    walk_contacts(s, actor_id=c.id, before=before, after=after, grid=grid, path=path)
    if change == 'stale_copy':
        assert contacts(s, c)
        write_gameplay_state(s, stale)
        assert not contacts(s, c)
    else:
        assert bool(contacts(s, c)) == (change in {'none', 'terrain_object'})
    await db_session.rollback()
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert contacts(s, c)[0].origin == TouchPosition(x=5, y=5)
