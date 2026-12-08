import asyncio
from contextlib import asynccontextmanager
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import GameLog, Session
from services.dm_narrative_stream_parser import NarrativeStreamParser
from services.graphs.dm_agent_nodes import committed_stream_history, narrative_beat_callback
from services.langgraph_client import langgraph_client
from services.ws_manager import ws_manager
from tests.integration.test_passive_whispers_api import room  # noqa: F401


pytestmark = pytest.mark.integration
PATH = '/game/action/stream'
TEXT = '门后的木板响了一声。走廊重新安静下来。'
CLUE = 'The scholar recognizes a hidden sigil.'


def auth(user):
    return {'Authorization': f'Bearer {create_token(user.id, user.username)}'}


def action(session, character, **extra):
    return {'session_id': session.id, 'character_id': character.id,
            'action_text': 'Inspect the door.', 'idempotency_key': str(uuid4()), **extra}


def frames(response):
    return [json.loads(line) for line in response.text.splitlines()]


async def persisted(db, session_id):
    session = await db.get(Session, session_id, populate_existing=True)
    logs = (await db.scalars(select(GameLog).where(GameLog.session_id == session_id))).all()
    return session.session_revision, session.game_state or {}, logs


@asynccontextmanager
async def native_stream(app, user, command):
    sent = asyncio.Queue()
    disconnected = asyncio.Event()
    request = {'type': 'http.request', 'body': json.dumps(command).encode()}

    async def receive():
        if request:
            message = dict(request)
            request.clear()
            return message
        await disconnected.wait()
        return {'type': 'http.disconnect'}

    task = asyncio.create_task(app({
        'type': 'http', 'asgi': {'version': '3.0', 'spec_version': '2.3'}, 'http_version': '1.1',
        'method': 'POST', 'scheme': 'http', 'path': PATH, 'raw_path': PATH.encode(), 'query_string': b'',
        'headers': [(b'host', b'test'), (b'content-type', b'application/json'),
                    (b'authorization', auth(user)['Authorization'].encode())],
        'client': ('127.0.0.1', 12345), 'server': ('test', 80),
    }, receive, sent.put))
    try:
        yield SimpleNamespace(read=lambda: asyncio.wait_for(sent.get(), 1.5), disconnect=disconnected, task=task)
    finally:
        disconnected.set()
        await asyncio.wait_for(task, 3)


async def emit_result(*, before_model=None, after_beat=None, clues=()):
    raw = json.dumps({'action_type': 'exploration', 'narrative': TEXT,
        'skill_whispers': list(clues), 'needs_check': {'required': False}, 'state_delta': {}}, ensure_ascii=False)
    if before_model:
        await before_model.wait()
    callback = narrative_beat_callback.get()
    if callback:
        parser = NarrativeStreamParser()
        for beat in parser.feed(raw):
            await callback(beat)
            if after_beat:
                await after_beat.wait()
    return {'success': True, 'result': raw}


async def test_native_first_frame_lock_and_exact_replay(app, client, db_session,
        sample_session, sample_user, sample_character, monkeypatch):
    allow_model = asyncio.Event()
    allow_completion = asyncio.Event()
    async def model(**_):
        return await emit_result(before_model=allow_model, after_beat=allow_completion)

    dm = AsyncMock(side_effect=model)
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    command = action(sample_session, sample_character)
    baseline = sample_session.session_revision
    async with native_stream(app, sample_user, command) as stream:
        started = asyncio.get_running_loop().time()
        assert (await stream.read())['status'] == 200
        cue = json.loads((await stream.read())['body'])
        assert asyncio.get_running_loop().time() - started < 1.5
        assert cue['type'] == 'stage_cue' and cue['phase'] == 'explore'
        assert cue['scene_name'] == sample_session.current_scene and cue['actor_name'] == sample_character.name
        replay = asyncio.create_task(client.post(PATH, headers=auth(sample_user), json=command))
        allow_model.set()
        beat = json.loads((await stream.read())['body'])
        assert beat['type'] == 'narrative_beat' and beat['beat_index'] == 0
        try:
            assert not replay.done()
            revision, state, logs = await persisted(db_session, sample_session.id)
            assert revision == baseline and not logs
            assert state['action_idempotency'][command['idempotency_key']]['status'] == 'pending'
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(replay), .05)
        finally:
            allow_completion.set()
        assert json.loads((await stream.read())['body'])['beat_index'] == 1
        final = json.loads((await stream.read())['body'])
        assert final['type'] == 'final' and final['response']['narrative'] == TEXT
        assert frames(await replay) == [final]
    assert dm.await_count == 1
    revision, _, logs = await persisted(db_session, sample_session.id)
    assert revision == baseline + 1 and [log.role for log in logs] == ['player', 'dm']
    legacy = await client.post('/game/action', headers=auth(sample_user), json=command)
    assert legacy.json() == final['response']


@pytest.mark.parametrize('failure', ['timeout', 'validation', 'commit', 'disconnect'])
async def test_preview_rolls_back_and_the_same_command_can_retry(failure, app, client, db_session,
        sample_session, sample_user, sample_character, monkeypatch):
    from config import settings
    from services import game_exploration_service

    command = action(sample_session, sample_character)
    session_id = sample_session.id
    baseline = sample_session.session_revision
    with monkeypatch.context() as patch:
        if failure == 'timeout':
            patch.setattr(settings, 'dm_agent_timeout_seconds', .1)
        if failure == 'commit':
            patch.setattr(game_exploration_service, 'commit_revisioned', AsyncMock(side_effect=RuntimeError('commit failure')))

        async def model(**_):
            blocked = asyncio.Event() if failure in {'timeout', 'disconnect'} else None
            result = await emit_result(after_beat=blocked)
            return {'success': False, 'error': 'invalid model output'} if failure == 'validation' else result

        patch.setattr(langgraph_client, 'call_dm_agent', model)
        if failure == 'disconnect':
            async with native_stream(app, sample_user, command) as stream:
                assert (await stream.read())['status'] == 200
                assert json.loads((await stream.read())['body'])['type'] == 'stage_cue'
                assert json.loads((await stream.read())['body'])['type'] == 'narrative_beat'
                stream.disconnect.set()
                await asyncio.wait_for(stream.task, 3)
        else:
            response = await client.post(PATH, headers=auth(sample_user), json=command)
            assert response.status_code == 200
            sequence = frames(response)
            assert [item['type'] for item in sequence[:2]] == ['stage_cue', 'narrative_beat']
            assert sequence[-1]['type'] == 'final' and sequence[-1]['response']['retryable']
    revision, state, logs = await persisted(db_session, session_id)
    assert revision == baseline and not logs
    assert command['idempotency_key'] not in state.get('action_idempotency', {})

    async def model(**_):
        return await emit_result()

    monkeypatch.setattr(langgraph_client, 'call_dm_agent', model)
    assert frames(await client.post(PATH, headers=auth(sample_user), json=command))[-1]['response']['narrative'] == TEXT
    assert (await persisted(db_session, session_id))[0] == baseline + 1


async def test_multiplayer_stream_visibility_version_and_private_final(client, db_session, room, monkeypatch):
    from api.game_routes import actions

    session, host, hero, guest, _ = room
    session_id = session.id
    baseline = session.session_revision
    visibility = {'scope': 'group', 'visible_to_user_ids': [host.id, guest.id]}
    db_session.add_all([
        GameLog(session_id=session_id, role='dm', content='Common history.', visibility=visibility),
        GameLog(session_id=session_id, role='dm', content='Only the actor may read this.',
                visibility={'scope': 'private', 'visible_to_user_ids': [host.id]}),
        GameLog(session_id=session_id, role='whisper', content='Already known private intuition.', visibility=visibility),
    ])
    await db_session.commit()
    gate = SimpleNamespace(should_call_base_dm=True, effective_action_text=None, visibility=visibility,
                           table_reason='', table_decision={}, room_updates={}, clear_pending_group_ids=[])
    monkeypatch.setattr(actions, '_run_multiplayer_table_gate', AsyncMock(return_value=gate))
    send = AsyncMock(return_value=True)
    broadcasts = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', send)
    monkeypatch.setattr(ws_manager, 'broadcast', broadcasts)

    async def model(**_):
        assert [message.content for message in committed_stream_history.get()] == ['Common history.']
        result = await emit_result(clues=[{'skill': 'arcana', 'dc': 16, 'content': CLUE}])
        assert (await persisted(db_session, session_id))[0] == baseline
        return result

    dm = AsyncMock(side_effect=model)
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    body = action(session, hero)
    unauthorized = await client.post(PATH, headers=auth(guest), json=body)
    assert unauthorized.status_code == 403 and dm.await_count == 0
    response = await client.post(PATH, headers=auth(host), json=body)
    assert response.status_code == 200, response.text
    assert CLUE not in response.text
    result = frames(response)[-1]['response']
    assert result['skill_whispers'] == []
    assert frames(await client.post(PATH, headers=auth(host), json=body)) == [{'type': 'final', 'response': result}]
    assert (await client.post(PATH, headers=auth(guest), json=body)).status_code == 409
    assert (await persisted(db_session, session_id))[0] == baseline + 1
    assert CLUE in (await client.get(f'/game/sessions/{session_id}', headers=auth(guest))).text
    assert dm.await_count == 1
    events = [call.args for call in send.await_args_list if getattr(call.args[-1], 'type', None) == 'dm_stream_beat']
    assert len(events) == 2
    assert all(target == guest.id and event.session_revision is None and CLUE not in event.model_dump_json()
               for _, target, event in events)
    assert all(getattr(call.args[-1], 'type', '') != 'dm_stream_beat' for call in broadcasts.await_args_list)
    assert any(getattr(call.args[-1], 'type', None) == 'dm_responded'
               and call.args[-1].session_revision == baseline + 1 for call in send.await_args_list)


async def test_private_abort_reaches_the_same_observers_without_committing(client, db_session, room, monkeypatch):
    from api.game_routes import actions

    session, host, hero, guest, _ = room
    visibility = {'scope': 'private', 'visible_to_user_ids': [host.id, guest.id]}
    gate = SimpleNamespace(should_call_base_dm=True, effective_action_text=None, visibility=visibility,
                           table_reason='', table_decision={}, room_updates={}, clear_pending_group_ids=[])
    monkeypatch.setattr(actions, '_run_multiplayer_table_gate', AsyncMock(return_value=gate))
    send, broadcast = AsyncMock(), AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', send)
    monkeypatch.setattr(ws_manager, 'broadcast', broadcast)

    async def model(**_):
        await emit_result()
        return {'success': False, 'error': 'Rejected narrative'}

    monkeypatch.setattr(langgraph_client, 'call_dm_agent', model)
    body = action(session, hero)
    response = await client.post(PATH, headers=auth(host), json=body)
    assert frames(response)[-1]['response']['retryable'] is True
    sent = [call.args for call in send.await_args_list if getattr(call.args[-1], 'stream_id', None)]
    assert [event.type for _, _, event in sent] == [
        'dm_thinking_start', 'dm_stream_beat', 'dm_stream_beat', 'dm_stream_abort',
    ]
    assert all(target == guest.id and event.session_revision is None for _, target, event in sent)
    assert len({event.stream_id for _, _, event in sent}) == 1
    assert broadcast.await_count == 0
    baseline = session.session_revision
    revision, state, logs = await persisted(db_session, session.id)
    assert revision == baseline and not logs
    assert not state['multiplayer'].get('dm_thinking')
    assert body['idempotency_key'] not in state.get('action_idempotency', {})


async def test_fast_choice_has_only_a_final_frame_and_preflights_are_http_errors(
        client, db_session, sample_session, sample_user, sample_character, monkeypatch):
    body = action(sample_session, sample_character, action_source='ai_generated_choice')
    sample_session.game_state = {**sample_session.game_state, 'last_turn': {
        'last_actor_character_id': sample_character.id,
        'player_choices': [{'text': body['action_text'], 'skill_check': True, 'kind': 'perception', 'dc': 12}],
    }}
    await db_session.commit()
    dm = AsyncMock(side_effect=AssertionError('Stored checks do not call the main model'))
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    missing = await client.post(PATH, headers=auth(sample_user), json={**body, 'idempotency_key': None})
    assert missing.status_code == 422 and missing.headers['content-type'].startswith('application/json')
    response = await client.post(PATH, headers=auth(sample_user), json=body)
    assert response.status_code == 200
    final, = frames(response)
    assert final['type'] == 'final' and final['response']['needs_check']['required']
    assert final['response']['needs_check']['dc'] == 12
    conflict = await client.post(PATH, headers=auth(sample_user), json=action(sample_session, sample_character))
    assert conflict.status_code == 409 and conflict.headers['content-type'].startswith('application/json')
    assert dm.await_count == 0


async def test_committed_result_survives_a_failure_before_final_delivery(
        client, db_session, sample_session, sample_user, sample_character, monkeypatch):
    from services import game_exploration_service

    baseline = sample_session.session_revision
    command = action(sample_session, sample_character)
    original = game_exploration_service.apply_exploration_output

    async def model(**_):
        return await emit_result()

    async def fail_after_commit(**kwargs):
        await original(**kwargs)
        raise RuntimeError('Simulated post-commit delivery failure')

    monkeypatch.setattr(langgraph_client, 'call_dm_agent', model)
    monkeypatch.setattr(game_exploration_service, 'apply_exploration_output', fail_after_commit)
    final = frames(await client.post(PATH, headers=auth(sample_user), json=command))[-1]
    assert final['type'] == 'final' and final['response']['narrative'] == TEXT
    assert final['response']['retryable'] is False
    assert frames(await client.post(PATH, headers=auth(sample_user), json=command)) == [final]
    revision, _, logs = await persisted(db_session, sample_session.id)
    assert revision == baseline + 1 and [entry.role for entry in logs] == ['player', 'dm']
