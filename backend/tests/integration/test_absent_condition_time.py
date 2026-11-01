"""World time ages absent party effects without granting scene actions or rest."""
import asyncio
import json
from copy import deepcopy
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest

from services.banishment_world_service import public_presence
from services.combat_spell_effect_service import _apply_condition_to_character
from services.langgraph_client import langgraph_client
from services.long_casting_clock_service import world_tick
from tests.integration.test_know_your_enemy import observer  # noqa: F401
from tests.integration.test_long_casting_clock import companion

pytestmark = pytest.mark.integration


async def stage(db, fixture, presence='location'):
    actor, session, headers = fixture
    away = await companion(db, session, actor)
    away.name = 'Absent clock target'
    away.hp_current = 5
    away.hit_dice_remaining = 0
    away.spell_slots = {'1st': 0}
    away.conditions = ['poisoned', 'frightened']
    away.condition_durations = {'frightened': 10}
    away.class_resources = {
        'location': {'current_location_id': 'tower'},
        'plane': {'current_plane': 'Feywild'},
        'departed': {'world_presence': {'status': 'departed'}},
    }[presence]
    for caster, rounds in [('older', 700), ('newer', 10)]:
        _apply_condition_to_character(away, 'blessed', rounds, caster_id=caster,
            spell_name='Bless', spell_level=1, is_concentration=False)
    await db.commit()
    assert not public_presence(away, session)['present']
    return actor, session, headers, away


def narrative(monkeypatch, session, actor, away, *, minutes=1):
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'narrative', 'narrative': 'The search is complete.',
        'needs_check': {'required': False}, 'state_delta': {'time_cost_minutes': minutes,
            # A scene result still cannot modify the absent creature's HP.
            'characters': [{'id': away.id, 'hp_change': -4}]},
    })})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    body = {'session_id': session.id, 'character_id': actor.id,
        'action_text': 'Search the gate for one minute.', 'idempotency_key': str(uuid4())}
    return '/game/action', body, dm


async def snapshot(db, session, away):
    await db.refresh(session)
    await db.refresh(away)
    return deepcopy((session.game_state, away.class_resources, away.conditions,
        away.condition_durations, away.hp_current, away.spell_slots, away.hit_dice_remaining))


async def check(db, session, away, elapsed):
    await db.refresh(session)
    await db.refresh(away)
    assert world_tick(session) == elapsed
    assert away.condition_durations['blessed']['duration_rounds'] == 700 - elapsed
    assert [row['caster_id'] for row in away.class_resources['condition_sources']['blessed']] == ['older']
    assert away.conditions == ['poisoned', 'blessed']
    assert away.hp_current == 5 and away.hit_dice_remaining == 0 and away.spell_slots == {'1st': 0}
    assert not public_presence(away, session)['present']


@pytest.mark.parametrize('presence', ['location', 'plane', 'departed'])
@pytest.mark.parametrize('entry', ['narrative', 'rest'])
async def test_absent_party_time_advances_without_scene_effects_or_rest_benefits(
        client, db_session, observer, monkeypatch, presence, entry):
    actor, session, auth, away = await stage(db_session, observer, presence)
    if entry == 'narrative':
        url, body, dm = narrative(monkeypatch, session, actor, away)
        elapsed = 10
    else:
        url, body, dm = f'/game/sessions/{session.id}/rest?rest_type=short', {'request_id': str(uuid4())}, None
        elapsed = 600
    response = await client.post(url, headers=auth, json=body)
    assert response.status_code == 200, response.text
    await check(db_session, session, away, elapsed)
    if entry == 'rest':
        assert away.id not in [row['character_id'] for row in response.json()['characters']]
    before = await snapshot(db_session, session, away)
    assert (await client.post(url, headers=auth, json=body)).json() == response.json()
    public = await client.get(f'/game/sessions/{session.id}', headers=auth)
    assert public.status_code == 200 and 'condition_clock' not in public.text
    projected = next(row for row in public.json()['companions'] if row['id'] == away.id)
    assert projected['presence'] == public_presence(away, session)
    assert set(projected['presence']) == {'present', 'status', 'reason'}
    assert public.json()['player']['presence'] == {'present': True, 'status': 'present', 'reason': None}
    assert await snapshot(db_session, session, away) == before
    if dm:
        dm.assert_awaited_once()


@pytest.mark.parametrize('entry', ['narrative', 'rest'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_time_and_absent_sources_commit_or_rollback_together(
        client, app, db_session, observer, monkeypatch, entry, after_commit):
    from httpx import AsyncClient, ASGITransport
    from services import game_exploration_service, rest_service
    actor, session, auth, away = await stage(db_session, observer)
    if entry == 'narrative':
        url, body, _ = narrative(monkeypatch, session, actor, away)
        module, elapsed = game_exploration_service, 10
    else:
        url, body = f'/game/sessions/{session.id}/rest?rest_type=short', {'request_id': str(uuid4())}
        module, elapsed = rest_service, 600
    commit = module.commit_revisioned
    async def fail(*args, **kwargs):
        if after_commit:
            await commit(*args, **kwargs)
        raise RuntimeError('absent time final commit fault')
    monkeypatch.setattr(module, 'commit_revisioned', fail)
    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url='http://test') as fault:
        response = await fault.post(url, headers=auth, json=body)
    assert response.status_code >= 500
    monkeypatch.setattr(module, 'commit_revisioned', commit)
    await db_session.refresh(session)
    await db_session.refresh(away)
    assert world_tick(session) == (elapsed if after_commit else 0)
    assert away.condition_durations['blessed']['duration_rounds'] == (700 - elapsed if after_commit else 10)
    recovered = await client.post(url, headers=auth, json=body)
    assert recovered.status_code == 200, recovered.text
    await check(db_session, session, away, elapsed)
    before = await snapshot(db_session, session, away)
    assert (await client.post(url, headers=auth, json=body)).json() == recovered.json()
    assert await snapshot(db_session, session, away) == before


@pytest.mark.parametrize('entry', ['narrative', 'rest'])
async def test_concurrent_original_time_command_does_not_double_age_absent_party(
        client, db_session, observer, monkeypatch, entry):
    actor, session, auth, away = await stage(db_session, observer)
    if entry == 'narrative':
        url, body, dm = narrative(monkeypatch, session, actor, away)
        elapsed = 10
    else:
        url, body, dm = f'/game/sessions/{session.id}/rest?rest_type=short', {'request_id': str(uuid4())}, None
        elapsed = 600
    responses = await asyncio.gather(*(client.post(url, headers=auth, json=body) for _ in range(2)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    await check(db_session, session, away, elapsed)
    if dm:
        dm.assert_awaited_once()


@pytest.mark.parametrize('interrupted', [False, True])
async def test_long_rest_only_ages_absent_party_for_actual_elapsed_time(
        client, db_session, observer, interrupted):
    from schemas.gameplay import WorldEvent
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    actor, session, auth, away = await stage(db_session, observer)
    if interrupted:
        state = read_gameplay_state(session)
        state.world.events['alarm'] = WorldEvent(id='alarm', due_minute=1,
            description='The alarm interrupts the rest.', interrupts_rest=True)
        write_gameplay_state(session, state)
        await db_session.commit()
    response = await client.post(f'/game/sessions/{session.id}/rest?rest_type=long', headers=auth,
        json={'request_id': str(uuid4())})
    assert response.status_code == 200, response.text
    await db_session.refresh(session)
    await db_session.refresh(away)
    if interrupted:
        assert response.json()['interrupted']
        await check(db_session, session, away, 10)
    else:
        assert world_tick(session) == 4800
        assert away.conditions == ['poisoned'] and away.condition_durations == {}
        assert not away.class_resources.get('condition_sources')
        assert away.hp_current == 5 and away.hit_dice_remaining == 0 and away.spell_slots == {'1st': 0}
    assert away.id not in read_gameplay_state(session).world.clock.last_long_rest_started
    assert away.id not in [row['character_id'] for row in response.json()['characters']]


async def test_six_second_intervals_and_minute_commands_share_party_membership(db_session, observer):
    from models import Character
    from services.exploration_interval_service import advance_exploration_interval
    actor, session, _, away = await stage(db_session, observer)
    outsider = Character(id=str(uuid4()), session_id=session.id, name='Not a party companion', race='Human',
        char_class='Fighter', level=1, is_player=False, hp_current=5, conditions=['frightened'],
        condition_durations={'frightened': 10}, ability_scores=actor.ability_scores, derived={}, class_resources={})
    db_session.add(outsider)
    await db_session.commit()
    for step in range(10):
        await advance_exploration_interval(db_session, session, f'absent-step:{step}')
    await db_session.commit()
    await check(db_session, session, away, 10)
    await db_session.refresh(outsider)
    assert outsider.condition_durations == {'frightened': 10}


async def test_ai_takeover_advances_absent_party_once(client, db_session, observer, monkeypatch):
    from services.character_control_service import set_character_control
    actor, session, auth, away = await stage(db_session, observer)
    set_character_control(session, actor, user_id=None)
    await db_session.commit()
    _, _, dm = narrative(monkeypatch, session, actor, away)
    generate = AsyncMock(return_value='Search the gate for one minute.')
    monkeypatch.setattr(langgraph_client, 'generate_takeover_action', generate)
    body = {'character_id': actor.id, 'request_id': str(uuid4())}
    url = f'/game/sessions/{session.id}/ai-takeover'
    response = await client.post(url, headers=auth, json=body)
    assert response.status_code == 200, response.text
    await check(db_session, session, away, 10)
    assert (await client.post(url, headers=auth, json=body)).json() == response.json()
    dm.assert_awaited_once()
    generate.assert_awaited_once()


async def test_absent_stoneskin_source_ticks_once_then_expires_during_rest(
        client, db_session, observer, monkeypatch):
    from services.combat_concentration_effect_service import set_concentration_with_cleanup
    from services.concentration_identity_service import INSTANCE_KEY
    from services.stoneskin_service import apply_stoneskin, advance_stoneskin_clock
    actor, session, auth, away = await stage(db_session, observer)
    # Seed an already-paid executor effect; this is not new casting admission.
    await set_concentration_with_cleanup(db_session, session, away, 'Stoneskin')
    apply_stoneskin(away, actor, spell_level=4)
    await advance_stoneskin_clock(db_session, session, away, elapsed_rounds=589)
    await db_session.commit()
    url, body, _ = narrative(monkeypatch, session, actor, away)
    response = await client.post(url, headers=auth, json=body)
    assert response.status_code == 200, response.text
    await check(db_session, session, away, 10)
    await db_session.refresh(actor)
    assert away.class_resources[INSTANCE_KEY]['timed_effect']['duration_rounds'] == 1
    assert actor.condition_durations['stoneskin']['duration_rounds'] == 1
    rest = await client.post(f'/game/sessions/{session.id}/rest?rest_type=short', headers=auth,
        json={'request_id': str(uuid4())})
    assert rest.status_code == 200, rest.text
    await check(db_session, session, away, 610)
    await db_session.refresh(actor)
    assert away.concentration is None and 'stoneskin' not in actor.conditions
    assert 'stoneskin' in rest.json()['characters'][0]['conditions_removed']


async def test_multiplayer_absent_member_ages_without_rest_consent_or_benefits(
        client, db_session, observer, sample_user):
    from datetime import datetime
    from models import User, SessionMember
    from api.auth import create_token
    from services.character_control_service import set_character_control
    actor, session, auth, away = await stage(db_session, observer)
    guest = User(id=str(uuid4()), username='absent-clock-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    away.is_player = True
    set_character_control(session, actor, user_id=sample_user.id)
    set_character_control(session, away, user_id=guest.id)
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=actor.id,
            role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=away.id,
            role='player', last_seen_at=datetime.utcnow()),
    ])
    await db_session.commit()
    # The fixture bypasses room creation; initialize its required group metadata
    # before comparing read/replay state, just as a normal room already has it.
    from services.room_group_service import ensure_multiplayer_state
    await ensure_multiplayer_state(db_session, session.id)
    gh = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    url = f'/game/sessions/{session.id}/rest?rest_type=short'
    before = await snapshot(db_session, session, away)
    denied = await client.post(url, headers=gh, json={'request_id': str(uuid4())})
    assert denied.status_code == 403, denied.text
    assert await snapshot(db_session, session, away) == before
    body = {'request_id': str(uuid4())}
    result = await client.post(url, headers=auth, json=body)
    assert result.status_code == 200 and result.json()['status'] == 'completed', result.text
    assert [row['character_id'] for row in result.json()['characters']] == [actor.id]
    await check(db_session, session, away, 600)
    saved = await snapshot(db_session, session, away)
    for headers in (auth, gh):
        public = await client.get(f'/game/sessions/{session.id}', headers=headers)
        assert public.status_code == 200 and 'condition_clock' not in public.text
    assert (await client.post(url, headers=auth, json=body)).json() == result.json()
    assert await snapshot(db_session, session, away) == saved
