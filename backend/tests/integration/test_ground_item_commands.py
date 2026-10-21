"""Authorized pickup uses the same physical item and persisted command receipt."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from api.auth import create_token
from models import SessionMember, User
from tests.integration.test_held_item_persistence import ground_weapon  # noqa: F401

pytestmark = pytest.mark.integration


def pickup_body(hero, session, combat, ground):
    return {'request_id': str(uuid4()), 'expected_session_revision': session.session_revision,
        'combat_id': combat.id, 'expected_turn_token': f'1:0:{hero.id}', 'ground_item_id': ground['ground_item_id']}


@pytest.mark.parametrize('multiplayer', [False, True])
async def test_pickup_replays_after_concurrency_and_battle_end(client, db_session, ground_weapon, sample_user, multiplayer):
    hero, session, combat, ground, auth = ground_weapon
    if multiplayer:
        session.is_multiplayer, session.host_user_id = True, sample_user.id
        db_session.add(SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role='host'))
        await db_session.commit()
    body = pickup_body(hero, session, combat, ground)
    url = f'/characters/{hero.id}/ground-item'
    responses = await asyncio.gather(*(client.post(url, headers=auth, json=body) for _ in range(2)))
    assert all(response.status_code == 200 for response in responses), [response.text for response in responses]
    assert responses[0].json() == responses[1].json()
    assert responses[0].json()['item_id'] == ground['item_id']
    for row in (hero, session, combat): await db_session.refresh(row)
    assert session.session_revision == session.combat_revision == 1
    assert combat.turn_states[hero.id]['object_interaction_used']
    assert not combat.turn_states[hero.id]['action_used']
    assert sum(item.get('quantity', 1) for item in hero.equipment['weapons']) == 3
    assert sum(item.get('instance_id') == ground['item_id'] for item in hero.equipment['weapons']) == 1
    assert session.game_state['ground_items'][0]['status'] == 'picked_up'
    assert (await client.post(url, headers=auth, json={**body, 'request_id': str(uuid4())})).status_code == 409
    session.combat_active = False
    await db_session.delete(combat)
    await db_session.commit()
    assert (await client.post(url, headers=auth, json=body)).json() == responses[0].json()


@pytest.mark.parametrize('cause', ['distance', 'wall', 'plane', 'blinded', 'hands', 'spent', 'partial', 'foreign', 'guest', 'turn', 'pending', 'past_battle'])
async def test_pickup_rejects_invalid_intent_without_resource_or_item_changes(client, db_session, ground_weapon, cause):
    hero, session, combat, ground, auth = ground_weapon
    body = pickup_body(hero, session, combat, ground)
    state = deepcopy(session.game_state)
    if cause == 'distance': state['ground_items'][0]['position'] = {'x': 5, 'y': 1}
    elif cause == 'wall':
        state['ground_items'][0]['position'] = {'x': 3, 'y': 1}
        combat.grid_data = {'2_1': 'wall'}
    elif cause == 'plane': state['ground_items'][0]['plane'] = 'astral'
    elif cause == 'blinded': hero.conditions = ['blinded']
    elif cause == 'hands': hero.equipment = {**hero.equipment, 'gear': [{'name': 'Torch', 'held': True}, {'name': 'Rope', 'held': True}]}
    elif cause in {'spent', 'partial'}:
        combat.turn_states = {hero.id: {'object_interaction_used': True, 'action_used': cause == 'spent', 'attacks_made': int(cause == 'partial')}}
        body['allow_action'] = True
    elif cause in {'foreign', 'guest'}:
        visitor = User(id=str(uuid4()), username=f'pickup-{cause}', password_hash='unused')
        db_session.add(visitor)
        if cause == 'guest':
            session.is_multiplayer, session.host_user_id = True, hero.user_id
            db_session.add(SessionMember(session_id=session.id, user_id=visitor.id, role='player'))
        auth = {'Authorization': f'Bearer {create_token(visitor.id, visitor.username)}'}
    elif cause == 'turn': body['expected_turn_token'] = 'old'
    elif cause == 'pending': combat.turn_states = {hero.id: {'pending_attack': {'hit': True}}}
    else: session.combat_active = False
    session.game_state = state
    await db_session.commit()
    equipment, turns = deepcopy(hero.equipment), deepcopy(combat.turn_states)
    response = await client.post(f'/characters/{hero.id}/ground-item', headers=auth, json=body)
    assert response.status_code in {400, 403, 409}, response.text
    for row in (hero, session, combat): await db_session.refresh(row)
    assert hero.equipment == equipment and combat.turn_states == turns
    assert session.game_state == state and session.session_revision == session.combat_revision == 0
    if cause in {'wall', 'plane', 'blinded'}:
        snapshot = (await client.get(f'/game/combat/{session.id}', headers=auth)).json()
        assert snapshot['ground_items'] == []


@pytest.mark.parametrize('after_commit', [False, True])
async def test_pickup_commit_fault_and_original_retry_do_not_duplicate_items(client, db_session, ground_weapon, monkeypatch, after_commit):
    hero, session, combat, ground, auth = ground_weapon
    body = pickup_body(hero, session, combat, ground)
    url = f'/characters/{hero.id}/ground-item'
    original = AsyncSession.commit
    fail = True
    async def fault(db):
        nonlocal fail
        if fail and db.info.get('character_mutation_deferred_commit'):
            fail = False
            if after_commit: await original(db)
            raise RuntimeError('pickup fault')
        return await original(db)
    monkeypatch.setattr(AsyncSession, 'commit', fault)
    with pytest.raises(RuntimeError, match='pickup fault'):
        await client.post(url, headers=auth, json=body)
    await db_session.refresh(session)
    assert session.game_state['ground_items'][0]['status'] == ('picked_up' if after_commit else 'available')
    response = await client.post(url, headers=auth, json=body)
    assert response.status_code == 200 and response.json()['item_id'] == ground['item_id'], response.text
    for row in (hero, session, combat): await db_session.refresh(row)
    assert session.session_revision == session.combat_revision == 1
    assert sum(item.get('instance_id') == ground['item_id'] for item in hero.equipment['weapons']) == 1
