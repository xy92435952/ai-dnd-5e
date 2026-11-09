"""C2-07 deterministic HTTP/ASGI races; this is not real TCP evidence.

Separate file-backed DB connections and events gate actual production lock and
commit boundaries. Source creation is a fixture; end-turn/reaction/control are
real HTTP commands, and presence enters through the actual ASGI WS endpoint.
"""
import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime
import json
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from api.auth import create_token
from models import Character, CombatState, GameLog, Session, SessionMember, User
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from tests.integration.test_condition_save_sources import affect, choice
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration
TIMEOUT = 10


@pytest_asyncio.fixture
async def engine(tmp_path):
    """Do not share one in-memory SQLite connection across concurrent requests."""
    from database import Base
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'c207.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


async def wait(event):
    await asyncio.wait_for(event.wait(), TIMEOUT)


async def pending_room(client, db, battle, *, begin=True):
    session, hero, combat, host_headers = battle
    guest = User(id=str(uuid4()), username=f'c207-{uuid4().hex}', password_hash='unused')
    db.add(guest)
    await db.flush()
    host_id = hero.user_id
    hero.user_id = guest.id
    hero.level = 13
    hero.class_resources = {'indomitable_remaining': 2}
    affect(hero, 'original-low', 'blinded', dc=15)
    affect(hero, 'original-high', 'blinded', dc=20)
    session.is_multiplayer = True
    session.host_user_id = host_id
    session.game_state = {**session.game_state, 'multiplayer': {
        'current_speaker_user_id': host_id, 'speak_round': 1,
        'party_groups': [{'id': 'main', 'name': 'Main', 'member_user_ids': [host_id, guest.id]}],
        'active_group_id': 'main',
    }}
    set_character_control(session, hero, user_id=guest.id)
    db.add_all([
        SessionMember(session_id=session.id, user_id=host_id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=hero.id,
                      role='player', last_seen_at=datetime.utcnow()),
    ])
    await db.commit()
    token = create_token(guest.id, guest.username)
    headers = {'Authorization': f'Bearer {token}'}
    url = f'/game/combat/{session.id}'
    body = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    room = dict(sid=session.id, cid=hero.id, combat_id=combat.id, host_id=host_id,
                guest_id=guest.id, guest_token=token, host=host_headers, guest=headers,
                url=url, parent=body)
    if begin:
        response = await client.post(url + '/end-turn', headers=headers, json=body)
        assert response.status_code == 200 and response.json()['pending_save'], response.text
        room['reaction'] = choice(hero, combat, response.json()['reaction_prompt'])
    return room


async def private_snapshot(engine, room):
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        session = await db.get(Session, room['sid'])
        hero = await db.get(Character, room['cid'])
        combat = await db.get(CombatState, room['combat_id'])
        logs = (await db.scalars(select(GameLog).where(GameLog.session_id == room['sid'])
                                .order_by(GameLog.id))).all()
        return deepcopy(dict(game_state=session.game_state, host=session.host_user_id,
            session_revision=session.session_revision, combat_revision=session.combat_revision,
            resources=hero.class_resources, durations=hero.condition_durations, hp=hero.hp_current,
            conditions=hero.conditions, turn_states=combat.turn_states,
            logs=[(log.id, log.content, log.dice_result) for log in logs]))


async def ai_handoff(client, room):
    response = await client.post(f"/game/sessions/{room['sid']}/characters/{room['cid']}/controller",
                                headers=room['guest'], json={'kind': 'ai', 'policy': 'assist'})
    assert response.status_code == 200, response.text


async def resolve_and_replay(client, engine, room, headers, dice):
    before = await private_snapshot(engine, room)
    dice(d20=[20], damage=[1])
    response = await client.post(room['url'] + '/reaction', headers=headers, json=room['reaction'])
    assert response.status_code == 200, response.text
    after = await private_snapshot(engine, room)
    assert after['resources']['indomitable_remaining'] == 1
    remaining = after['resources']['condition_sources']['blinded']
    old = before['resources']['condition_sources']['blinded'][0]
    assert len(remaining) == 1 and remaining[0]['condition_instance_id'] == old['condition_instance_id']
    assert remaining[0]['condition_clock']['duration']['duration_rounds'] == 9
    assert after['durations']['blinded']['save_dc'] == 15
    assert after['hp'] == before['hp']
    assert after['combat_revision'] == before['combat_revision'] + 1
    assert not after['turn_states'][room['cid']].get('pending_indomitable')
    replay = await client.post(room['url'] + '/reaction', headers=headers, json=room['reaction'])
    assert replay.status_code == 200 and replay.json() == response.json(), replay.text
    parent = await client.post(room['url'] + '/end-turn', headers=headers, json=room['parent'])
    assert parent.status_code == 200 and not parent.json().get('pending_save'), parent.text
    assert await private_snapshot(engine, room) == after
    return after


async def test_new_ai_end_turn_without_saved_phase_remains_rejected(
        client, db_session, engine, fighter_battle):
    room = await pending_room(client, db_session, fighter_battle, begin=False)
    await ai_handoff(client, room)
    before = await private_snapshot(engine, room)
    response = await client.post(room['url'] + '/end-turn', headers=room['host'], json=room['parent'])
    assert response.status_code == 400 and '/ai-turn' in response.text, response.text
    assert await private_snapshot(engine, room) == before


async def test_ai_driver_decline_finishes_original_save_and_ticks_both_sources_once(
        client, db_session, engine, fighter_battle):
    room = await pending_room(client, db_session, fighter_battle)
    await ai_handoff(client, room)
    before = await private_snapshot(engine, room)
    body = {**room['reaction'], 'reaction_type': 'decline'}
    response = await client.post(room['url'] + '/reaction', headers=room['host'], json=body)
    assert response.status_code == 200, response.text
    saved = await private_snapshot(engine, room)
    assert saved['resources']['indomitable_remaining'] == 2
    assert saved['combat_revision'] == before['combat_revision'] + 1
    sources = saved['resources']['condition_sources']['blinded']
    assert [row['condition_instance_id'] for row in sources] == [
        row['condition_instance_id'] for row in before['resources']['condition_sources']['blinded']]
    assert [row['condition_clock']['duration']['duration_rounds'] for row in sources] == [9, 9]
    assert len(response.json()['condition_end_saves']) == 1
    assert response.json()['condition_end_saves'][0]['save']['d20'] == 1
    assert not saved['turn_states'][room['cid']].get('pending_indomitable')
    assert (await client.post(room['url'] + '/reaction', headers=room['host'], json=body)).json() == response.json()
    parent = await client.post(room['url'] + '/end-turn', headers=room['host'], json=room['parent'])
    assert parent.status_code == 200 and not parent.json().get('pending_save'), parent.text
    assert await private_snapshot(engine, room) == saved


async def test_ai_driver_resumes_saved_delay_destination_and_source_clock(
        client, db_session, engine, fighter_battle, combat_server_dice):
    room = await pending_room(client, db_session, fighter_battle, begin=False)
    parent = {**room['parent'], 'after_entity_id': 'target'}
    pending = await client.post(room['url'] + '/delay-turn', headers=room['guest'], json=parent)
    assert pending.status_code == 200 and pending.json()['pending_save'], pending.text
    room['reaction'] = {'character_id': room['cid'], 'combat_id': room['combat_id'],
        'reaction_type': 'indomitable', 'pending_reaction_id': pending.json()['reaction_prompt']['pending_reaction_id']}
    await ai_handoff(client, room)
    before = await private_snapshot(engine, room)
    assert (await client.post(room['url'] + '/reaction', headers=room['guest'], json=room['reaction'])).status_code == 403
    combat_server_dice(d20=[20], damage=[1])
    response = await client.post(room['url'] + '/reaction', headers=room['host'], json=room['reaction'])
    assert response.status_code == 200 and response.json()['turn_order_delayed'], response.text
    saved = await private_snapshot(engine, room)
    assert saved['combat_revision'] == before['combat_revision'] + 1
    assert saved['resources']['indomitable_remaining'] == 1
    sources = saved['resources']['condition_sources']['blinded']
    assert len(sources) == 1
    assert sources[0]['condition_instance_id'] == before['resources']['condition_sources']['blinded'][0]['condition_instance_id']
    assert sources[0]['condition_clock']['duration']['duration_rounds'] == 9
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        combat = await db.get(CombatState, room['combat_id'])
        assert [entry['character_id'] for entry in combat.turn_order] == ['target', room['cid']]
        assert combat.current_turn_index == 0
    assert (await client.post(room['url'] + '/reaction', headers=room['host'], json=room['reaction'])).json() == response.json()
    replay = await client.post(room['url'] + '/delay-turn', headers=room['host'], json=parent)
    assert replay.status_code == 200 and replay.json()['turn_order_delayed'], replay.text
    assert (await client.post(room['url'] + '/delay-turn', headers=room['guest'], json=parent)).status_code == 403
    assert await private_snapshot(engine, room) == saved


@pytest.mark.parametrize('change', ['controller', 'host_transfer'])
async def test_queued_old_operator_reloads_authority_after_locked_commit(
        client, db_session, engine, fighter_battle, combat_server_dice, monkeypatch, change):
    from api.combat import mutation_route
    from api.game_routes import controllers
    from services import room_member_service
    room = await pending_room(client, db_session, fighter_battle)
    if change == 'host_transfer':
        await ai_handoff(client, room)
    before = await private_snapshot(engine, room)
    entered, release, queued = asyncio.Event(), asyncio.Event(), asyncio.Event()
    order = []
    module = controllers if change == 'controller' else room_member_service
    original_commit = module.commit_revisioned
    original_lock = mutation_route.gameplay_session_lock

    async def gated_commit(db, session, **kwargs):
        if asyncio.current_task().get_name() == 'authority-change':
            order.append('authority-at-commit-with-lock')
            entered.set()
            await wait(release)
            stamp = await original_commit(db, session, **kwargs)
            order.append('authority-committed')
            return stamp
        return await original_commit(db, session, **kwargs)

    @asynccontextmanager
    async def observed_lock(sid):
        order.append('old-reaction-requested-lock')
        queued.set()
        async with original_lock(sid):
            order.append('old-reaction-acquired-lock')
            yield

    monkeypatch.setattr(module, 'commit_revisioned', gated_commit)
    monkeypatch.setattr(mutation_route, 'gameplay_session_lock', observed_lock)
    if change == 'controller':
        change_request = client.post(f"/game/sessions/{room['sid']}/characters/{room['cid']}/controller",
                                    headers=room['guest'], json={'kind': 'ai', 'policy': 'assist'})
        old, current = room['guest'], room['host']
    else:
        change_request = client.post(f"/game/rooms/{room['sid']}/transfer", headers=room['host'],
                                    json={'new_host_user_id': room['guest_id']})
        old, current = room['host'], room['guest']
    control_task = asyncio.create_task(change_request, name='authority-change')
    old_task = None
    try:
        await wait(entered)
        old_task = asyncio.create_task(client.post(room['url'] + '/reaction', headers=old, json=room['reaction']))
        await wait(queued)
        assert not old_task.done() and order == ['authority-at-commit-with-lock', 'old-reaction-requested-lock']
        release.set()
        control = await asyncio.wait_for(control_task, TIMEOUT)
        rejected = await asyncio.wait_for(old_task, TIMEOUT)
        assert control.status_code == 200, control.text
        assert rejected.status_code == 403, rejected.text
        assert order[:4] == ['authority-at-commit-with-lock', 'old-reaction-requested-lock',
                             'authority-committed', 'old-reaction-acquired-lock']
        waiting = await private_snapshot(engine, room)
        for key in ('resources', 'durations', 'hp', 'conditions', 'turn_states'):
            assert waiting[key] == before[key], key
        await resolve_and_replay(client, engine, room, current, combat_server_dice)
        assert (await client.post(room['url'] + '/reaction', headers=old, json=room['reaction'])).status_code == 403
        print('C207_BARRIER', json.dumps({'case': change, 'order': order[:4], 'old_status': 403}))
    finally:
        release.set()
        for task in (control_task, old_task):
            if task and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


class ASGIPeer:
    """ASGI protocol messages, not a substitute for a network WebSocket client."""
    def __init__(self, app, room):
        self.app, self.room = app, room
        self.incoming, self.outgoing = asyncio.Queue(), asyncio.Queue()
        self.messages = []

    async def start(self):
        scope = dict(type='websocket', asgi={'version': '3.0'}, scheme='ws',
            path=f"/ws/sessions/{self.room['sid']}", root_path='',
            query_string=f"token={self.room['guest_token']}".encode(), headers=[],
            client=('127.0.0.1', 10001), server=('test', 80), subprotocols=[], state={})
        async def send(message):
            self.messages.append(deepcopy(message))
            await self.outgoing.put(message)
        self.task = asyncio.create_task(self.app(scope, self.incoming.get, send), name='presence-ws')
        await self.incoming.put({'type': 'websocket.connect'})

    async def until(self, predicate):
        async def receive():
            while True:
                message = await self.outgoing.get()
                if predicate(message):
                    return message
        return await asyncio.wait_for(receive(), TIMEOUT)

    async def ping(self):
        await self.incoming.put({'type': 'websocket.receive', 'text': json.dumps({'type': 'ping'})})
        await self.until(lambda message: message['type'] == 'websocket.send'
                         and json.loads(message['text']).get('type') == 'pong')

    async def disconnect(self):
        await self.incoming.put({'type': 'websocket.disconnect', 'code': 1000})

    async def close(self):
        if not self.task.done():
            await self.disconnect()
        await asyncio.wait_for(self.task, TIMEOUT)


@pytest.mark.parametrize('presence', ['disconnect', 'reconnect_heartbeat'])
async def test_asgi_presence_cannot_erase_real_reaction_receipts(
        client, app, db_session, engine, fighter_battle, combat_server_dice, monkeypatch, presence):
    from api import ws
    from services import room_member_service
    room = await pending_room(client, db_session, fighter_battle)
    await ai_handoff(client, room)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(ws, 'AsyncSessionLocal', factory)
    peer = ASGIPeer(app, room)
    entered, release, queued = asyncio.Event(), asyncio.Event(), asyncio.Event()
    order = []
    original_commit = AsyncSession.commit
    original_presence_commit = room_member_service.commit_revisioned
    original_lock = room_member_service.gameplay_session_lock

    @asynccontextmanager
    async def observed_offline_lock(sid):
        order.append('disconnect-requested-gameplay-lock')
        queued.set()
        async with original_lock(sid):
            order.append('disconnect-acquired-gameplay-lock')
            yield
        order.append('disconnect-committed')

    async def gated_reaction_commit(db):
        if asyncio.current_task().get_name() == 'resolution':
            order.append('reaction-at-commit-with-lock')
            entered.set()
            await wait(release)
            await original_commit(db)
            order.append('reaction-committed')
        else:
            await original_commit(db)

    async def gated_heartbeat_commit(db, session, **kwargs):
        if asyncio.current_task().get_name() == 'presence-ws':
            assert kwargs == {'session_changed': True, 'combat_changed': False}
            order.append('heartbeat-loaded-old-session-before-commit')
            entered.set()
            await wait(release)
            stamp = await original_presence_commit(db, session, **kwargs)
            order.append('heartbeat-committed')
            return stamp
        return await original_presence_commit(db, session, **kwargs)

    resolution = None
    try:
        if presence == 'reconnect_heartbeat':
            async with factory() as db:
                await room_member_service.mark_offline(db, room['sid'], room['guest_id'])
            monkeypatch.setattr(room_member_service, 'commit_revisioned', gated_heartbeat_commit)
            await peer.start()
            await wait(entered)
            before = await private_snapshot(engine, room)
            settled = await resolve_and_replay(client, engine, room, room['host'], combat_server_dice)
            order.append('reaction-committed-and-replayed')
            release.set()
            await peer.ping()
        else:
            await peer.start()
            await peer.ping()
            before = await private_snapshot(engine, room)
            combat_server_dice(d20=[20], damage=[1])
            monkeypatch.setattr(AsyncSession, 'commit', gated_reaction_commit)
            monkeypatch.setattr(room_member_service, 'gameplay_session_lock', observed_offline_lock)
            resolution = asyncio.create_task(client.post(room['url'] + '/reaction',
                headers=room['host'], json=room['reaction']), name='resolution')
            await wait(entered)
            await peer.disconnect()
            await wait(queued)
            assert order == ['reaction-at-commit-with-lock', 'disconnect-requested-gameplay-lock']
            release.set()
            response = await asyncio.wait_for(resolution, TIMEOUT)
            assert response.status_code == 200, response.text
            await asyncio.wait_for(peer.task, TIMEOUT)
            assert order == ['reaction-at-commit-with-lock', 'disconnect-requested-gameplay-lock',
                'reaction-committed', 'disconnect-acquired-gameplay-lock', 'disconnect-committed']
            settled = await private_snapshot(engine, room)
        final = await private_snapshot(engine, room)
        assert final['combat_revision'] == before['combat_revision'] + 1
        assert final['session_revision'] == before['session_revision'] + 1
        assert final['resources']['indomitable_remaining'] == 1
        sources = final['resources']['condition_sources']['blinded']
        assert len(sources) == 1 and sources[0]['caster_id'] == 'original-low'
        assert sources[0]['condition_instance_id'] == before['resources']['condition_sources']['blinded'][0]['condition_instance_id']
        assert sources[0]['condition_clock']['duration']['duration_rounds'] == 9
        assert final['hp'] == before['hp']
        assert final['game_state']['gameplay'] == settled['game_state']['gameplay']
        assert final['turn_states'] == settled['turn_states']
        for headers in (room['host'], room['guest']):
            snapshot = await client.get(room['url'], headers=headers)
            assert snapshot.status_code == 200, snapshot.text
            assert snapshot.json()['combat_revision'] == final['combat_revision']
        recovered = await client.post(room['url'] + '/reaction', headers=room['host'], json=room['reaction'])
        assert recovered.status_code == 200, recovered.text
        parent = await client.post(room['url'] + '/end-turn', headers=room['host'], json=room['parent'])
        assert parent.status_code == 200 and not parent.json().get('pending_save'), parent.text
        assert await private_snapshot(engine, room) == final
        print('C207_BARRIER', json.dumps({'case': presence, 'order': order,
            'combat_delta': 1, 'presence_session_delta': 1, 'receipt_recovered': True}))
    finally:
        release.set()
        if resolution and not resolution.done():
            resolution.cancel()
            await asyncio.gather(resolution, return_exceptions=True)
        await peer.close()
