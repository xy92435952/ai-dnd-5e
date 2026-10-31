"""Real action/resume HTTP; fake model output and a labelled peer spell probe."""
import asyncio
import json
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models import GameLog
from schemas.gameplay import WorldEvent
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.exploration_activity_service import current_activity
from services.long_casting_clock_service import world_tick
from services.langgraph_client import langgraph_client
from tests.integration.test_know_your_enemy import observer  # noqa: F401
from tests.integration.test_exploration_activity_continuation import peer_cast
from tests.integration.test_long_casting_actions import command, request, probe, saved

pytestmark = pytest.mark.integration


async def start_action(client, db, fixture, monkeypatch, *, minutes=2, event=False, check=False, takeover=False, boundary=False, combat=False):
    actor, session, auth = fixture
    peer, cast = await peer_cast(db, session, actor)
    if boundary:
        # Synthetic timing probe: arrange a peer completion on the exact final
        # narrative interval. This does not change a production spell definition.
        state = read_gameplay_state(session)
        state.adjudication.long_castings[cast.id].required_rounds = minutes * 10 + 2
        write_gameplay_state(session, state)
        await db.commit()
    if event:
        state = read_gameplay_state(session)
        state.world.events['bell'] = WorldEvent(id='bell', due_minute=1, description='private event changes the scene')
        write_gameplay_state(session, state)
        await db.commit()
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'narrative', 'narrative': 'Buffered final-only outcome.', 'needs_check': {'required': False},
        'state_delta': {'time_cost_minutes': minutes, **({'combat_trigger': True, 'initial_enemies': [
            {'name': 'Skeleton', 'hp': 13, 'ac': 13, 'cr': 0.25}]} if combat else {}), 'world_changes': {'facts': [
            {'id': 'narrative-result', 'subject_id': 'guard', 'text': 'The final fact.'}]}},
        'player_choices': [{'text': 'Inspect the opened path.'}],
    })})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    body = {'session_id': session.id, 'character_id': actor.id,
            'action_text': 'Spend two minutes investigating the gate.', 'idempotency_key': str(uuid4())}
    if check:
        from services.adjudication_service import register_pending_check, store_check_result, check_prompt
        from sqlalchemy.orm.attributes import flag_modified
        record = register_pending_check(session, {'required': True, 'check_type': '调查', 'dc': 12},
            character_id=actor.id, user_id=session.user_id, action_text=body['action_text'],
            visibility={'scope': 'private', 'visible_to_user_ids': [session.user_id]} if session.is_multiplayer else {})
        store_check_result(session, record, {'d20': 17, 'total': 18, 'success': True, 'dc': 12, 'modifier': 1, 'skill': '调查'})
        record = read_gameplay_state(session).adjudication.checks[record.id]
        session.game_state = {**session.game_state, 'last_turn': {'needs_check': check_prompt(record), 'last_actor_character_id': actor.id}}
        flag_modified(session, 'game_state')
        body['resolution_id'] = record.id
        body['action_source'] = 'system_action'
        await db.commit()
    if takeover:
        from services.character_control_service import set_character_control
        set_character_control(session, actor, user_id=None)
        await db.commit()
        monkeypatch.setattr(langgraph_client, 'generate_takeover_action', AsyncMock(return_value=body['action_text']))
        body = {'character_id': actor.id, 'request_id': str(uuid4())}
    response = await client.post(f'/game/sessions/{session.id}/ai-takeover' if takeover else '/game/action', headers=auth, json=body)
    assert response.status_code == 200, response.text
    await db.refresh(session)
    await db.refresh(peer)
    return peer, cast, dm, body, response.json()


async def resume(client, actor, auth, activity_id):
    return await client.post(f'/characters/{actor.id}/narrative-activity', headers=auth, json={'activity_id': activity_id})


async def test_generated_narrative_waits_for_time_then_resumes_without_another_model_call(client, db_session, observer, monkeypatch):
    actor, session, auth = observer
    peer, cast, dm, body, first = await start_action(client, db_session, observer, monkeypatch)
    assert first['pending_activity']['remaining_seconds'] == 72 and first['status'] == 'awaiting_spell_completion'
    assert 'Buffered' not in json.dumps(first) and world_tick(session) == 10
    assert 'narrative-result' not in read_gameplay_state(session).world.facts
    rows = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    assert not any('Buffered' in row.content for row in rows)
    repeated = await client.post('/game/action', headers=auth, json=body)
    assert repeated.status_code == 200 and repeated.json() == first
    detail = (await client.get(f'/characters/{actor.id}', headers=auth)).json()
    original = detail['pending_activity_command']
    assert original['path'] == 'narrative-activity'
    await command(db_session, session, request(session, peer, cast), resolve=probe)
    final = await resume(client, actor, auth, original['body']['activity_id'])
    assert final.status_code == 200, final.text
    assert final.json()['status'] == 'completed' and final.json()['narrative'] == 'Buffered final-only outcome.'
    await db_session.refresh(session)
    assert world_tick(session) == 22 and current_activity(session).phase == 'completed'
    assert 'narrative-result' in read_gameplay_state(session).world.facts
    assert (await resume(client, actor, auth, original['body']['activity_id'])).json() == final.json()
    assert (await client.post('/game/action', headers=auth, json=body)).json() == final.json()
    dm.assert_awaited_once()
    rows = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    assert sum('Buffered' in row.content for row in rows) == 1
    assert sum(row.role == 'player' and row.content == body['action_text'] for row in rows) == 1


@pytest.mark.parametrize('mode', ['cancel', 'event', 'scene_changed', 'incapacitated'])
async def test_interruption_keeps_elapsed_time_but_never_applies_buffered_future(client, db_session, observer, monkeypatch, mode):
    actor, session, auth = observer
    peer, cast, dm, body, first = await start_action(client, db_session, observer, monkeypatch, event=mode == 'event')
    if mode == 'event':
        final = first
    elif mode == 'cancel':
        result = await client.post(f'/characters/{actor.id}/activity/cancel', headers=auth,
                                   json={'activity_id': first['pending_activity']['id']})
        assert result.status_code == 200, result.text
        final = result.json()
    else:
        if mode == 'scene_changed':
            session.current_scene = 'A different place'
        else:
            actor.conditions = ['incapacitated']
        await db_session.commit()
        result = await resume(client, actor, auth, first['pending_activity']['id'])
        assert result.status_code == 200, result.text
        final = result.json()
    assert final['status'] == 'interrupted' and final['pending_activity'] is None
    assert 'Buffered' not in json.dumps(final) and 'private event' not in json.dumps(final)
    await db_session.refresh(session)
    assert world_tick(session) == 10 and 'narrative-result' not in read_gameplay_state(session).world.facts
    assert 'result_json' not in current_activity(session).context
    assert (await client.post('/game/action', headers=auth, json=body)).json() == final
    dm.assert_awaited_once()


async def test_concurrent_resume_applies_one_effect_and_one_final_log(client, db_session, observer, monkeypatch):
    actor, session, auth = observer
    peer, cast, dm, _, first = await start_action(client, db_session, observer, monkeypatch)
    await command(db_session, session, request(session, peer, cast), resolve=probe)
    results = await asyncio.gather(*(resume(client, actor, auth, first['pending_activity']['id']) for _ in range(2)))
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    assert results[0].json() == results[1].json()
    await db_session.refresh(session)
    assert world_tick(session) == 22
    dm.assert_awaited_once()


@pytest.mark.parametrize('after_commit', [False, True])
async def test_final_transaction_fault_keeps_durable_model_result(client, app, db_session, observer, monkeypatch, after_commit):
    from httpx import AsyncClient, ASGITransport
    actor, session, auth = observer
    peer, cast, dm, body, first = await start_action(client, db_session, observer, monkeypatch)
    await command(db_session, session, request(session, peer, cast), resolve=probe)
    original = AsyncSession.commit
    async def fail(db):
        if after_commit:
            await original(db)
        raise RuntimeError('narrative final commit fault')
    monkeypatch.setattr(AsyncSession, 'commit', fail)
    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url='http://test') as fault_client:
        failed = await resume(fault_client, actor, auth, first['pending_activity']['id'])
    assert failed.status_code >= 500
    monkeypatch.setattr(AsyncSession, 'commit', original)
    final = await resume(client, actor, auth, first['pending_activity']['id'])
    assert final.status_code == 200 and final.json()['status'] == 'completed', final.text
    await db_session.refresh(session)
    assert world_tick(session) == 22
    assert (await client.post('/game/action', headers=auth, json=body)).json() == final.json()
    dm.assert_awaited_once()


async def test_resolved_check_stays_saved_while_peer_spell_and_narrative_finish(client, db_session, observer, monkeypatch):
    actor, session, auth = observer
    peer, cast, dm, body, first = await start_action(client, db_session, observer, monkeypatch, check=True)
    record = read_gameplay_state(session).adjudication.checks[body['resolution_id']]
    assert record.phase == 'resolved' and record.result['d20'] == 17
    assert (await client.post('/game/action', headers=auth, json=body)).json() == first
    await command(db_session, session, request(session, peer, cast), resolve=probe)
    final = await resume(client, actor, auth, first['pending_activity']['id'])
    assert final.status_code == 200 and final.json()['status'] == 'completed', final.text
    await db_session.refresh(session)
    state = read_gameplay_state(session)
    assert state.adjudication.active_check_id is None
    assert state.adjudication.checks[body['resolution_id']].result['d20'] == 17
    assert (await client.post('/game/action', headers=auth, json=body)).json() == final.json()
    dm.assert_awaited_once()


async def test_ai_takeover_retains_generated_action_and_output_while_waiting(client, db_session, observer, monkeypatch):
    actor, session, auth = observer
    peer, cast, dm, body, first = await start_action(client, db_session, observer, monkeypatch, takeover=True)
    url = f'/game/sessions/{session.id}/ai-takeover'
    assert first['pending_activity'] and read_gameplay_state(session).adjudication.takeovers[body['request_id']]['phase'] == 'pending'
    assert (await client.post(url, headers=auth, json=body)).json() == first
    await command(db_session, session, request(session, peer, cast), resolve=probe)
    final = await resume(client, actor, auth, first['pending_activity']['id'])
    assert final.status_code == 200 and final.json()['status'] == 'completed', final.text
    assert (await client.post(url, headers=auth, json=body)).json() == final.json()
    dm.assert_awaited_once()
    langgraph_client.generate_takeover_action.assert_awaited_once()


@pytest.mark.parametrize('takeover', [False, True])
async def test_new_controller_recovers_private_result_without_leaking_future_or_calling_table_again(client, db_session, observer, sample_user, monkeypatch, takeover):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.graphs.multiplayer_dm_state import MultiplayerDMDecision
    from api.game_routes import actions
    actor, session, auth = observer
    guest = User(id=str(uuid4()), username='narrative-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    session.game_state = {**session.game_state, 'multiplayer': {'current_speaker_user_id': sample_user.id, 'game_started': True}}
    host_seat = SessionMember(session_id=session.id, user_id=sample_user.id, character_id=actor.id, role='host', last_seen_at=datetime.utcnow())
    guest_seat = SessionMember(session_id=session.id, user_id=guest.id, role='player', last_seen_at=datetime.utcnow())
    db_session.add_all([host_seat, guest_seat])
    await db_session.commit()
    table = AsyncMock(return_value=MultiplayerDMDecision(visibility={'scope': 'private', 'visible_to_user_ids': [sample_user.id]}))
    monkeypatch.setattr(actions, '_run_multiplayer_table_gate', table)
    peer, cast, dm, body, first = await start_action(client, db_session, observer, monkeypatch, takeover=takeover, check=takeover)
    guest_auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    assert not (session.game_state.get('multiplayer') or {}).get('dm_thinking')
    for headers in (auth, guest_auth):
        public = await client.get(f'/game/sessions/{session.id}', headers=headers)
        assert public.status_code == 200, public.text
        assert public.json()['pending_activity']['id'] == first['pending_activity']['id']
        assert 'Buffered' not in public.text and 'result_json' not in public.text
    set_character_control(session, actor, user_id=guest.id)
    host_seat.character_id, guest_seat.character_id = None, actor.id
    await db_session.commit()
    assert (await resume(client, actor, auth, first['pending_activity']['id'])).status_code == 403
    detail = await client.get(f'/characters/{actor.id}', headers=guest_auth)
    assert detail.status_code == 200 and detail.json()['pending_activity_command']['body']['activity_id'] == first['pending_activity']['id']
    assert 'Buffered' not in detail.text
    await command(db_session, session, request(session, peer, cast), resolve=probe)
    final = await resume(client, actor, guest_auth, first['pending_activity']['id'])
    assert final.status_code == 200 and final.json()['visibility']['visible_to_user_ids'] == [guest.id], final.text
    original_url = f'/game/sessions/{session.id}/ai-takeover' if takeover else '/game/action'
    assert (await client.post(original_url, headers=auth, json=body)).status_code == 403
    guest_view = await client.get(f'/game/sessions/{session.id}', headers=guest_auth)
    host_view = await client.get(f'/game/sessions/{session.id}', headers=auth)
    assert 'Buffered final-only' in guest_view.text and 'Buffered final-only' not in host_view.text
    dm.assert_awaited_once()
    if takeover:
        table.assert_not_awaited()
        langgraph_client.generate_takeover_action.assert_not_awaited()
    else:
        table.assert_awaited_once()


async def test_cancelled_check_clears_prompt_without_rerolling(client, db_session, observer, monkeypatch):
    actor, session, auth = observer
    _, _, dm, body, first = await start_action(client, db_session, observer, monkeypatch, check=True)
    stopped = await client.post(f'/characters/{actor.id}/activity/cancel', headers=auth,
                               json={'activity_id': first['pending_activity']['id']})
    assert stopped.status_code == 200 and stopped.json()['status'] == 'interrupted'
    await db_session.refresh(session)
    state = read_gameplay_state(session)
    assert state.adjudication.active_check_id is None
    record = state.adjudication.checks[body['resolution_id']]
    assert record.phase == 'completed' and record.result['d20'] == 17
    assert not session.game_state['last_turn']['needs_check']
    assert (await client.post('/game/action', headers=auth, json=body)).json() == stopped.json()
    dm.assert_awaited_once()


@pytest.mark.parametrize('window', ['reaction', 'different_legacy_check'])
async def test_resume_cannot_skip_another_adjudication_window(client, db_session, observer, monkeypatch, window):
    actor, session, auth = observer
    _, _, dm, _, first = await start_action(client, db_session, observer, monkeypatch, check=True)
    if window == 'reaction':
        session.game_state = {**session.game_state, 'pending_exploration_reaction': {'id': 'another-window'}}
    else:
        session.game_state = {**session.game_state, 'last_turn': {'needs_check': {'required': True, 'check_id': 'another-check'}}}
    await db_session.commit()
    response = await resume(client, actor, auth, first['pending_activity']['id'])
    assert response.status_code == 409, response.text
    await db_session.refresh(session)
    assert world_tick(session) == 10 and current_activity(session).phase == 'waiting'
    assert 'narrative-result' not in read_gameplay_state(session).world.facts
    dm.assert_awaited_once()


@pytest.mark.parametrize('change_scene', [False, True])
async def test_exact_final_boundary_waits_for_peer_and_revalidates_before_combat(client, db_session, observer, monkeypatch, change_scene):
    actor, session, auth = observer
    peer, cast, dm, _, first = await start_action(client, db_session, observer, monkeypatch, minutes=1, boundary=True, combat=True)
    assert first['pending_activity']['remaining_seconds'] == 0 and not session.combat_active
    assert world_tick(session) == 12 and saved(session, cast).phase == 'ready'
    again = await resume(client, actor, auth, first['pending_activity']['id'])
    assert again.json()['pending_activity'] and not again.json()['combat_triggered']
    await db_session.refresh(session)
    await command(db_session, session, request(session, peer, cast), resolve=probe)
    if change_scene:
        session.current_scene = 'The peer spell changed the scene'
        await db_session.commit()
    final = await resume(client, actor, auth, first['pending_activity']['id'])
    assert final.status_code == 200, final.text
    assert final.json()['status'] == ('interrupted' if change_scene else 'completed')
    assert final.json()['combat_triggered'] is not change_scene
    await db_session.refresh(session)
    assert session.combat_active is not change_scene and world_tick(session) == 12
    assert ('narrative-result' in read_gameplay_state(session).world.facts) is not change_scene
    dm.assert_awaited_once()


async def test_missing_request_id_and_competing_action_fail_before_model(client, db_session, observer, monkeypatch):
    actor, session, auth = observer
    _, _, dm, body, first = await start_action(client, db_session, observer, monkeypatch)
    missing = {k: v for k, v in body.items() if k != 'idempotency_key'}
    no_id = await client.post('/game/action', headers=auth, json=missing)
    assert no_id.status_code == 422, no_id.text
    competing = await client.post('/game/action', headers=auth, json={**body, 'idempotency_key': str(uuid4()), 'action_text': 'Do something else'})
    assert competing.status_code == 409, competing.text
    assert (await client.post('/game/action', headers=auth, json=body)).json() == first
    dm.assert_awaited_once()


async def test_active_original_receipt_survives_retention_then_expires_without_reexecution(client, db_session, observer, monkeypatch):
    from services.game_action_idempotency_service import mark_action_completed
    actor, session, auth = observer
    peer, cast, dm, body, first = await start_action(client, db_session, observer, monkeypatch)
    for i in range(25):
        mark_action_completed(session, key=f'other-{i}', fingerprint=f'other-{i}', response={'narrative': 'other receipt'})
    await db_session.commit()
    assert (await client.post('/game/action', headers=auth, json=body)).json() == first
    await command(db_session, session, request(session, peer, cast), resolve=probe)
    final = await resume(client, actor, auth, first['pending_activity']['id'])
    assert final.status_code == 200, final.text
    await db_session.refresh(session)
    for i in range(25, 50):
        mark_action_completed(session, key=f'other-{i}', fingerprint=f'other-{i}', response={'narrative': 'other receipt'})
    await db_session.commit()
    old = await client.post('/game/action', headers=auth, json=body)
    assert old.status_code == 409, old.text
    assert (await resume(client, actor, auth, first['pending_activity']['id'])).json() == final.json()
    await db_session.refresh(session)
    assert world_tick(session) == 22
    dm.assert_awaited_once()


async def test_checkpoint_survives_failure_before_first_time_interval(client, app, db_session, observer, monkeypatch):
    from httpx import AsyncClient, ASGITransport
    from services import narrative_activity_service as activity_service
    actor, session, auth = observer
    peer, cast = await peer_cast(db_session, session, actor)
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({'action_type': 'narrative',
        'narrative': 'Saved before time.', 'state_delta': {'time_cost_minutes': 2}})})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    original = activity_service.advance_activity
    async def fail(*args, **kwargs):
        raise RuntimeError('stopped after durable checkpoint')
    monkeypatch.setattr(activity_service, 'advance_activity', fail)
    body = {'session_id': session.id, 'character_id': actor.id, 'action_text': 'Investigate', 'idempotency_key': str(uuid4())}
    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url='http://test') as fault_client:
        failed = await fault_client.post('/game/action', headers=auth, json=body)
    assert failed.status_code >= 500
    monkeypatch.setattr(activity_service, 'advance_activity', original)
    await db_session.refresh(session)
    assert world_tick(session) == 2
    recovered = await client.post('/game/action', headers=auth, json=body)
    assert recovered.status_code == 200 and recovered.json()['pending_activity']['remaining_seconds'] == 120
    activity_id = recovered.json()['pending_activity']['id']
    pending = await resume(client, actor, auth, activity_id)
    assert pending.status_code == 200 and pending.json()['pending_activity']['remaining_seconds'] == 72
    await db_session.refresh(session)
    await db_session.refresh(peer)
    await command(db_session, session, request(session, peer, cast), resolve=probe)
    final = await resume(client, actor, auth, activity_id)
    assert final.status_code == 200 and final.json()['narrative'] == 'Saved before time.'
    dm.assert_awaited_once()


@pytest.mark.parametrize('extra', [{'elapsed_seconds': 120}, {'result_json': '{"narrative":"forged"}'}])
async def test_public_resume_rejects_client_time_or_result(client, db_session, observer, monkeypatch, extra):
    actor, session, auth = observer
    _, _, dm, _, first = await start_action(client, db_session, observer, monkeypatch)
    response = await client.post(f'/characters/{actor.id}/narrative-activity', headers=auth,
        json={'activity_id': first['pending_activity']['id'], **extra})
    assert response.status_code == 422, response.text
    await db_session.refresh(session)
    assert world_tick(session) == 10 and current_activity(session).phase == 'waiting'
    dm.assert_awaited_once()


@pytest.mark.parametrize('fault', ['unfinished', 'identity', 'buffer'])
async def test_writer_requires_exact_completed_time_receipt_before_effects(db_session, client, observer, monkeypatch, fault):
    from fastapi import HTTPException
    from services.state_applicator import StateApplicator
    from services.exploration_activity_service import finish_activity
    actor, session, _ = observer
    _, _, _, _, _ = await start_action(client, db_session, observer, monkeypatch)
    row = current_activity(session)
    raw = row.context['result_json']
    if fault != 'unfinished':
        row.elapsed_rounds = row.required_rounds
        finish_activity(session, row)
    if fault == 'buffer':
        raw = raw.replace('Buffered final-only outcome.', 'Forged result')
    with pytest.raises(HTTPException) as raised:
        await StateApplicator(db_session).apply(session, raw, [actor],
            time_paid_activity_id='wrong-id' if fault == 'identity' else row.id)
    assert raised.value.status_code == 409
    assert 'narrative-result' not in read_gameplay_state(session).world.facts
    await db_session.rollback()
