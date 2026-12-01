"""Scheduled illusion sounds use the real clock inside minute-sized activities."""
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from models import GameLog
from schemas.gameplay import WorldEntity, WorldEvent, WorldPatch
from services import exploration_npc_ruling_service as ruling
from services.exploration_activity_service import advance_activity, begin_activity, finish_activity
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_exploration_narrative_cantrips import add_observer, cantrip_scene, endpoint, make_request  # noqa: F401
from tests.integration.test_exploration_illusion_interaction import two_observers  # noqa: F401


pytestmark = pytest.mark.integration


async def cast_schedule(client, db, setup, offset):
    session, caster, owner = setup
    command = {**make_request(session, caster, 'minor-illusion', ''), 'sound_schedule': [
        {'offset_rounds': offset, 'description': '一声很轻的铜铃'}]}
    response = await client.post(endpoint(session), headers=owner, json=command)
    assert response.status_code == 200 and response.json()['world_tick'] == 1
    await db.refresh(session)


@pytest.mark.parametrize('boundary', ['ordinary', 'arrives', 'arrives_and_interrupts', 'interrupts', 'leaves'])
async def test_short_rest_orders_due_cues_before_expiry_and_world_events(
        client, db_session, cantrip_scene, combat_server_dice, monkeypatch, boundary):
    from sqlalchemy import select

    session, _, owner = cantrip_scene
    state = read_gameplay_state(session)
    arrives = boundary.startswith('arrives')
    interrupted = boundary.endswith('interrupts')
    add_observer(state, 'listener', {'x': 8, 'y': 5}, present_in_scene=not arrives)
    write_gameplay_state(session, state)
    await db_session.commit()
    original_ruling = ruling.rule_observers
    calls = []
    observation_tick = None

    async def stamp(current_session, *args):
        nonlocal observation_tick
        observation_tick = world_tick(current_session)
        return await original_ruling(current_session, *args)

    async def choose(stimulus, menus):
        assert stimulus == '一声很轻的铜铃'
        assert set(menus['1']['options']) == {'listen', 'examine_sound'}
        calls.append(observation_tick)
        return '{"choices":{"1":"examine_sound"}}'

    monkeypatch.setattr(ruling, 'rule_observers', stamp)
    monkeypatch.setattr(ruling, 'request_reactions', choose)
    expected_tick = 10 if arrives else None if boundary == 'leaves' else 3
    combat_server_dice(d20=[15] if expected_tick is not None else [])
    dice = dice_spy(monkeypatch)
    await cast_schedule(client, db_session, cantrip_scene, 9 if arrives or boundary == 'leaves' else 2)
    state = read_gameplay_state(session)
    if arrives or boundary == 'leaves':
        listener = state.world.entities['listener']
        changes = WorldEntity(id=listener.id, name=listener.name, kind='npc', location_id=listener.location_id,
            state={'present_in_scene': arrives})
        state.world.events['guard-movement'] = WorldEvent(id='guard-movement', due_minute=1,
            description='守卫按时换班。', interrupts_rest=interrupted, effects=WorldPatch(entities=[changes]))
    elif boundary == 'interrupts':
        state.world.events['bell-alarm'] = WorldEvent(id='bell-alarm', due_minute=1,
            description='城镇警报阻断休息。', interrupts_rest=True)
    write_gameplay_state(session, state)
    await db_session.commit()

    path = f'/game/sessions/{session.id}/rest?rest_type=short'
    request = {'request_id': str(uuid4())}
    response = await client.post(path, headers=owner, json=request)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['status'] == ('interrupted' if interrupted else 'completed')
    assert result['elapsed_seconds'] == (54 if interrupted else 3600)
    assert result['elapsed_minutes'] == (0 if interrupted else 60)
    duplicate = await client.post(path, headers=owner, json=request)
    assert duplicate.content == response.content
    assert calls == ([] if expected_tick is None else [expected_tick])
    assert sum(call.args == (1, 20) for call in dice.call_args_list) == len(calls)
    await db_session.refresh(session)
    assert world_tick(session) == (10 if interrupted else 601)
    effects = read_gameplay_state(session).adjudication.narrative_cantrips
    if not interrupted:
        assert not effects
    else:
        effect, = effects.values()
        assert effect.observer_rulings['listener'].action_tick == expected_tick
        assert effect.observer_rulings['listener'].check.dc == 10
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    assert sum('工坊守卫仔细辨听' in row.content for row in logs) == len(calls)
    assert all('一声很轻的铜铃' not in row.content and not row.dice_result for row in logs)


async def test_running_activity_allows_once_only_npc_observation_at_each_due_tick(
        client, db_session, cantrip_scene, monkeypatch):
    session, caster, _ = cantrip_scene
    state = read_gameplay_state(session)
    add_observer(state, 'listener', {'x': 8, 'y': 5})
    write_gameplay_state(session, state)
    await db_session.commit()
    choose = AsyncMock(return_value='{"choices":{"1":"listen"}}')
    monkeypatch.setattr('services.exploration_npc_ruling_service.request_reactions', choose)
    await cast_schedule(client, db_session, cantrip_scene, 2)
    row = begin_activity(session, caster, request_id=str(uuid4()), kind='observation', rounds=5, payload={})
    row = await advance_activity(db_session, session, row)
    assert row.elapsed_rounds == 5
    finish_activity(session, row)
    assert choose.await_count == 1 and choose.await_args.args[0] == '一声很轻的铜铃'
    assert world_tick(session) == 6
    effect, = read_gameplay_state(session).adjudication.narrative_cantrips.values()
    assert effect.observer_rulings['listener'].option_id == 'listen'


async def test_party_rest_decides_before_it_releases_a_scheduled_sound(
        client, db_session, two_observers, monkeypatch):
    session, caster, _, owner, guest = two_observers
    state = read_gameplay_state(session)
    add_observer(state, 'listener', {'x': 8, 'y': 5})
    write_gameplay_state(session, state)
    await db_session.commit()
    choose = AsyncMock(return_value='{"choices":{"1":"listen"}}')
    monkeypatch.setattr(ruling, 'request_reactions', choose)
    await cast_schedule(client, db_session, (session, caster, owner), 2)
    path = f'/game/sessions/{session.id}/rest?rest_type=short'
    proposal = await client.post(path, headers=owner, json={'request_id': str(uuid4())})
    assert proposal.status_code == 200 and proposal.json()['status'] == 'awaiting_consent'
    await db_session.refresh(session)
    assert world_tick(session) == 1 and not choose.called

    approval = {'request_id': str(uuid4()), 'proposal_id': proposal.json()['rest_id']}
    settled = await client.post(path, headers=guest, json=approval)
    assert settled.status_code == 200 and settled.json()['status'] == 'completed', settled.text
    assert settled.json()['elapsed_seconds'] == 3600 and choose.await_count == 1
    assert (await client.post(path, headers=guest, json=approval)).content == settled.content
    assert choose.await_count == 1
    await db_session.refresh(session)
    assert world_tick(session) == 601


async def test_narrative_minutes_offer_the_due_cue_once_without_model_authored_mechanics(
        client, db_session, cantrip_scene, monkeypatch):
    import json

    from services.langgraph_client import langgraph_client

    session, _, owner = cantrip_scene
    state = read_gameplay_state(session)
    add_observer(state, 'listener', {'x': 8, 'y': 5})
    write_gameplay_state(session, state)
    await db_session.commit()
    choose = AsyncMock(return_value='{"choices":{"1":"listen"}}')
    monkeypatch.setattr(ruling, 'request_reactions', choose)
    await cast_schedule(client, db_session, cantrip_scene, 2)
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({'narrative': '你等待了两分钟。',
        'needs_check': {'required': False}, 'state_delta': {'time_cost_minutes': 2}})})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    action = {'session_id': session.id, 'action_text': '等待两分钟', 'idempotency_key': str(uuid4())}
    response = await client.post('/game/action', headers=owner, json=action)
    assert response.status_code == 200, response.text
    assert choose.await_count == dm.await_count == 1
    assert (await client.post('/game/action', headers=owner, json=action)).json() == response.json()
    assert choose.await_count == dm.await_count == 1
    await db_session.refresh(session)
    assert world_tick(session) == 21
