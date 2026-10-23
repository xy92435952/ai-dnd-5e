import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from api.auth import create_token
from models import GameLog
from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived

pytestmark = pytest.mark.integration


@pytest.fixture
async def fighter(db_session, sample_character, sample_session, sample_user):
    hero, session = sample_character, sample_session
    hero.char_class, hero.level = 'Fighter', 9
    hero.derived = calc_derived('Fighter', 9, hero.ability_scores, 'Champion')
    hero.hp_current, hero.conditions = 5, []
    hero.class_resources = {'second_wind_used': False, 'indomitable_remaining': 0}
    session.combat_active = False
    set_character_control(session, hero, user_id=sample_user.id)
    await db_session.commit()
    return hero, session, {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}


async def command(client, hero, headers):
    snapshot = await client.get(f'/characters/{hero.id}', headers=headers)
    assert snapshot.status_code == 200, snapshot.text
    context = snapshot.json()['command_context']
    return {'request_id': str(uuid4()), 'expected_session_revision': context['expected_session_revision']}


@pytest.mark.parametrize('rest_type', ['short', 'long'])
async def test_actual_healing_concurrent_retry_rest_and_old_receipt(client, db_session, fighter,
        combat_server_dice, rest_type):
    hero, session, headers = fighter
    url = f'/characters/{hero.id}/second-wind'
    body = await command(client, hero, headers)
    combat_server_dice(damage=[4])
    first, second = await asyncio.gather(*(client.post(url, headers=headers, json=body) for _ in range(2)))
    assert first.status_code == second.status_code == 200, (first.text, second.text)
    assert first.json() == second.json()
    result = first.json()
    assert result['hp_before'] == 5 and result['hp_after'] == 18
    assert result['dice_roll']['result'] == 4 and result['dice_roll']['total'] == 13
    await db_session.refresh(hero)
    assert hero.hp_current == 18 and hero.class_resources['second_wind_used']
    assert await db_session.scalar(select(func.count()).select_from(GameLog).where(GameLog.session_id == session.id)) == 1
    rejected = await client.post(url, headers=headers, json=await command(client, hero, headers))
    assert rejected.status_code == 409
    rested = await client.post(f'/game/sessions/{session.id}/rest?rest_type={rest_type}',
        headers=headers, json={'request_id': f'rest-{rest_type}'})
    assert rested.status_code == 200, rested.text
    await db_session.refresh(hero)
    assert not hero.class_resources['second_wind_used']
    assert hero.class_resources['indomitable_remaining'] == (0 if rest_type == 'short' else 1)
    hp_after_rest = hero.hp_current
    assert (await client.post(url, headers=headers, json=body)).json() == result
    await db_session.refresh(hero)
    assert hero.hp_current == hp_after_rest and not hero.class_resources['second_wind_used']
    hero.hp_current = 5
    await db_session.commit()
    assert (await client.post(url, headers=headers, json=await command(client, hero, headers))).status_code == 200


@pytest.mark.parametrize('case', ['combat', 'full_hp', 'used', 'dead', 'zero_hp', 'stunned', 'wrong_class', 'stale', 'tampered'])
async def test_invalid_actions_never_roll_or_spend(client, db_session, fighter, monkeypatch, case):
    hero, session, headers = fighter
    body = await command(client, hero, headers)
    if case == 'combat': session.combat_active = True
    if case == 'full_hp': hero.hp_current = hero.derived['hp_max']
    if case == 'used': hero.class_resources = {**hero.class_resources, 'second_wind_used': True}
    if case == 'dead':
        hero.hp_current, hero.death_saves = 0, {'successes': 0, 'failures': 3}
    if case == 'zero_hp': hero.hp_current = 0
    if case == 'stunned': hero.conditions = ['stunned']
    if case == 'wrong_class': hero.char_class = 'Wizard'
    if case == 'stale': body['expected_session_revision'] += 1
    if case == 'tampered': body['healing'] = 1000
    await db_session.commit()
    hp, resources = hero.hp_current, dict(hero.class_resources)
    def no_roll(*_): raise AssertionError('rejected action rolled dice')
    monkeypatch.setattr('api.character_features.roll_dice', no_roll)
    response = await client.post(f'/characters/{hero.id}/second-wind', headers=headers, json=body)
    assert response.status_code in {400, 409, 422}, response.text
    await db_session.refresh(hero)
    assert hero.hp_current == hp and hero.class_resources == resources


@pytest.mark.parametrize('after_commit', [False, True])
async def test_commit_failure_and_retry_pay_once(client, db_session, fighter, combat_server_dice, monkeypatch, after_commit):
    hero, _, headers = fighter
    url, body = f'/characters/{hero.id}/second-wind', await command(client, hero, headers)
    combat_server_dice(damage=[4])
    original = AsyncSession.commit
    async def fault(db):
        if after_commit: await original(db)
        raise RuntimeError('second wind commit fault')
    monkeypatch.setattr(AsyncSession, 'commit', fault)
    with pytest.raises(RuntimeError, match='second wind commit fault'):
        await client.post(url, headers=headers, json=body)
    monkeypatch.setattr(AsyncSession, 'commit', original)
    await db_session.refresh(hero)
    assert hero.hp_current == (18 if after_commit else 5)
    done = await client.post(url, headers=headers, json=body)
    assert done.status_code == 200 and done.json()['hp_after'] == 18, done.text
    assert (await client.post(url, headers=headers, json=body)).json() == done.json()
    await db_session.refresh(hero)
    assert hero.hp_current == 18 and hero.class_resources['second_wind_used']


async def test_previous_controller_cannot_use_or_replay(client, db_session, fighter, combat_server_dice):
    hero, session, headers = fighter
    body = await command(client, hero, headers)
    url = f'/characters/{hero.id}/second-wind'
    combat_server_dice(damage=[4])
    assert (await client.post(url, headers=headers, json=body)).status_code == 200
    await db_session.refresh(session)
    set_character_control(session, hero, user_id='another-controller')
    await db_session.commit()
    assert (await client.post(url, headers=headers, json=body)).status_code == 403
    assert (await client.post(url, headers=headers, json={**body, 'request_id': 'new'})).status_code == 403


@pytest.mark.parametrize('exhaustion', [0, 4])
async def test_healing_caps_at_current_effective_maximum(client, db_session, fighter, combat_server_dice, exhaustion):
    from services.dnd_rules import get_effective_hp_max
    hero, _, headers = fighter
    hero.condition_durations = {'exhaustion_level': exhaustion}
    expected_max = get_effective_hp_max(hero)
    hero.hp_current = expected_max - 2
    await db_session.commit()
    combat_server_dice(damage=[10])
    response = await client.post(f'/characters/{hero.id}/second-wind', headers=headers,
        json=await command(client, hero, headers))
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['hp_after'] == result['hp_max'] == expected_max
    assert result['hp_after'] - result['hp_before'] == 2
    assert result['dice_roll']['total'] == 19


async def test_guest_controller_uses_own_ability_and_host_cannot_replay(client, db_session, fighter, combat_server_dice):
    from datetime import datetime
    from models import SessionMember, User
    hero, session, host_headers = fighter
    host_id = session.user_id
    guest = User(id=str(uuid4()), username='second-wind-guest', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, host_id
    set_character_control(session, hero, user_id=guest.id)
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=host_id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=hero.id,
            role='player', last_seen_at=datetime.utcnow()),
    ])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    body = await command(client, hero, guest_headers)
    url = f'/characters/{hero.id}/second-wind'
    combat_server_dice(damage=[4])
    assert (await client.post(url, headers=host_headers, json=body)).status_code == 403
    used = await client.post(url, headers=guest_headers, json=body)
    assert used.status_code == 200 and used.json()['hp_after'] == 18, used.text
    assert (await client.post(url, headers=host_headers, json=body)).status_code == 403
    assert (await client.post(url, headers=guest_headers, json=body)).json() == used.json()
