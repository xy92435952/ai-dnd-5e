"""Arcane Charge pays its teleport once, then persists a destination save choice."""
import asyncio
from copy import deepcopy
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest

from services.combat_turn_state_service import DEFAULT_TURN_STATE
from services.dnd_rules import calc_derived
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_indomitable_hazards import choice

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('handoff', [False, True])
async def test_charge_save_is_private_and_follows_current_controller(client, db_session, charge_battle,
        combat_server_dice, monkeypatch, handoff):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, hero, combat, host, url, body = charge_battle
    host_id = hero.user_id
    guest = User(id=str(uuid4()), username='charge-hazard-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, host_id
    hero.user_id, hero.is_player = guest.id, True
    set_character_control(session, hero, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=host_id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=hero.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[host_id, guest.id]))
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url + '/class-feature', headers=guest_headers, json=body)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all('continuation' not in str(data) for _, data in events)
    assert all('pending_indomitable' not in str(data) for uid, data in events if uid == host_id)
    assert 'pending_indomitable' not in str((await client.get(url, headers=host)).json())
    prompt = (await client.get(url, headers=guest_headers)).json()['turn_states'][hero.id]['pending_indomitable']
    request = choice(hero, combat, prompt)
    for endpoint, command in [('/reaction', request), ('/class-feature', body)]:
        assert (await client.post(url + endpoint, headers=host, json=command)).status_code == 403
    if handoff:
        await db_session.refresh(session)
        set_character_control(session, hero, user_id=host_id)
        await db_session.commit()
        for endpoint, command in [('/reaction', request), ('/class-feature', body)]:
            assert (await client.post(url + endpoint, headers=guest_headers, json=command)).status_code == 403
    headers = host if handoff else guest_headers
    combat_server_dice(d20=[18], damage=[1])
    done = await client.post(url + '/reaction', headers=headers, json=request)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    replay = await client.post(url + '/class-feature', headers=headers, json=body)
    assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
    await db_session.refresh(hero)
    assert hero.hp_current == 58 and hero.class_resources['indomitable_remaining'] == 1


@pytest.fixture
async def charge_battle(client, db_session, fighter_battle, monkeypatch):
    session, hero, combat, headers = fighter_battle
    hero.level, hero.subclass, hero.hp_current = 15, 'Eldritch Knight', 60
    hero.derived = calc_derived('Fighter', 15, hero.ability_scores, hero.subclass)
    hero.class_resources = {'action_surge_remaining': 1, 'indomitable_remaining': 2}
    hero.conditions = ['grappled']
    hero.condition_durations = {'grappled': {'source_id': 'target'}}
    combat.turn_states = {hero.id: {**DEFAULT_TURN_STATE, 'movement_used': 3, 'bonus_action_used': True}}
    combat.grid_data = {'7_5': {'type': 'hazard', 'damage_dice': '10d6', 'damage_type': 'fire'},
        '8_5': {'type': 'hazard', 'label': 'Fire jet', 'damage_dice': '1d6', 'damage_type': 'fire',
            'save_dc': 12, 'save_ability': 'dex', 'half_on_save': True}}
    await db_session.commit()
    monkeypatch.setattr('api.combat.class_features.narrate_action', AsyncMock(return_value=None))
    url = f'/game/combat/{session.id}'
    base = {'combat_id': combat.id, 'entity_id': hero.id, 'expected_turn_token': f'1:0:{hero.id}'}
    surge = await client.post(url + '/class-feature', headers=headers,
        json={**base, 'request_id': str(uuid4()), 'feature_name': 'action_surge'})
    assert surge.status_code == 200, surge.text
    for item in (session, hero, combat): await db_session.refresh(item)
    command = {**base, 'feature_name': 'arcane_charge', 'destination': '8_5', 'request_id': str(uuid4())}
    return session, hero, combat, headers, url, command


@pytest.mark.parametrize('kind,reroll,damage,remaining', [
    ('indomitable', 18, 2, 1), ('indomitable', 1, 5, 1), ('decline', 18, 5, 2)])
@pytest.mark.parametrize('legacy', [False, True])
async def test_charge_then_save_does_not_repeat_teleport_or_costs(client, db_session, charge_battle,
        combat_server_dice, kind, reroll, damage, remaining, legacy):
    _, hero, combat, headers, url, body = charge_battle
    if legacy: body.pop('request_id')
    before = deepcopy(combat.turn_states[hero.id])
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url + '/class-feature', headers=headers, json=body)
    assert first.status_code == 200, first.text
    waiting = first.json()
    assert waiting['pending_save'] and waiting['special_action']['hazard_result'] is None
    assert 'continuation' not in str(waiting)
    assert 'pending_indomitable' not in str(waiting['dice_result'])
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    assert hero.hp_current == 60 and 'grappled' not in hero.conditions
    assert combat.entity_positions[hero.id] == {'x': 8, 'y': 5}
    assert combat.turn_states[hero.id]['arcane_charge_used']
    assert hero.class_resources['action_surge_remaining'] == 0
    for key in ('movement_used', 'bonus_action_used', 'reaction_used', 'additional_actions_remaining', 'attacks_made'):
        assert combat.turn_states[hero.id][key] == before[key]
    if not legacy:
        assert (await client.post(url + '/class-feature', headers=headers, json=body)).json() == waiting
    blocked = await client.post(url + '/class-feature', headers=headers, json={**body, 'request_id': str(uuid4())})
    assert blocked.status_code == 409, blocked.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][hero.id]['pending_indomitable']
    combat_server_dice(d20=[reroll], damage=[1])
    request = choice(hero, combat, prompt, kind)
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=request) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json() and not a.json()['pending_save']
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == 60 - damage and hero.class_resources['indomitable_remaining'] == remaining
    assert hero.class_resources['action_surge_remaining'] == 0
    assert combat.entity_positions[hero.id] == {'x': 8, 'y': 5}
    assert not combat.turn_states[hero.id]['reaction_used']
    if not legacy:
        replay = await client.post(url + '/class-feature', headers=headers, json=body)
        assert replay.status_code == 200, replay.text
        assert not replay.json()['pending_save'] and replay.json()['reaction_prompt'] is None
        assert replay.json()['special_action']['hazard_result']['rolled_damage'] == 5
        assert replay.json()['actor_state']['hp_current'] == 60 - damage
        assert 'pending_indomitable' not in str(replay.json())


@pytest.mark.parametrize('stage', ['teleport', 'save'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_charge_hazard_commit_fault_recovers_original_operation(client, db_session, charge_battle,
        combat_server_dice, monkeypatch, stage, after_commit):
    from api.combat import class_features
    from services import arcane_charge_hazard_service
    _, hero, combat, headers, url, body = charge_battle
    combat_server_dice(d20=[1], damage=[5])
    module, endpoint = class_features, '/class-feature'
    if stage == 'save':
        first = await client.post(url + endpoint, headers=headers, json=body)
        assert first.status_code == 200, first.text
        body = choice(hero, combat, first.json()['reaction_prompt'])
        module, endpoint = arcane_charge_hazard_service, '/reaction'
        combat_server_dice(d20=[18], damage=[1])
    commit = module.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit: await commit(db, session, **kwargs)
        raise RuntimeError('arcane hazard commit fault')
    monkeypatch.setattr(module, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='arcane hazard commit fault'):
        await client.post(url + endpoint, headers=headers, json=body)
    monkeypatch.setattr(module, 'commit_revisioned', commit)
    result = await client.post(url + endpoint, headers=headers, json=body)
    assert result.status_code == 200, result.text
    if stage == 'teleport':
        combat_server_dice(d20=[18], damage=[1])
        result = await client.post(url + '/reaction', headers=headers,
            json=choice(hero, combat, result.json()['reaction_prompt']))
        assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == 58 and hero.class_resources['indomitable_remaining'] == 1
    assert hero.class_resources['action_surge_remaining'] == 0
    assert combat.entity_positions[hero.id] == {'x': 8, 'y': 5}


@pytest.mark.parametrize('mode', ['displaced', 'resource_lost', 'down', 'success', 'no_resource'])
async def test_charge_hazard_boundaries(client, db_session, charge_battle, combat_server_dice, mode):
    session, hero, combat, headers, url, body = charge_battle
    if mode == 'down': hero.hp_current = 4
    if mode == 'no_resource': hero.class_resources = {**hero.class_resources, 'indomitable_remaining': 0}
    await db_session.commit()
    combat_server_dice(d20=[18] if mode == 'success' else [1], damage=[5])
    first = await client.post(url + '/class-feature', headers=headers, json=body)
    assert first.status_code == 200, first.text
    if mode in {'success', 'no_resource'}:
        assert not first.json()['pending_save']
        await db_session.refresh(hero)
        assert hero.hp_current == (58 if mode == 'success' else 55)
        return
    assert first.json()['pending_save']
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    if mode == 'displaced': combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 9, 'y': 5}}
    if mode == 'resource_lost': hero.class_resources = {**hero.class_resources, 'indomitable_remaining': 0}
    await db_session.commit()
    request = choice(hero, combat, first.json()['reaction_prompt'], 'decline' if mode == 'down' else 'indomitable')
    result = await client.post(url + '/reaction', headers=headers, json=request)
    if mode == 'displaced':
        assert result.status_code == 409, result.text
        await db_session.refresh(hero)
        assert hero.hp_current == 60 and hero.class_resources['indomitable_remaining'] == 2
        return
    if mode == 'resource_lost':
        assert result.status_code == 400, result.text
        result = await client.post(url + '/reaction', headers=headers, json={**request, 'reaction_type': 'decline'})
    assert result.status_code == 200 and not result.json()['pending_save'], result.text
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.hp_current == (0 if mode == 'down' else 55)
    assert session.combat_active
