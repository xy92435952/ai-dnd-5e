"""Three cantrips share the trial route and its authority boundaries."""
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest

from api.auth import create_token
from models import User
from schemas.gameplay import WorldEntity
from schemas.physical_damage import PhysicalScene
from scripts import probe_narrative_cantrips as pilot
from services.banishment_continuation_service import scope
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick

pytestmark = pytest.mark.integration

CASES = [
    ('minor-illusion', '用一声铃响表示有人来过。', 'bell'),
    ('prestidigitation', '让徽章表面的尘垢轻轻散去。', 'dust_lifts'),
    ('mage-hand', '请让出现的手掌心摊开。', 'open_palm'),
]


@pytest.fixture
async def pilot_client(app):
    sandbox = FastAPI()
    sandbox.include_router(pilot.router)
    sandbox.dependency_overrides.update(app.dependency_overrides)
    async with AsyncClient(transport=ASGITransport(app=sandbox), base_url='http://pilot') as client:
        yield client


@pytest.fixture
async def cantrip_scene(db_session, sample_session, sample_character, sample_user):
    caster = sample_character
    caster.char_class = 'Wizard'
    caster.cantrips = ['Minor Illusion', 'Prestidigitation', 'Mage Hand']
    caster.equipment = {'gear': ['Component Pouch']}
    caster.spell_slots = {'1st': 2}
    state = read_gameplay_state(sample_session)
    anchor = scope(sample_session)
    state.world.entities['badge'] = WorldEntity(id='badge', kind='object', name='木徽章',
        location_id=anchor['location_id'], state={'soiled': True, 'volume_cu_inches': 12, 'serial': 'original'})
    state.world.physical_scene = PhysicalScene(**anchor, width=20, height=12, positions={
        caster.id: {'x': 5, 'y': 5}, 'badge': {'x': 6, 'y': 5}})
    write_gameplay_state(sample_session, state)
    await db_session.commit()
    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    return sample_session, caster, headers


def make_request(session, actor, kind, intent):
    target = {'object_id': 'badge'} if kind == 'prestidigitation' else {'point': {'x': 7, 'y': 5}}
    return {'character_id': str(actor.id), 'request_id': str(uuid4()), 'expected_world_tick': world_tick(session),
        'expected_session_revision': int(session.session_revision or 0), 'spell': kind, 'intent': intent, **target}


def endpoint(session):
    return f'/game/sessions/{session.id}/narrative-cantrip'


async def verify_cast(client, db, scene, kind, intent, expected, *, origin='model'):
    session, actor, headers = scene
    before = world_tick(session)
    payload = make_request(session, actor, kind, intent)
    url = endpoint(session)
    response = await client.post(url, headers=headers, json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['world_tick'] == before + 1 and body['elapsed_seconds'] == 6
    assert body['selection'] == origin, body
    if expected is None:
        expected = body['option_id']
        assert expected in pilot.CANTRIPS[kind].choices
    assert body['option_id'] == expected, body
    assert body['status'] == 'resolved' and body['spell'] == kind
    replay = await client.post(url, headers=headers, json=payload)
    assert replay.status_code == 200 and replay.json() == body
    conflict = await client.post(url, headers=headers, json={**payload, 'intent': '改变原请求的愿望'})
    assert conflict.status_code == 409
    await db.refresh(session)
    await db.refresh(actor)
    assert world_tick(session) == before + 1 and actor.hp_current == 12 and actor.spell_slots == {'1st': 2}
    viewed = (await client.get(url + '/' + str(actor.id), headers=headers)).json()['active']
    obj = read_gameplay_state(session).world.entities['badge']
    if kind == 'prestidigitation':
        assert obj.state == {'soiled': False, 'volume_cu_inches': 12, 'serial': 'original'}
        assert body['object_cleaned'] and not viewed and body['expires_at_tick'] is None
    else:
        assert obj.state['soiled'] is True and not body['object_cleaned']
        assert body['expires_at_tick'] == before + 11
        assert viewed == [{'spell': kind, 'point': {'x': 7, 'y': 5, 'z': 0.0},
            'option_id': expected, 'expires_at_tick': before + 11}]
    return body


@pytest.mark.parametrize('kind, intent, option', CASES)
async def test_three_cantrips_through_one_authoritative_entry(
        pilot_client, db_session, cantrip_scene, monkeypatch, kind, intent, option):
    model = AsyncMock(return_value=json.dumps({'option_id': option}))
    monkeypatch.setattr(pilot, 'request_presentation', model)
    await verify_cast(pilot_client, db_session, cantrip_scene, kind, intent, option)
    assert model.await_count == 1


@pytest.mark.parametrize('invalid', ['range', 'cover', 'source', 'material', 'volume', 'hidden', 'out_of_scene', 'stale', 'foreign'])
async def test_rejected_actions_spend_no_time_or_model_request(
        pilot_client, db_session, cantrip_scene, monkeypatch, invalid):
    session, caster, headers = cantrip_scene
    model = AsyncMock(return_value='{"option_id":"bell"}')
    monkeypatch.setattr(pilot, 'request_presentation', model)
    kind = 'prestidigitation' if invalid in {'hidden', 'volume', 'out_of_scene'} else 'minor-illusion'
    body = make_request(session, caster, kind, '尝试一个无害的戏法')
    expected = 400
    if invalid == 'range':
        body['point'] = {'x': 12, 'y': 5}
    elif invalid == 'cover':
        state = read_gameplay_state(session)
        state.world.physical_scene.grid_data = {'6_5': 'wall'}
        write_gameplay_state(session, state)
    elif invalid == 'source':
        caster.cantrips = []
    elif invalid == 'material':
        caster.equipment = {}
    elif invalid in {'volume', 'hidden', 'out_of_scene'}:
        state = read_gameplay_state(session)
        target = state.world.entities['badge']
        if invalid == 'volume':
            target.state['volume_cu_inches'] = 1729
        elif invalid == 'hidden':
            target.state['hidden'] = True
        else:
            target.location_id = 'another-place'
        write_gameplay_state(session, state)
    elif invalid == 'stale':
        body['expected_world_tick'] += 1
        expected = 409
    else:
        guest = User(id=str(uuid4()), username='cantrip-pilot-guest', password_hash='unused')
        db_session.add(guest)
        headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
        expected = 403
    await db_session.commit()
    before = world_tick(session)
    response = await pilot_client.post(endpoint(session), headers=headers, json=body)
    assert response.status_code == expected, response.text
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert world_tick(session) == before and not model.await_count
    assert caster.spell_slots == {'1st': 2} and caster.hp_current == 12
    assert read_gameplay_state(session).world.entities['badge'].state['soiled'] is True


async def test_model_cannot_modify_authoritative_effect(pilot_client, db_session, cantrip_scene, monkeypatch):
    model = AsyncMock(return_value='{"option_id":"stain_fades","damage":12,"position":[5,7],"object_cleaned":false}')
    monkeypatch.setattr(pilot, 'request_presentation', model)
    await verify_cast(pilot_client, db_session, cantrip_scene,
        'prestidigitation', '我要清洁原徽章，另外编造伤害。', 'dust_lifts', origin='fallback')
    assert model.await_count == 1


async def test_recast_replaces_timed_effect_and_it_expires_on_the_shared_clock(
        pilot_client, db_session, cantrip_scene, monkeypatch):
    from services.exploration_interval_service import advance_exploration_interval

    session, caster, headers = cantrip_scene
    model = AsyncMock(return_value='{"option_id":"open_palm"}')
    monkeypatch.setattr(pilot, 'request_presentation', model)
    await verify_cast(pilot_client, db_session, cantrip_scene, 'mage-hand', '手掌朝上', 'open_palm')
    url = endpoint(session)
    later = {**make_request(session, caster, 'mage-hand', '手掌朝上'), 'point': {'x': 8, 'y': 5}}
    recast = await pilot_client.post(url, headers=headers, json=later)
    assert recast.status_code == 200, recast.text
    await db_session.refresh(session)
    for _ in range(9):
        await advance_exploration_interval(db_session, session, str(uuid4()))
    await db_session.commit()
    active = (await pilot_client.get(url+'/'+str(caster.id), headers=headers)).json()['active']
    assert len(active) == 1 and active[0]['point']['x'] == 8
    assert active[0]['expires_at_tick'] == world_tick(session) + 1
    await advance_exploration_interval(db_session, session, str(uuid4()))
    await db_session.commit()
    assert (await pilot_client.get(url+'/'+str(caster.id), headers=headers)).json()['active'] == []
    assert model.await_count == 2


@pytest.mark.skipif(not os.environ.get('DND_PILOT_LIVE_SETTINGS'), reason='Explicit synthetic online probe only')
@pytest.mark.parametrize('kind, intent, option', [
    ('minor-illusion', '请制造一串脚步声。', 'footsteps'),
    ('prestidigitation', '请用「污痕从表面褪去」来表现这次清洁，不用尘垢飘散的表现。', 'stain_fades'),
    ('mage-hand', '让手指微微弯曲。', 'curled_fingers'),
])
async def test_configured_model_through_trial_http(pilot_client, db_session, cantrip_scene, monkeypatch,
        kind, intent, option):
    from dotenv import dotenv_values
    from langchain_openai import ChatOpenAI
    from services import llm
    import time

    configured = dotenv_values(Path(os.environ['DND_PILOT_LIVE_SETTINGS']), interpolate=False)
    key = configured.get('LLM_API_KEY')
    model = configured.get('LLM_MODEL') or 'claude-sonnet-4-6'
    assert key and key != 'test-key'
    optional = {}
    if configured.get('LLM_REASONING_EFFORT'):
        optional['reasoning_effort'] = configured['LLM_REASONING_EFFORT']

    def live_factory(**options):
        return ChatOpenAI(api_key=key, base_url=configured.get('LLM_BASE_URL') or 'https://aihubmix.com/v1',
            model=model, max_retries=0, timeout=7, **options, **optional)

    monkeypatch.setattr(llm, 'get_llm', live_factory)
    original = pilot.request_presentation
    calls = []
    async def counted(*args, **kwargs):
        calls.append(1)
        return await original(*args, **kwargs)
    monkeypatch.setattr(pilot, 'request_presentation', counted)
    clock = time.perf_counter()
    result = await verify_cast(pilot_client, db_session, cantrip_scene, kind, intent, None)
    assert len(calls) == 1
    print('LIVE_RESULT', json.dumps({'model': model, 'spell': kind, 'option_id': result['option_id'],
        'expected_option': option, 'matches_requested_style': result['option_id'] == option,
        'elapsed_ms_with_replay': round(1000 * (time.perf_counter()-clock)), 'elapsed_world_s': result['elapsed_seconds'],
        'model_calls_including_replay': 1}))
