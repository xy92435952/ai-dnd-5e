"""Real bond/rest HTTP; coordinated peer casts use a labelled test effect probe."""
import asyncio
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models import GameLog, User, SessionMember
from api.auth import create_token
from schemas.gameplay import WorldEvent
from services.character_control_service import set_character_control
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from services.exploration_activity_service import current_activity
from services.weapon_bond_service import BONDS, PENDING_BOND
from tests.integration.test_weapon_bond_endpoints import bond_character, request_body  # noqa: F401
from tests.integration.test_exploration_activity_continuation import peer_cast
from tests.integration.test_long_casting_actions import command, request, probe, saved

pytestmark = pytest.mark.integration


async def begin(client, db, fixture, *, ai=False, event=False):
    actor, session, auth = fixture
    if ai:
        set_character_control(session, actor, user_id=None)
        await db.commit()
    peer, cast = await peer_cast(db, session, actor)
    if event:
        state = read_gameplay_state(session)
        state.world.events['patrol'] = WorldEvent(id='patrol', due_minute=1, description='A patrol arrives', interrupts_rest=True)
        write_gameplay_state(session, state)
        await db.commit()
    body = await request_body(client, actor, auth, item_name='Dagger')
    url = f'/characters/{actor.id}/weapon-bond'
    result = await client.post(url, headers=auth, json=body)
    assert result.status_code == 200, result.text
    await db.refresh(session)
    await db.refresh(actor)
    await db.refresh(peer)
    return peer, cast, url, body, result.json()


@pytest.mark.parametrize('ai', [False, True])
async def test_bond_pauses_then_concurrent_original_requests_bind_one_physical_item(client, db_session, bond_character, ai):
    actor, session, auth = bond_character
    peer, cast, url, body, first = await begin(client, db_session, bond_character, ai=ai)
    assert first['pending_activity']['remaining_seconds'] == 3552 and first['elapsed_seconds'] == 48
    assert first['status'] == 'awaiting_spell_completion' and world_tick(session) == 10
    assert not actor.class_resources.get(BONDS) and PENDING_BOND not in actor.class_resources
    assert [w['quantity'] for w in actor.equipment['weapons']] == [1, 2]
    identity = actor.equipment['weapons'][0]['instance_id']
    restored = (await client.get(f'/characters/{actor.id}', headers=auth)).json()['pending_activity_command']
    from schemas.character_requests import WeaponBondRequest
    assert restored['path'] == 'weapon-bond' and restored['body'] == WeaponBondRequest.model_validate(body).model_dump()
    assert (await client.post(url, headers=auth, json=body)).json()['pending_activity'] == first['pending_activity']
    await db_session.refresh(session)
    await command(db_session, session, request(session, peer, cast), resolve=probe)
    replies = await asyncio.gather(*(client.post(url, headers=auth, json=body) for _ in range(2)))
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    assert replies[0].json() == replies[1].json()
    final = replies[0].json()
    assert final['status'] == 'completed' and final['weapon_id'] == identity and final['elapsed_seconds'] == 3600
    await db_session.refresh(session)
    await db_session.refresh(actor)
    assert world_tick(session) == 602 and current_activity(session).phase == 'completed'
    assert actor.class_resources[BONDS] == [{'weapon_id': identity, 'name': 'Dagger'}]
    assert [w['quantity'] for w in actor.equipment['weapons']] == [1, 2]
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    assert sum('绑定完成' in log.content for log in logs) == 1


@pytest.mark.parametrize('cause', ['cancel', 'event', 'missing_weapon', 'incapacitated', 'subclass', 'scene', 'bonds'])
async def test_invalid_or_stopped_ritual_never_becomes_a_future_rest_arrangement(client, db_session, bond_character, cause):
    actor, session, auth = bond_character
    peer, cast, url, body, first = await begin(client, db_session, bond_character, event=cause == 'event')
    if cause == 'cancel':
        response = await client.post(f'/characters/{actor.id}/activity/cancel', headers=auth,
            json={'activity_id': first['pending_activity']['id']})
    elif cause == 'event':
        response = await client.post(url, headers=auth, json=body)
    else:
        if cause == 'missing_weapon': actor.equipment = {'weapons': actor.equipment['weapons'][1:]}
        elif cause == 'incapacitated': actor.conditions = ['stunned']
        elif cause == 'subclass': actor.subclass = 'Champion'
        elif cause == 'scene': session.current_scene = 'Different location'
        else: actor.class_resources = {**actor.class_resources, BONDS: [{'weapon_id': 'another', 'name': 'Sword'}]}
        await db_session.commit()
        response = await client.post(url, headers=auth, json=body)
    assert response.status_code == 200 and response.json()['status'] == 'interrupted', response.text
    await db_session.refresh(session)
    await db_session.refresh(actor)
    assert world_tick(session) == 10
    assert PENDING_BOND not in actor.class_resources
    before = actor.class_resources.get(BONDS, [])
    actor.conditions = []
    await db_session.commit()
    # Explicit rest stops the ready peer but cannot resurrect the abandoned bond.
    result = await client.post(f'/game/sessions/{session.id}/rest?rest_type=short', headers=auth, json={'request_id': str(uuid4())})
    assert result.status_code == 200, result.text
    await db_session.refresh(actor)
    assert actor.class_resources.get(BONDS, []) == before
    assert (await client.post(url, headers=auth, json=body)).json()['status'] == 'interrupted'


async def test_bond_rejects_changed_original_request_and_other_time_consumers(client, db_session, bond_character):
    actor, session, auth = bond_character
    _, _, url, body, first = await begin(client, db_session, bond_character)
    altered = await client.post(url, headers=auth, json={**body, 'mode': 'during_rest'})
    assert altered.status_code == 409
    rest = await client.post(f'/game/sessions/{session.id}/rest?rest_type=short', headers=auth, json={'request_id': str(uuid4())})
    assert rest.status_code == 409
    await db_session.refresh(session)
    assert world_tick(session) == 10 and current_activity(session).id == first['pending_activity']['id']


@pytest.mark.parametrize('phase', ['initial_before', 'final_before', 'final_after'])
async def test_bond_transaction_fault_preserves_identity_and_exact_elapsed_time(client, app, db_session, bond_character, monkeypatch, phase):
    actor, session, auth = bond_character
    if phase == 'initial_before':
        peer, cast = await peer_cast(db_session, session, actor)
        url, body = f'/characters/{actor.id}/weapon-bond', await request_body(client, actor, auth, item_name='Dagger')
    else:
        peer, cast, url, body, _ = await begin(client, db_session, bond_character)
        await command(db_session, session, request(session, peer, cast), resolve=probe)
    original = AsyncSession.commit
    async def fault(db):
        if phase == 'final_after': await original(db)
        raise RuntimeError('bond commit fault')
    monkeypatch.setattr(AsyncSession, 'commit', fault)
    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url='http://test') as failing_client:
        failed = await failing_client.post(url, headers=auth, json=body)
    assert failed.status_code >= 500
    monkeypatch.setattr(AsyncSession, 'commit', original)
    await db_session.refresh(actor)
    await db_session.refresh(session)
    if phase == 'initial_before':
        assert len(actor.equipment['weapons']) == 1 and not actor.equipment['weapons'][0].get('instance_id')
        assert world_tick(session) == 2 and current_activity(session) is None
    result = await client.post(url, headers=auth, json=body)
    assert result.status_code == 200, result.text
    await db_session.refresh(actor)
    await db_session.refresh(session)
    assert [w['quantity'] for w in actor.equipment['weapons']] == [1, 2]
    assert world_tick(session) == (10 if phase == 'initial_before' else 602)
    assert len(actor.class_resources.get(BONDS, [])) == (0 if phase == 'initial_before' else 1)


@pytest.mark.parametrize('interruption_minute', [30, 60, 61, 120, None])
async def test_rest_binding_resolves_at_one_hour_independently_of_later_rest_benefits(client, db_session, bond_character, interruption_minute):
    actor, session, auth = bond_character
    actor.hp_current = 1
    actor.class_resources = {'second_wind_used': True}
    actor.conditions, actor.condition_durations = ['blessed'], {'blessed': 700}
    if interruption_minute:
        state = read_gameplay_state(session)
        state.world.events['ambush'] = WorldEvent(id='ambush', due_minute=interruption_minute, description='Ambush', interrupts_rest=True)
        write_gameplay_state(session, state)
    await db_session.commit()
    body = await request_body(client, actor, auth, item_name='Dagger', mode='during_rest')
    scheduled = await client.post(f'/characters/{actor.id}/weapon-bond', headers=auth, json=body)
    assert scheduled.status_code == 200, scheduled.text
    rest_id = str(uuid4())
    url = f'/game/sessions/{session.id}/rest'
    result = await client.post(url, headers=auth, json={'request_id': rest_id})
    assert result.status_code == 200, result.text
    bond = result.json()['characters'][0]['weapon_bond']
    complete_bond = interruption_minute is None or interruption_minute > 60
    assert bond['status'] == ('completed' if complete_bond else 'interrupted')
    assert bond['resolved_at_minute'] == min(interruption_minute or 480, 60)
    await db_session.refresh(actor)
    await db_session.refresh(session)
    assert bool(actor.class_resources.get(BONDS)) is complete_bond
    assert PENDING_BOND not in actor.class_resources
    if interruption_minute:
        assert actor.hp_current == 1 and actor.class_resources['second_wind_used'] is True
    remaining = max(0, 700 - (interruption_minute or 480) * 10)
    assert actor.condition_durations.get('blessed', 0) == remaining
    assert (await client.post(url, headers=auth, json={'request_id': rest_id})).json() == result.json()


async def test_rest_cannot_start_scheduled_ritual_while_incapacitated_then_grant_it_after_expiry(client, db_session, bond_character):
    actor, session, auth = bond_character
    scheduled = await client.post(f'/characters/{actor.id}/weapon-bond', headers=auth,
        json=await request_body(client, actor, auth, item_name='Dagger', mode='during_rest'))
    assert scheduled.status_code == 200
    await db_session.refresh(actor)
    actor.conditions, actor.condition_durations = ['stunned'], {'stunned': 10}
    await db_session.commit()
    result = await client.post(f'/game/sessions/{session.id}/rest?rest_type=short', headers=auth, json={'request_id': str(uuid4())})
    assert result.status_code == 200, result.text
    assert result.json()['characters'][0]['weapon_bond']['status'] == 'interrupted'
    await db_session.refresh(actor)
    assert not actor.class_resources.get(BONDS) and 'stunned' not in actor.conditions


@pytest.mark.parametrize('cancel', [False, True])
async def test_current_controller_can_recover_bond_but_previous_controller_cannot(client, db_session, bond_character, sample_user, cancel):
    from datetime import datetime
    actor, session, auth = bond_character
    guest = User(id=str(uuid4()), username='bond-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    host_seat = SessionMember(session_id=session.id, user_id=sample_user.id, character_id=actor.id, role='host', last_seen_at=datetime.utcnow())
    guest_seat = SessionMember(session_id=session.id, user_id=guest.id, role='player', last_seen_at=datetime.utcnow())
    db_session.add_all([host_seat, guest_seat])
    await db_session.commit()
    peer, cast, url, body, first = await begin(client, db_session, bond_character)
    set_character_control(session, actor, user_id=guest.id)
    host_seat.character_id, guest_seat.character_id = None, actor.id
    await db_session.commit()
    guest_auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    assert (await client.post(url, headers=auth, json=body)).status_code == 403
    detail = (await client.get(f'/characters/{actor.id}', headers=guest_auth)).json()
    assert detail['pending_activity_command']['activity']['id'] == first['pending_activity']['id']
    public = await client.get(f'/game/sessions/{session.id}', headers=guest_auth)
    assert 'original_command' not in public.text and 'replace_weapon_id' not in public.text
    if cancel:
        response = await client.post(f'/characters/{actor.id}/activity/cancel', headers=guest_auth,
            json={'activity_id': first['pending_activity']['id']})
    else:
        await command(db_session, session, request(session, peer, cast), resolve=probe)
        response = await client.post(url, headers=guest_auth, json=detail['pending_activity_command']['body'])
    assert response.status_code == 200, response.text
    assert response.json()['status'] == ('interrupted' if cancel else 'completed')
    assert (await client.post(url, headers=auth, json=body)).status_code == 403
    assert (await client.post(url, headers=guest_auth, json=body)).json() == response.json()


@pytest.mark.parametrize('ready', [False, True])
@pytest.mark.parametrize('decision', ['accept', 'cancel'])
async def test_party_rest_stops_casting_only_after_every_controller_agrees(client, db_session, bond_character, sample_user, ready, decision):
    from datetime import datetime
    from services.exploration_interval_service import advance_exploration_interval
    actor, session, auth = bond_character
    peer, cast = await peer_cast(db_session, session, actor)
    if ready:
        for i in range(8): await advance_exploration_interval(db_session, session, f'test-ready:{i}')
        await db_session.commit()
    initial_tick = world_tick(session)
    guest = User(id=str(uuid4()), username='rest-caster', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    set_character_control(session, peer, user_id=guest.id)
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=actor.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=peer.id, role='player', last_seen_at=datetime.utcnow()),
    ])
    await db_session.commit()
    url, rest_id = f'/game/sessions/{session.id}/rest?rest_type=short', str(uuid4())
    proposed = await client.post(url, headers=auth, json={'request_id': rest_id})
    assert proposed.status_code == 200 and proposed.json()['status'] == 'awaiting_consent', proposed.text
    await db_session.refresh(session)
    assert world_tick(session) == initial_tick and saved(session, cast).phase == ('ready' if ready else 'casting')
    response = await client.post(url, headers={'Authorization': f'Bearer {create_token(guest.id, guest.username)}'},
        json={'proposal_id': rest_id, 'decision': 'agree' if decision == 'accept' else 'cancel'})
    assert response.status_code == 200, response.text
    await db_session.refresh(session)
    await db_session.refresh(peer)
    assert saved(session, cast).phase == ('interrupted' if decision == 'accept' else 'ready' if ready else 'casting')
    assert peer.spell_slots['1st'] == 2
    assert world_tick(session) == initial_tick + (600 if decision == 'accept' else 0)


@pytest.mark.parametrize('after_commit', [False, True])
async def test_rest_segments_and_completed_bond_rollback_or_replay_together(client, app, db_session, bond_character, monkeypatch, after_commit):
    actor, session, auth = bond_character
    state = read_gameplay_state(session)
    state.world.events['late'] = WorldEvent(id='late', due_minute=120, description='late interruption', interrupts_rest=True)
    write_gameplay_state(session, state)
    await db_session.commit()
    response = await client.post(f'/characters/{actor.id}/weapon-bond', headers=auth,
        json=await request_body(client, actor, auth, item_name='Dagger', mode='during_rest'))
    assert response.status_code == 200
    rest_id, url = str(uuid4()), f'/game/sessions/{session.id}/rest'
    original = AsyncSession.commit
    async def fault(db):
        if after_commit: await original(db)
        raise RuntimeError('rest segment commit fault')
    monkeypatch.setattr(AsyncSession, 'commit', fault)
    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url='http://test') as failing_client:
        response = await failing_client.post(url, headers=auth, json={'request_id': rest_id})
    assert response.status_code >= 500
    monkeypatch.setattr(AsyncSession, 'commit', original)
    final = await client.post(url, headers=auth, json={'request_id': rest_id})
    assert final.status_code == 200 and final.json()['status'] == 'interrupted', final.text
    assert final.json()['characters'][0]['weapon_bond']['status'] == 'completed'
    await db_session.refresh(actor)
    await db_session.refresh(session)
    assert world_tick(session) == 1200 and len(actor.class_resources[BONDS]) == 1
    assert (await client.post(url, headers=auth, json={'request_id': rest_id})).json() == final.json()
