"""Ground-item infrastructure: database persistence and the existing recall HTTP command.

Drop/pickup are internal operations here, not advertised as a released UI flow.
"""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from api.auth import create_token
from models import CombatState, SessionMember
from services.combat_held_item_service import GROUND_ITEMS, drop_held_item, pickup_ground_item, prepare_held_items
from services.dnd_rules import calc_derived

pytestmark = pytest.mark.integration


@pytest.fixture
async def ground_weapon(db_session, sample_session, sample_character, sample_user):
    hero, session = sample_character, sample_session
    hero.level, hero.subclass = 3, 'Eldritch Knight'
    hero.derived = calc_derived('Fighter', 3, hero.ability_scores, hero.subclass)
    hero.equipment = {'weapons': [{'name': 'Dagger', 'equipped': True, 'quantity': 3}], 'gear': []}
    uid = prepare_held_items(hero)[0]['item']['instance_id']
    hero.class_resources = {'weapon_bonds': [{'weapon_id': uid, 'name': 'Dagger'}]}
    session.combat_active = True
    battle = CombatState(session_id=session.id, current_turn_index=0, round_number=1,
        turn_order=[{'character_id': hero.id, 'is_player': True}], turn_states={},
        entity_positions={hero.id: {'x': 1, 'y': 1}}, grid_data={})
    db_session.add(battle)
    await db_session.flush()
    ground = drop_held_item(session=session, combat=battle, entity=hero, item_id=uid, source='voluntary')
    await db_session.commit()
    auth = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    return hero, session, battle, ground, auth


async def test_drop_and_pickup_survive_reload_and_rollback_as_one_transaction(db_session, ground_weapon):
    hero, session, battle, ground, _ = ground_weapon
    for entity in (hero, session, battle): await db_session.refresh(entity)
    assert sum(w.get('quantity', 1) for w in hero.equipment['weapons']) == 2
    assert session.game_state[GROUND_ITEMS][0]['item']['instance_id'] == ground['item_id']
    pickup_ground_item(session=session, combat=battle, entity=hero, ground_item_id=ground['ground_item_id'])
    await db_session.flush()
    await db_session.rollback()
    for entity in (hero, session, battle): await db_session.refresh(entity)
    assert session.game_state[GROUND_ITEMS][0]['status'] == 'available'
    assert sum(w.get('quantity', 1) for w in hero.equipment['weapons']) == 2
    assert not battle.turn_states.get(hero.id, {}).get('object_interaction_used')
    pickup_ground_item(session=session, combat=battle, entity=hero, ground_item_id=ground['ground_item_id'])
    await db_session.commit()
    for entity in (hero, session, battle): await db_session.refresh(entity)
    assert session.game_state[GROUND_ITEMS][0]['status'] == 'picked_up'
    assert hero.equipment['weapons'][-1]['instance_id'] == ground['item_id']
    assert battle.turn_states[hero.id]['object_interaction_used']


@pytest.mark.parametrize('multiplayer', [False, True])
async def test_ground_recall_http_concurrent_replay_and_after_battle(client, db_session, ground_weapon, sample_user, multiplayer):
    hero, session, battle, ground, auth = ground_weapon
    if multiplayer:
        session.is_multiplayer, session.host_user_id = True, sample_user.id
        db_session.add(SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role='host'))
        await db_session.commit()
    body = {'combat_id': battle.id, 'entity_id': hero.id, 'expected_turn_token': f'1:0:{hero.id}',
        'request_id': str(uuid4()), 'feature_name': 'weapon_recall', 'weapon_id': ground['item_id']}
    url = f'/game/combat/{session.id}/class-feature'
    stale_context = (await client.get(f'/characters/{hero.id}', headers=auth)).json()['command_context']
    responses = await asyncio.gather(*(client.post(url, headers=auth, json=body) for _ in range(2)))
    assert [res.status_code for res in responses] == [200, 200], [res.text for res in responses]
    assert responses[0].json() == responses[1].json()
    for entity in (hero, session, battle): await db_session.refresh(entity)
    assert session.game_state[GROUND_ITEMS][0]['status'] == 'recalled'
    assert sum(w.get('quantity', 1) for w in hero.equipment['weapons']) == 3

    assert sum(w.get('instance_id') == ground['item_id'] for w in hero.equipment['weapons']) == 1
    assert battle.turn_states[hero.id]['bonus_action_used']
    assert session.session_revision == session.combat_revision == 1
    # A sheet command prepared before recall must not operate on a changed item list.
    stale = await client.post(f'/characters/{hero.id}/use-item', headers=auth,
        json={**stale_context, 'request_id': str(uuid4()), 'item_name': 'Healing Potion'})
    assert stale.status_code == 409 and '战役状态已改变' in stale.text
    session.combat_active = False
    await db_session.delete(battle)
    await db_session.commit()
    assert (await client.post(url, headers=auth, json=body)).json() == responses[0].json()


async def held_command(client, hero, auth, **params):
    snapshot = await client.get(f'/characters/{hero.id}', headers=auth)
    assert snapshot.status_code == 200, snapshot.text
    item = snapshot.json()['equipment']['weapons'][0]
    return {**snapshot.json()['command_context'], 'request_id': str(uuid4()),
        'item_name': item['name'], 'item_index': 0, 'item_category': 'weapon',
        'item_snapshot': item, 'held': True, **params}


@pytest.mark.parametrize('multiplayer', [False, True])
async def test_draw_stow_commands_replay_and_bind_cost_to_the_original_intent(client, db_session, ground_weapon, sample_user, multiplayer):
    hero, session, battle, _, auth = ground_weapon
    if multiplayer:
        session.is_multiplayer, session.host_user_id = True, sample_user.id
        db_session.add(SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role='host'))
        await db_session.commit()
    body = await held_command(client, hero, auth)
    url = f'/characters/{hero.id}/held-item'
    first, retry = await asyncio.gather(*(client.post(url, headers=auth, json=body) for _ in range(2)))
    assert first.status_code == retry.status_code == 200, (first.text, retry.text)
    assert first.json() == retry.json() and first.json()['cost'] == 'object_interaction'
    for entity in (hero, session, battle): await db_session.refresh(entity)
    assert len(hero.equipment['weapons']) == 2 and hero.equipment['weapons'][0]['equipped']
    assert sum(w['quantity'] for w in hero.equipment['weapons']) == 2
    assert not battle.turn_states[hero.id]['action_used']
    stow = await held_command(client, hero, auth, held=False)
    rejected = await client.post(url, headers=auth, json=stow)
    assert rejected.status_code == 400 and '明确选择消耗动作' in rejected.text
    stow['allow_action'] = True
    stored = await client.post(url, headers=auth, json=stow)
    assert stored.status_code == 200 and stored.json()['cost'] == 'action', stored.text
    assert stored.json()['item_id'] == first.json()['item_id']
    for entity in (hero, session, battle): await db_session.refresh(entity)
    assert not hero.equipment['weapons'][0]['equipped'] and battle.turn_states[hero.id]['action_used']
    assert session.session_revision == session.combat_revision == 2
    assert (await client.post(url, headers=auth, json=body)).json() == first.json()
    changed = await client.post(url, headers=auth, json={**body, 'held': False})
    assert changed.status_code == 409
    session.combat_active = False
    await db_session.delete(battle)
    await db_session.commit()
    assert (await client.post(url, headers=auth, json=stow)).json() == stored.json()


@pytest.mark.parametrize('cause', ['snapshot', 'index', 'turn', 'pending_attack', 'foreign_user', 'party_guest', 'hands', 'grapple'])
async def test_held_command_rejects_stale_or_unauthorized_intents_without_cost(client, db_session, ground_weapon, cause):
    from models import User
    hero, session, battle, _, auth = ground_weapon
    body = await held_command(client, hero, auth)
    if cause == 'snapshot': body['item_snapshot'] = {**body['item_snapshot'], 'quantity': 100}
    elif cause == 'index': body['item_index'] = 9
    elif cause == 'turn': body['expected_turn_token'] = 'old'
    elif cause == 'pending_attack': battle.turn_states = {hero.id: {'pending_attack': {'hit': True}}}
    elif cause in {'foreign_user', 'party_guest'}:
        guest = User(username='unrelated', password_hash='unused')
        db_session.add(guest)
        await db_session.flush()
        if cause == 'party_guest':
            session.is_multiplayer, session.host_user_id = True, hero.user_id
            db_session.add(SessionMember(session_id=session.id, user_id=guest.id, role='player'))
        auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    elif cause == 'hands':
        hero.equipment = {**hero.equipment, 'gear': [{'name': 'Torch', 'held': True}], 'shield': {'equipped': True}}
    else:
        hero.equipment = {**hero.equipment, 'shield': {'equipped': True}}
        session.game_state = {**session.game_state, 'enemies': [{'id': 'victim',
            'condition_durations': {'grappled': {'source_ids': [hero.id]}}}]}
    await db_session.commit()
    before = deepcopy(hero.equipment)
    result = await client.post(f'/characters/{hero.id}/held-item', headers=auth, json=body)
    assert result.status_code in {400, 403, 409}, result.text
    for entity in (hero, session, battle): await db_session.refresh(entity)
    assert hero.equipment == before and session.session_revision == session.combat_revision == 0
    assert not battle.turn_states.get(hero.id, {}).get('object_interaction_used')


@pytest.mark.parametrize('after_commit', [False, True])
async def test_held_command_commit_fault_keeps_physical_identity_on_retry(client, db_session, ground_weapon, monkeypatch, after_commit):
    hero, session, battle, _, auth = ground_weapon
    body = await held_command(client, hero, auth)
    url = f'/characters/{hero.id}/held-item'
    original = AsyncSession.commit
    fail = True
    async def faulty_commit(db):
        nonlocal fail
        if fail and db.info.get('character_mutation_deferred_commit'):
            fail = False
            if after_commit: await original(db)
            raise RuntimeError('held command commit fault')
        await original(db)
    monkeypatch.setattr(AsyncSession, 'commit', faulty_commit)
    with pytest.raises(RuntimeError, match='held command commit fault'):
        await client.post(url, headers=auth, json=body)
    for entity in (hero, session, battle): await db_session.refresh(entity)
    uid = hero.equipment['weapons'][0].get('instance_id') if after_commit else None
    retried = await client.post(url, headers=auth, json=body)
    assert retried.status_code == 200, retried.text
    if uid: assert retried.json()['item_id'] == uid
    assert (await client.post(url, headers=auth, json=body)).json() == retried.json()
    for entity in (hero, session, battle): await db_session.refresh(entity)
    assert session.session_revision == session.combat_revision == 1
    assert sum(w['quantity'] for w in hero.equipment['weapons']) == 2


@pytest.mark.parametrize('after_commit', [False, True])
async def test_ground_recall_http_commit_failure_preserves_original_request(client, db_session, ground_weapon, monkeypatch, after_commit):
    hero, session, battle, ground, auth = ground_weapon
    body = {'combat_id': battle.id, 'entity_id': hero.id, 'expected_turn_token': f'1:0:{hero.id}',
        'request_id': str(uuid4()), 'feature_name': 'weapon_recall', 'weapon_id': ground['item_id']}
    url = f'/game/combat/{session.id}/class-feature'
    original = AsyncSession.commit
    fail = True

    async def faulty_commit(db):
        nonlocal fail
        if fail:
            fail = False
            if after_commit: await original(db)
            raise RuntimeError('simulated recall commit boundary failure')
        await original(db)

    monkeypatch.setattr(AsyncSession, 'commit', faulty_commit)
    with pytest.raises(RuntimeError, match='commit boundary'):
        await client.post(url, headers=auth, json=body)
    for entity in (hero, session, battle): await db_session.refresh(entity)
    assert session.game_state[GROUND_ITEMS][0]['status'] == ('recalled' if after_commit else 'available')
    assert sum(w.get('quantity', 1) for w in hero.equipment['weapons']) == (3 if after_commit else 2)
    retry = await client.post(url, headers=auth, json=body)
    assert retry.status_code == 200, retry.text
    saved = deepcopy(retry.json())
    assert (await client.post(url, headers=auth, json=body)).json() == saved
    for entity in (hero, session, battle): await db_session.refresh(entity)
    assert session.session_revision == session.combat_revision == 1
    assert session.game_state[GROUND_ITEMS][0]['status'] == 'recalled'
    assert sum(w.get('quantity', 1) for w in hero.equipment['weapons']) == 3
