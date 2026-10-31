"""Real observation/preparation HTTP resumes shared time; spells use test probes."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from schemas.gameplay import WorldEvent, WorldPatch, WorldEntity
from services.gameplay_domain import read_gameplay_state, write_gameplay_state, initialize_gameplay
from services.exploration_activity_service import current_activity
from services.long_casting_clock_service import world_tick
from tests.integration.test_know_your_enemy import observer  # noqa: F401
from tests.integration.test_long_casting_clock import companion
from tests.integration.test_long_casting_actions import start, saved, request, command, probe
from tests.integration.test_weapon_bond_endpoints import request_body
from tests.integration.test_spell_preparation_timing import wizard

pytestmark = pytest.mark.integration


async def peer_cast(db, session, actor, *, credits=2):
    peer = await companion(db, session, actor)
    row = await start(db, session, peer)
    for _ in range(credits): await command(db, session, request(session, peer, row))
    return peer, row


async def begin_observation(client, db, fixture, **kwargs):
    actor, session, auth = fixture
    peer, cast = await peer_cast(db, session, actor, **kwargs)
    body = await request_body(client, actor, auth, target_id='world:guard', characteristics=['str', 'ac'])
    url = f'/characters/{actor.id}/know-your-enemy'
    response = await client.post(url, headers=auth, json=body)
    assert response.status_code == 200, response.text
    await db.refresh(session)
    await db.refresh(peer)
    return peer, cast, url, body, response.json()


async def test_observation_pauses_and_original_request_finishes_only_remaining_time(client, db_session, observer):
    actor, session, auth = observer
    peer, cast, url, body, first = await begin_observation(client, db_session, observer)
    assert first['status'] == 'awaiting_spell_completion' and first['comparisons'] == []
    assert first['elapsed_seconds'] == 48 and first['pending_activity']['remaining_seconds'] == 12
    assert world_tick(session) == 10 and saved(session, cast).phase == 'ready'
    assert peer.spell_slots['1st'] == 2
    assert not [key for key in read_gameplay_state(session).world.facts if key.startswith('know-enemy:')]
    again = await client.post(url, headers=auth, json=body)
    assert again.status_code == 200 and again.json()['pending_activity'] == first['pending_activity']
    await db_session.refresh(session)
    assert world_tick(session) == 10
    await command(db_session, session, request(session, peer, cast), resolve=probe)
    finished = await client.post(url, headers=auth, json=body)
    assert finished.status_code == 200, finished.text
    result = finished.json()
    assert result['status'] == 'completed' and result['elapsed_seconds'] == 60 and result['pending_activity'] is None
    assert len(result['comparisons']) == 2
    await db_session.refresh(session)
    assert world_tick(session) == 12 and current_activity(session).phase == 'completed'
    assert peer.spell_slots['1st'] == 1
    assert (await client.post(url, headers=auth, json=body)).json() == result
    await db_session.refresh(session)
    assert world_tick(session) == 12
    assert len([key for key in read_gameplay_state(session).world.facts if key.startswith('know-enemy:')]) == 1


async def test_preparation_retains_original_list_until_full_activity_and_preserves_other_windows(client, db_session, observer):
    actor, session, auth = observer
    first_spell, second_spell = await wizard(db_session, actor)
    peer, cast = await peer_cast(db_session, session, actor)
    initialize_gameplay(session, [actor, peer])
    await db_session.commit()
    body = await request_body(client, actor, auth, prepared_spells=[first_spell, second_spell])
    url = f'/characters/{actor.id}/prepared-spells'
    first = await client.patch(url, headers=auth, json=body)
    assert first.status_code == 200, first.text
    result = first.json()
    assert result['status'] == 'awaiting_spell_completion'
    assert result['prepared_spells'] == [first_spell]
    assert result['pending_activity']['remaining_seconds'] == 132
    await db_session.refresh(session)
    await db_session.refresh(actor)
    await db_session.refresh(peer)
    assert world_tick(session) == 10 and actor.prepared_spells == [first_spell]
    await command(db_session, session, request(session, peer, cast), resolve=probe)
    finished = await client.patch(url, headers=auth, json=body)
    assert finished.status_code == 200, finished.text
    assert finished.json()['status'] == 'completed' and finished.json()['elapsed_seconds'] == 180
    await db_session.refresh(session)
    await db_session.refresh(actor)
    assert world_tick(session) == 32 and actor.prepared_spells == [first_spell, second_spell]
    assert actor.id not in read_gameplay_state(session).rests.preparation_windows
    assert peer.id in read_gameplay_state(session).rests.preparation_windows
    assert (await client.patch(url, headers=auth, json=body)).json() == finished.json()


@pytest.mark.parametrize('after_commit', [False, True])
@pytest.mark.parametrize('resume', [False, True])
async def test_activity_command_commit_faults_preserve_exact_remaining_work(client, app, db_session, observer, monkeypatch, after_commit, resume):
    actor, session, auth = observer
    peer, cast = await peer_cast(db_session, session, actor)
    body = await request_body(client, actor, auth, target_id='world:guard', characteristics=['str', 'ac'])
    url = f'/characters/{actor.id}/know-your-enemy'
    if resume:
        first = await client.post(url, headers=auth, json=body)
        assert first.status_code == 200
        await db_session.refresh(session)
        await db_session.refresh(peer)
        await command(db_session, session, request(session, peer, cast), resolve=probe)
    original = AsyncSession.commit
    injected = False
    async def failing(db):
        nonlocal injected
        if not injected:
            injected = True
            if after_commit: await original(db)
            raise RuntimeError('activity commit fault')
        await original(db)
    monkeypatch.setattr(AsyncSession, 'commit', failing)
    from httpx import AsyncClient, ASGITransport
    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url='http://test') as failing_client:
        result = await failing_client.post(url, headers=auth, json=body)
    assert result.status_code >= 500
    monkeypatch.setattr(AsyncSession, 'commit', original)
    recovered = await client.post(url, headers=auth, json=body)
    assert recovered.status_code == 200, recovered.text
    await db_session.refresh(session)
    assert world_tick(session) == (12 if resume else 10)
    assert recovered.json()['status'] == ('completed' if resume else 'awaiting_spell_completion')
    assert current_activity(session).elapsed_rounds == (10 if resume else 8)


async def test_concurrent_resume_requests_share_one_final_effect_and_time(client, db_session, observer):
    actor, session, auth = observer
    peer, cast, url, body, _ = await begin_observation(client, db_session, observer)
    await command(db_session, session, request(session, peer, cast), resolve=probe)
    replies = await asyncio.gather(*(client.post(url, headers=auth, json=body) for _ in range(2)))
    assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
    assert replies[0].json() == replies[1].json()
    await db_session.refresh(session)
    assert world_tick(session) == 12
    assert len([key for key in read_gameplay_state(session).world.facts if key.startswith('know-enemy:')]) == 1


@pytest.mark.parametrize('after_commit', [False, True])
async def test_cancel_commit_failure_recovers_without_rewinding_time(client, app, db_session, observer, monkeypatch, after_commit):
    from httpx import AsyncClient, ASGITransport
    actor, session, auth = observer
    peer, cast, url, body, first = await begin_observation(client, db_session, observer)
    original = AsyncSession.commit
    async def failing(db):
        if after_commit:
            await original(db)
        raise RuntimeError('cancel commit fault')
    monkeypatch.setattr(AsyncSession, 'commit', failing)
    cancel_url = f'/characters/{actor.id}/activity/cancel'
    cancel_body = {'activity_id': first['pending_activity']['id']}
    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url='http://test') as fault_client:
        failed = await fault_client.post(cancel_url, headers=auth, json=cancel_body)
    assert failed.status_code >= 500
    monkeypatch.setattr(AsyncSession, 'commit', original)
    result = await client.post(cancel_url, headers=auth, json=cancel_body)
    assert result.status_code == 200 and result.json()['status'] == 'interrupted'
    assert (await client.post(url, headers=auth, json=body)).json() == result.json()
    await db_session.refresh(session)
    assert world_tick(session) == 10 and saved(session, cast).phase == 'ready'


async def test_saved_command_is_available_on_new_device_and_cancel_has_durable_result(client, db_session, observer):
    actor, session, auth = observer
    peer, cast, url, body, first = await begin_observation(client, db_session, observer)
    detail = (await client.get(f'/characters/{actor.id}', headers=auth)).json()
    saved_command = detail['pending_activity_command']
    assert saved_command['method'] == 'post' and saved_command['path'] == 'know-your-enemy'
    assert saved_command['body']['request_id'] == body['request_id']
    assert saved_command['body']['expected_session_revision'] == body['expected_session_revision']
    cancel = {'activity_id': first['pending_activity']['id']}
    stopped = await client.post(f'/characters/{actor.id}/activity/cancel', headers=auth, json=cancel)
    assert stopped.status_code == 200 and stopped.json()['status'] == 'interrupted'
    assert (await client.post(f'/characters/{actor.id}/activity/cancel', headers=auth, json=cancel)).json() == stopped.json()
    assert (await client.post(url, headers=auth, json=body)).json() == stopped.json()
    await db_session.refresh(session)
    assert world_tick(session) == 10 and current_activity(session).phase == 'interrupted'
    assert saved(session, cast).phase == 'ready'  # stopping observation does not stop another caster
    assert (await client.get(f'/characters/{actor.id}', headers=auth)).json()['pending_activity_command'] is None


@pytest.mark.parametrize('invalid', ['target', 'actor', 'changed_payload'])
async def test_resumption_revalidates_target_actor_and_original_intent(client, db_session, observer, invalid):
    actor, session, auth = observer
    peer, cast, url, body, _ = await begin_observation(client, db_session, observer)
    await command(db_session, session, request(session, peer, cast), resolve=probe)
    if invalid == 'target':
        state = read_gameplay_state(session)
        state.world.entities['guard'].location_id = 'elsewhere'
        write_gameplay_state(session, state)
    elif invalid == 'actor': actor.conditions = ['incapacitated']
    else: body = {**body, 'characteristics': ['str', 'dex']}
    await db_session.commit()
    result = await client.post(url, headers=auth, json=body)
    assert result.status_code == (409 if invalid == 'changed_payload' else 200), result.text
    if invalid != 'changed_payload': assert result.json()['status'] == 'interrupted'
    await db_session.refresh(session)
    assert world_tick(session) == 10
    assert not [key for key in read_gameplay_state(session).world.facts if key.startswith('know-enemy:')]


async def test_world_event_can_stop_observation_without_rewinding_peer_cast(client, db_session, observer):
    actor, session, auth = observer
    peer, cast = await peer_cast(db_session, session, actor, credits=1)
    state = read_gameplay_state(session)
    state.world.clock.subminute_rounds = 9
    state.adjudication.long_castings[cast.id].schedule.last_world_tick = 9
    state.world.events['depart'] = WorldEvent(id='depart', due_minute=1, description='private departure',
        effects=WorldPatch(entities=[WorldEntity(id='guard', kind='npc', name='Guard', location_id='tower')]))
    write_gameplay_state(session, state)
    await db_session.commit()
    body = await request_body(client, actor, auth, target_id='world:guard', characteristics=['str', 'ac'])
    result = await client.post(f'/characters/{actor.id}/know-your-enemy', headers=auth, json=body)
    assert result.status_code == 200, result.text
    assert result.json()['status'] == 'interrupted' and result.json()['elapsed_seconds'] == 6
    assert 'private departure' not in result.text and result.json()['comparisons'] == []
    await db_session.refresh(session)
    assert world_tick(session) == 10 and saved(session, cast).credited_rounds == 2


@pytest.mark.parametrize('resolution', ['complete', 'cancel'])
async def test_other_time_spending_actions_are_blocked_and_receipt_survives_compaction(client, db_session, observer, resolution):
    from services.combat_command_service import remember_combat_response, combat_receipt
    from services.exploration_interval_service import advance_exploration_interval
    from fastapi import HTTPException
    actor, session, auth = observer
    peer, cast, url, body, first = await begin_observation(client, db_session, observer)
    with pytest.raises(HTTPException, match='409'):
        await advance_exploration_interval(db_session, session, 'unrelated')
    for i in range(80):
        remember_combat_response(session, key=f'probe:{i}', combat_id='exploration', actor_id=peer.id,
                                 payload={'i': i}, response={'test_probe': True})
    await db_session.commit()
    records = read_gameplay_state(session).adjudication.combat_commands
    assert sum(record.response is not None for record in records.values()) == 64
    key = f'character-command:{actor.id}:{body["request_id"]}'
    assert combat_receipt(session, key).response['pending_activity']['id'] == first['pending_activity']['id']
    if resolution == 'complete':
        await command(db_session, session, request(session, peer, cast), resolve=probe)
        final = await client.post(url, headers=auth, json=body)
    else:
        final = await client.post(f'/characters/{actor.id}/activity/cancel', headers=auth,
                                  json={'activity_id': first['pending_activity']['id']})
    assert final.status_code == 200 and final.json()['status'] == ('completed' if resolution == 'complete' else 'interrupted')
    await db_session.refresh(session)
    remember_combat_response(session, key='probe:after-terminal', combat_id='exploration', actor_id=peer.id,
                             payload={}, response={'test_probe': True})
    await db_session.commit()
    assert (await client.post(url, headers=auth, json=body)).json() == final.json()


async def test_activity_transfer_exposes_original_request_only_to_current_controller(client, db_session, observer, sample_user):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    actor, session, auth = observer
    peer, cast, url, body, first = await begin_observation(client, db_session, observer)
    guest = User(id=str(uuid4()), username='activity-controller', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, role='player', character_id=actor.id, last_seen_at=datetime.utcnow())])
    set_character_control(session, actor, user_id=guest.id)
    await db_session.commit()
    guest_auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    old_detail = await client.get(f'/characters/{actor.id}', headers=auth)
    assert old_detail.status_code == 200 and old_detail.json()['pending_activity_command'] is None
    assert (await client.post(url, headers=auth, json=body)).status_code == 403
    cancel = {'activity_id': first['pending_activity']['id']}
    assert (await client.post(f'/characters/{actor.id}/activity/cancel', headers=auth, json=cancel)).status_code == 403
    new_detail = await client.get(f'/characters/{actor.id}', headers=guest_auth)
    assert new_detail.status_code == 200, new_detail.text
    assert new_detail.json()['pending_activity_command']['body']['request_id'] == body['request_id']
    for headers in (auth, guest_auth):
        public = await client.get(f'/game/sessions/{session.id}', headers=headers)
        assert public.status_code == 200, public.text
        assert 'exploration_activity' not in public.text and body['request_id'] not in public.text
    await command(db_session, session, request(session, peer, cast), resolve=probe)
    finished = await client.post(url, headers=guest_auth, json=body)
    assert finished.status_code == 200 and finished.json()['status'] == 'completed', finished.text
    await db_session.refresh(session)
    assert world_tick(session) == 12


@pytest.mark.parametrize('changed', ['known_spells', 'prepared_spells'])
async def test_preparation_eligibility_change_terminates_pending_command(client, db_session, observer, changed):
    actor, session, auth = observer
    first_spell, second_spell = await wizard(db_session, actor)
    peer, cast = await peer_cast(db_session, session, actor)
    initialize_gameplay(session, [actor, peer])
    await db_session.commit()
    body = await request_body(client, actor, auth, prepared_spells=[first_spell, second_spell])
    url = f'/characters/{actor.id}/prepared-spells'
    first = await client.patch(url, headers=auth, json=body)
    assert first.status_code == 200 and first.json()['pending_activity']
    await db_session.refresh(session)
    await db_session.refresh(actor)
    setattr(actor, changed, [first_spell] if changed == 'known_spells' else [first_spell, second_spell])
    await db_session.commit()
    result = await client.patch(url, headers=auth, json=body)
    assert result.status_code == 200 and result.json()['status'] == 'interrupted', result.text
    assert result.json()['pending_activity'] is None
    await db_session.refresh(session)
    assert current_activity(session).phase == 'interrupted' and world_tick(session) == 10
    assert (await client.patch(url, headers=auth, json=body)).json() == result.json()
