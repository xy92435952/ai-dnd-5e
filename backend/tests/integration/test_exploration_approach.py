"""Intent-only approach: actual HTTP, shared time, privacy and uncertain commits."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models import GameLog
from schemas.physical_damage import TouchPosition
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from tests.integration.test_long_casting_player import player_cast, start, view as casting_view, body, post as casting_post  # noqa: F401
from tests.integration.test_mending_targets import world_target, companion

pytestmark = pytest.mark.integration


@pytest.fixture
async def walking(db_session, player_cast):
    s, c, headers = player_cast
    world_target(s, c)
    state = read_gameplay_state(s)
    scene = state.world.physical_scene
    scene.width, scene.height = 16, 3
    scene.positions[c.id] = TouchPosition(x=0, y=1)
    scene.positions['physical-1'] = TouchPosition(x=15, y=1)
    write_gameplay_state(s, state)
    c.derived = {**c.derived, 'base_speed': 30}
    await db_session.commit()
    return s, c, headers


async def view(client, setup, suffix=''):
    s, c, headers = setup
    response = await client.get(f'/game/sessions/{s.id}/approach/{c.id}{suffix}', headers=headers)
    assert response.status_code == 200, response.text
    for secret in ('physical_scene', 'positions', '_path', 'grid_data', 'physical_damage'):
        assert secret not in response.text
    return response.json()


async def intent(client, setup, *, target='physical-1', mode='walk'):
    fresh = await view(client, setup, f'?mode={mode}')
    return {'request_id': str(uuid4()), 'character_id': setup[1].id,
        'target': {'kind': 'world', 'id': target}, 'mode': mode,
        'expected_world_tick': fresh['world_tick'], 'expected_session_revision': fresh['session_revision']}


async def post(client, setup, request, status=200):
    s, _, headers = setup
    response = await client.post(f'/game/sessions/{s.id}/approach', headers=headers, json=request)
    assert response.status_code == status, response.text
    return response.json()


async def position(db, s, c):
    await db.refresh(s)
    return read_gameplay_state(s).world.physical_scene.positions[c.id]


async def test_partial_route_exactly_once_until_touch_then_no_time(client, db_session, walking):
    s, c, _ = walking
    before, revision = deepcopy(s.game_state), s.session_revision
    for _ in range(2):
        fresh = await view(client, walking)
        assert fresh['targets'][0]['distance_feet'] == 30
    await db_session.refresh(s)
    assert s.game_state == before and s.session_revision == revision
    req = await intent(client, walking)
    a, b = await asyncio.gather(post(client, walking, req), post(client, walking, req))
    assert a == b and a['elapsed_seconds'] == 6 and not a['reached']
    assert (await position(db_session, s, c)).x == 6 and world_tick(s) == 1
    await post(client, walking, await intent(client, walking))
    final = await post(client, walking, await intent(client, walking))
    assert final['reached'] and final['distance_feet'] == 10
    assert (await position(db_session, s, c)).x == 14 and world_tick(s) == 3
    close = await post(client, walking, await intent(client, walking))
    assert close['status'] == 'already_close' and close['elapsed_seconds'] == 0
    await db_session.refresh(s)
    assert world_tick(s) == 3
    logs = list(await db_session.scalars(select(GameLog).where(GameLog.session_id == s.id)))
    assert len([row for row in logs if (row.dice_result or {}).get('type') == 'exploration_approach']) == 3


@pytest.mark.parametrize('change', ['revision', 'tick', 'coordinate', 'duration', 'mode', 'secret', 'old_geometry', 'combat', 'check', 'reaction'])
async def test_invalid_intent_never_spends_time(client, db_session, walking, change):
    s, c, _ = walking
    req = await intent(client, walking)
    state = read_gameplay_state(s)
    status = 409
    if change == 'revision': req['expected_session_revision'] += 1
    if change == 'tick': req['expected_world_tick'] += 1
    if change == 'coordinate': req['destination'] = {'x': 14, 'y': 1}; status = 422
    if change == 'duration': req['elapsed_seconds'] = 0; status = 422
    if change == 'mode': req['mode'] = 'teleport'; status = 422
    if change == 'secret': state.world.entities['physical-1'].visibility.scope = 'dm'
    if change == 'old_geometry': state.world.physical_scene.width = None
    if change == 'combat': s.combat_active = True
    write_gameplay_state(s, state)
    if change == 'check': s.game_state = {**s.game_state, 'last_turn': {'needs_check': {'required': True}}}
    if change == 'reaction': s.game_state = {**s.game_state, 'pending_exploration_reaction': {'id': 'pending'}}
    await db_session.commit()
    before = deepcopy(s.game_state)
    await post(client, walking, req, status)
    await db_session.refresh(s)
    assert s.game_state == before and world_tick(s) == 0


@pytest.mark.parametrize('conditions', [['grappled'], ['restrained'], ['unconscious'], ['paralyzed'], ['stunned'], ['frightened']])
async def test_immobility_or_unknown_fear_does_not_guess_route(client, db_session, walking, conditions):
    s, c, _ = walking
    c.conditions = conditions
    await db_session.commit()
    assert (await view(client, walking))['disabled_reason']
    await post(client, walking, await intent(client, walking), 409)
    await db_session.refresh(s)
    assert world_tick(s) == 0


@pytest.mark.parametrize('mode,expected_distance,expected_cost', [('walk', 5, 12.5), ('crawl', 5, 10)])
async def test_prone_stand_half_odd_speed_and_crawling(client, db_session, walking, mode, expected_distance, expected_cost):
    s, c, _ = walking
    c.derived = {**c.derived, 'base_speed': 15}
    c.conditions, c.condition_durations = ['倒地'], {'倒地': 99}
    await db_session.commit()
    result = await post(client, walking, await intent(client, walking, mode=mode))
    assert result['distance_feet'] == expected_distance and result['movement_cost_feet'] == expected_cost
    await db_session.refresh(c)
    assert bool(c.conditions) == (mode == 'crawl')
    assert bool(c.condition_durations) == (mode == 'crawl')


async def corridor(db, s, c):
    state = read_gameplay_state(s)
    state.world.physical_scene.grid_data = {f'{x}_{y}': 'wall' for x in range(16) for y in (0, 2)}
    write_gameplay_state(s, state)
    await db.commit()


async def test_difficult_ally_space_does_not_stack_or_allow_ending_occupied(client, db_session, walking):
    s, c, _ = walking
    peer = await companion(db_session, s, c)
    s.game_state = {**s.game_state, 'companion_ids': [peer.id]}
    await corridor(db_session, s, c)
    state = read_gameplay_state(s)
    state.world.physical_scene.positions[peer.id] = TouchPosition(x=1, y=1)
    state.world.physical_scene.grid_data['1_1'] = 'difficult'
    write_gameplay_state(s, state)
    c.derived = {**c.derived, 'base_speed': 15}
    await db_session.commit()
    result = await post(client, walking, await intent(client, walking))
    assert result['distance_feet'] == 10 and result['movement_cost_feet'] == 15
    assert (await position(db_session, s, c)).x == 2


async def test_stand_only_then_pass_ally_and_crawl_adds_prone(client, db_session, walking):
    s, c, _ = walking
    peer = await companion(db_session, s, c)
    s.game_state = {**s.game_state, 'companion_ids': [peer.id]}
    await corridor(db_session, s, c)
    state = read_gameplay_state(s)
    state.world.physical_scene.positions[peer.id] = TouchPosition(x=1, y=1)
    write_gameplay_state(s, state)
    c.conditions, c.derived = ['prone'], {**c.derived, 'base_speed': 15}
    await db_session.commit()
    first = await post(client, walking, await intent(client, walking))
    assert first['distance_feet'] == 0 and first['movement_cost_feet'] == 7.5
    assert (await position(db_session, s, c)).x == 0
    second = await post(client, walking, await intent(client, walking))
    assert second['distance_feet'] == 10
    crawl = await post(client, walking, await intent(client, walking, mode='crawl'))
    await db_session.refresh(c)
    assert crawl['distance_feet'] == 5 and 'prone' in c.conditions


async def test_wall_corner_and_height_are_not_shortcuts(client, db_session, walking):
    s, c, _ = walking
    state = read_gameplay_state(s)
    scene = state.world.physical_scene
    scene.positions[c.id] = TouchPosition(x=0, y=0)
    scene.grid_data = {'1_0': 'wall'}
    write_gameplay_state(s, state)
    await db_session.commit()
    from services.exploration_approach_service import _context, _plan
    from schemas.exploration_approach import ApproachTarget
    context = await _context(db_session, s, c, 'walk')
    plan = _plan(context, ApproachTarget(kind='world', id='physical-1'))
    assert plan['_path'][0] == (0, 1)
    state.world.physical_scene.positions['physical-1'].z = 10
    write_gameplay_state(s, state)
    await db_session.commit()
    assert (await view(client, walking))['targets'][0]['blocked_reason']
    await post(client, walking, await intent(client, walking), 409)


@pytest.mark.parametrize('fault', ['before_commit', 'after_commit'])
async def test_uncertain_commit_replays_original_movement_once(client, db_session, walking, monkeypatch, fault):
    s, c, _ = walking
    req = await intent(client, walking)
    commit = AsyncSession.commit
    async def fail(instance):
        if fault == 'after_commit': await commit(instance)
        raise RuntimeError('injected approach commit failure')
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, 'commit', fail)
        with pytest.raises(RuntimeError, match='injected approach'):
            await post(client, walking, req)
    a, b = await asyncio.gather(post(client, walking, req), post(client, walking, req))
    assert a == b and a['distance_feet'] == 30
    assert (await position(db_session, s, c)).x == 6 and world_tick(s) == 1
    await post(client, walking, {**req, 'target': {'kind': 'world', 'id': 'changed'}}, 409)


async def test_casting_continues_with_movement_and_ready_stops_new_time(client, db_session, walking):
    s, c, headers = walking
    # Inventory target remains carried; movement is compatible with its touch.
    from tests.integration.test_mending_executor import equip
    equip(c)
    await db_session.commit()
    _, first = await start(client, s, c, headers)
    moved = await post(client, walking, await intent(client, walking))
    assert moved['elapsed_seconds'] == 6
    current = await casting_view(client, s, c, headers)
    assert current['casting']['credited_rounds'] == 2
    for _ in range(7):
        await casting_post(client, s, headers, 'continue', body(c, current, casting_id=first['casting_id']))
        current = await casting_view(client, s, c, headers)
    assert current['casting']['credited_rounds'] == 9
    await post(client, walking, await intent(client, walking))
    current = await casting_view(client, s, c, headers)
    assert current['casting']['phase'] == 'ready' and current['casting']['credited_rounds'] == 10
    await post(client, walking, await intent(client, walking), 409)
    finished = await casting_post(client, s, headers, 'continue', body(c, current, casting_id=first['casting_id']))
    assert finished['phase'] == 'completed'
    await db_session.refresh(s)
    assert world_tick(s) == 10


async def test_actual_authored_upload_approach_then_repair(client, db_session, sample_user, sample_character, upload_env):
    from tests.integration.test_authored_physical_space import imported, create, repair, auth
    module = await imported(client, sample_user)
    s = await create(client, db_session, sample_user, sample_character, module)
    setup = s, sample_character, auth(sample_user)
    fresh = await view(client, setup)
    assert 'hidden-jar' not in str(fresh)
    assert 'lamp' not in str((await casting_view(client, *setup))['targets'])
    for _ in range(3):
        result = await post(client, setup, await intent(client, setup, target='lamp'))
        if result['reached']: break
    assert result['reached']
    current = await casting_view(client, *setup)
    target = next(row['target'] for row in current['targets'] if row['target'].get('entity_id') == 'lamp')
    await repair(client, s, sample_character, setup[2], target)
    await db_session.refresh(s)
    assert read_gameplay_state(s).world.entities['lamp'].physical_damage.breaks[0].repaired


from tests.integration.test_authored_module_import import upload_env  # noqa: E402, F401


@pytest.mark.parametrize('boundary', [False, True])
async def test_world_event_invalidates_route_and_replays_only_once(client, db_session, walking, boundary):
    from schemas.gameplay import WorldEvent, WorldPatch, WorldEntity
    s, c, _ = walking
    state = read_gameplay_state(s)
    state.world.clock.subminute_rounds = 9 if boundary else 0
    state.world.events['departure'] = WorldEvent(id='departure', due_minute=1 if boundary else 0,
        description='The known object leaves.', effects=WorldPatch(entities=[WorldEntity(
            id='physical-1', kind='object', name='Broken statue', location_id='elsewhere')]))
    write_gameplay_state(s, state)
    await db_session.commit()
    req = await intent(client, walking)
    result = await post(client, walking, req)
    assert result['status'] == 'interrupted' and result['distance_feet'] == 0
    assert result['elapsed_seconds'] == (6 if boundary else 0)
    assert await post(client, walking, req) == result
    await db_session.refresh(s)
    assert world_tick(s) == (10 if boundary else 0)
    assert read_gameplay_state(s).world.events['departure'].fired


@pytest.mark.parametrize('metadata', [
    {'frightened': 99, 'frightened_source_id': 'physical-1'},
    {'frightened': {'source_position': {'x': 15, 'y': 1}}},
    {'frightened': {'source_position': {'x': 'broken', 'y': 1}}},
    {'frightened': {'source_position': {'x': [15], 'y': 1}}},
])
async def test_known_fear_cannot_approach_source_and_malformed_fear_fails_closed(client, db_session, walking, metadata):
    s, c, _ = walking
    c.conditions, c.condition_durations = ['frightened'], metadata
    await db_session.commit()
    fresh = await view(client, walking)
    assert fresh['targets'][0]['blocked_reason']
    await post(client, walking, await intent(client, walking), 409)
    assert (await position(db_session, s, c)).x == 0 and world_tick(s) == 0


async def test_current_controller_only_can_read_and_replay(client, db_session, walking, sample_user):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    s, c, headers = walking
    guest = User(id=str(uuid4()), username='approach-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    s.is_multiplayer, s.host_user_id = True, sample_user.id
    host = SessionMember(session_id=s.id, user_id=sample_user.id, character_id=c.id, role='host', last_seen_at=datetime.utcnow())
    seat = SessionMember(session_id=s.id, user_id=guest.id, role='player', last_seen_at=datetime.utcnow())
    db_session.add_all([host, seat])
    await db_session.commit()
    req = await intent(client, walking)
    result = await post(client, walking, req)
    await db_session.refresh(s)
    set_character_control(s, c, user_id=guest.id)
    host.character_id, seat.character_id = None, c.id
    await db_session.commit()
    assert (await client.get(f'/game/sessions/{s.id}/approach/{c.id}', headers=headers)).status_code == 403
    await post(client, walking, req, 403)
    guest_setup = s, c, {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    replay = await post(client, guest_setup, req)
    assert replay['distance_feet'] == result['distance_feet']
    assert (await position(db_session, s, c)).x == 6 and world_tick(s) == 1


async def test_peer_cast_uses_same_interval_without_losing_concentration(client, db_session, walking):
    from tests.integration.test_long_casting_clock import two_casts, saved
    s, c, _ = walking
    other, first, second = await two_casts(db_session, s, c)
    result = await post(client, walking, await intent(client, walking))
    await db_session.refresh(s)
    assert result['elapsed_seconds'] == 6 and world_tick(s) == 3
    assert saved(s, first).credited_rounds == 3 and saved(s, second).credited_rounds == 2


@pytest.mark.parametrize('hostile,blocked', [(True, True), (None, True), (False, False)])
async def test_npc_occupancy_needs_known_nonhostility(client, db_session, walking, hostile, blocked):
    from schemas.gameplay import WorldEntity
    s, c, _ = walking
    await corridor(db_session, s, c)
    state = read_gameplay_state(s)
    state.world.entities['guard'] = WorldEntity(id='guard', kind='npc', name='Private sentinel',
        location_id=state.world.entities['physical-1'].location_id, visibility={'scope': 'dm'}, state={'hostile': hostile})
    state.world.physical_scene.positions['guard'] = TouchPosition(x=1, y=1)
    write_gameplay_state(s, state)
    await db_session.commit()
    fresh = await view(client, walking)
    assert 'Private sentinel' not in str(fresh) and 'guard' not in str(fresh)
    assert bool(fresh['targets'][0]['blocked_reason']) == blocked
    await post(client, walking, await intent(client, walking), 409 if blocked else 200)


async def test_exhausted_speed_preserves_half_standing_cost(client, db_session, walking):
    s, c, _ = walking
    c.derived = {**c.derived, 'base_speed': 25}
    c.conditions, c.condition_durations = ['prone'], {'exhaustion_level': 2}
    await db_session.commit()
    fresh = await view(client, walking)
    assert fresh['speed_feet'] == 12
    result = await post(client, walking, await intent(client, walking))
    assert result['distance_feet'] == 5 and result['movement_cost_feet'] == 11


async def test_missing_character_is_not_a_server_error(client, walking):
    s, _, headers = walking
    assert (await client.get(f'/game/sessions/{s.id}/approach/missing', headers=headers)).status_code == 404


async def test_incapacitated_alone_can_walk_but_cannot_continue_casting(client, db_session, walking):
    from tests.integration.test_mending_executor import equip
    s, c, headers = walking
    equip(c)
    await db_session.commit()
    await start(client, s, c, headers)
    c.conditions = ['incapacitated']
    await db_session.commit()
    result = await post(client, walking, await intent(client, walking))
    assert result['status'] == 'moved' and result['distance_feet'] == 30
    casting = await casting_view(client, s, c, headers)
    assert casting['casting']['phase'] == 'interrupted' and casting['casting']['credited_rounds'] == 1
