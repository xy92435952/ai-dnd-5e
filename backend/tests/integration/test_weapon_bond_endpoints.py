import asyncio
from uuid import uuid4

import pytest

from api.auth import create_token
from models import CombatState, SessionMember
from schemas.gameplay import WorldEvent
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state

pytestmark = pytest.mark.integration


@pytest.fixture
async def bond_character(db_session, sample_character, sample_session, sample_user):
    hero, session = sample_character, sample_session
    hero.level, hero.subclass, hero.session_id = 3, 'Eldritch Knight', session.id
    hero.derived = calc_derived('Fighter', 3, hero.ability_scores, hero.subclass)
    hero.equipment = {'weapons': [{'name': 'Dagger', 'type': 'melee', 'properties': ['finesse', 'light', 'thrown'],
        'damage': '1d4', 'range': '20/60', 'quantity': 3, 'equipped': False}], 'gold': 0}
    hero.class_resources = {}
    await db_session.commit()
    return hero, session, {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}


async def request_body(client, hero, headers, **params):
    snapshot = await client.get(f'/characters/{hero.id}', headers=headers)
    assert snapshot.status_code == 200, snapshot.text
    return {**snapshot.json()['command_context'], **params, 'request_id': str(uuid4())}


@pytest.mark.parametrize('multiplayer', [False, True])
async def test_ritual_concurrent_replay_advances_one_hour_and_long_rest_keeps_binding(client, db_session,
        bond_character, sample_user, multiplayer):
    hero, session, headers = bond_character
    if multiplayer:
        session.is_multiplayer, session.host_user_id = True, sample_user.id
        db_session.add(SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role='host'))
        await db_session.commit()
    body = await request_body(client, hero, headers, item_name='Dagger')
    url = f'/characters/{hero.id}/weapon-bond'
    first, retry = await asyncio.gather(*(client.post(url, headers=headers, json=body) for _ in range(2)))
    assert first.status_code == retry.status_code == 200, (first.text, retry.text)
    assert first.json() == retry.json()
    uid = first.json()['weapon_id']
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert read_gameplay_state(session).world.clock.elapsed_minutes == 60
    assert hero.equipment['weapons'][0]['instance_id'] == uid
    assert [w['quantity'] for w in hero.equipment['weapons']] == [1, 2]
    rest = await client.post(f'/game/sessions/{session.id}/rest', headers=headers, json={'request_id': str(uuid4())})
    assert rest.status_code == 200, rest.text
    await db_session.refresh(hero)
    assert hero.class_resources['weapon_bonds'][0]['weapon_id'] == uid
    assert (await client.post(url, headers=headers, json=body)).json() == first.json()


@pytest.mark.parametrize('mode', ['ritual', 'during_rest'])
@pytest.mark.parametrize('interrupted', [False, True])
async def test_ritual_world_time_and_rest_completion(client, db_session, bond_character, mode, interrupted):
    hero, session, headers = bond_character
    if interrupted:
        state = read_gameplay_state(session)
        state.world.events['interrupt'] = WorldEvent(id='interrupt', due_minute=30,
            description='A patrol arrives.', interrupts_rest=True)
        write_gameplay_state(session, state)
        await db_session.commit()
    body = await request_body(client, hero, headers, item_name='Dagger', mode=mode)
    response = await client.post(f'/characters/{hero.id}/weapon-bond', headers=headers, json=body)
    assert response.status_code == 200, response.text
    if mode == 'during_rest':
        await db_session.refresh(session)
        assert read_gameplay_state(session).world.clock.elapsed_minutes == 0
        response = await client.post(f'/game/sessions/{session.id}/rest?rest_type=short', headers=headers,
            json={'request_id': str(uuid4())})
        assert response.status_code == 200, response.text
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert bool(hero.class_resources.get('weapon_bonds')) == (not interrupted)
    assert 'pending_weapon_bond' not in hero.class_resources
    assert read_gameplay_state(session).world.clock.elapsed_minutes == (30 if interrupted else 60)


@pytest.mark.parametrize('multiplayer', [False, True])
@pytest.mark.parametrize('plane', ['material', 'astral'])
async def test_thrown_weapon_recall_is_bonus_action_and_never_duplicates(client, db_session, bond_character,
        sample_user, combat_server_dice, multiplayer, plane):
    hero, session, headers = bond_character
    body = await request_body(client, hero, headers, item_name='Dagger')
    bound = await client.post(f'/characters/{hero.id}/weapon-bond', headers=headers, json=body)
    assert bound.status_code == 200, bound.text
    uid = bound.json()['weapon_id']
    await db_session.refresh(hero)
    await db_session.refresh(session)
    # Equip the physical bonded dagger, with an ordinary stack still in the bag.
    equipment = dict(hero.equipment)
    equipment['shield'] = {'name': 'Shield', 'equipped': True}
    equipment['weapons'] = [{**w, 'equipped': w.get('instance_id') == uid} for w in equipment['weapons']]
    hero.equipment = equipment
    session.combat_active = True
    session.game_state = {**session.game_state, 'current_plane': plane, 'enemies': [{'id': 'target', 'name': 'Target',
        'hp_current': 100, 'derived': {'hp_max': 100, 'ac': 10}, 'conditions': []}]}
    if multiplayer:
        session.is_multiplayer, session.host_user_id = True, sample_user.id
        db_session.add(SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role='host'))
    combat = CombatState(session_id=session.id, round_number=1, current_turn_index=0,
        turn_order=[{'character_id': hero.id, 'is_player': True}, {'character_id': 'target', 'is_enemy': True}],
        turn_states={}, entity_positions={hero.id: {'x': 5, 'y': 5}, 'target': {'x': 8, 'y': 5}}, grid_data={})
    db_session.add(combat)
    await db_session.commit()
    combat_server_dice(d20=[12], damage=[2])
    base = {'combat_id': combat.id, 'entity_id': hero.id, 'expected_turn_token': f'1:0:{hero.id}'}
    url = f'/game/combat/{session.id}'
    rolled = await client.post(url + '/attack-roll', headers=headers, json={**base, 'request_id': str(uuid4()),
        'target_id': 'target', 'action_type': 'ranged', 'weapon_name': 'Dagger'})
    assert rolled.status_code == 200, rolled.text
    damage = await client.post(url + '/damage-roll', headers=headers, json={'pending_attack_id': rolled.json()['pending_attack_id']})
    assert damage.status_code == 200, damage.text
    recall = {**base, 'request_id': str(uuid4()), 'feature_name': 'weapon_recall', 'weapon_id': uid}
    first, repeat = await asyncio.gather(*(client.post(url + '/class-feature', headers=headers, json=recall) for _ in range(2)))
    assert first.status_code == repeat.status_code == 200, (first.text, repeat.text)
    assert first.json() == repeat.json()
    assert first.json()['turn_state']['bonus_action_used'] and first.json()['turn_state']['action_used']
    snapshot = (await client.get(f'/characters/{hero.id}', headers=headers)).json()
    items = snapshot['equipment']['weapons']
    assert sum(w.get('quantity', 1) for w in items) == 3
    assert sum(w.get('instance_id') == uid for w in items) == 1
    await db_session.refresh(session)
    pool = session.game_state['thrown_weapon_recovery_pool']['items']
    assert pool[0]['status'] == 'recalled'
    assert pool[0]['plane'] == plane


async def test_sold_weapon_recall_returns_same_instance_from_merchant(client, db_session, bond_character):
    hero, session, headers = bond_character
    body = await request_body(client, hero, headers, item_name='Dagger')
    bound = await client.post(f'/characters/{hero.id}/weapon-bond', headers=headers, json=body)
    assert bound.status_code == 200, bound.text
    uid = bound.json()['weapon_id']
    sale = await request_body(client, hero, headers, item_name='Dagger', item_category='weapon', item_index=0)
    sold = await client.post(f'/characters/{hero.id}/shop/sell', headers=headers, json=sale)
    assert sold.status_code == 200, sold.text
    await db_session.refresh(hero)
    assert all(w.get('instance_id') != uid for w in hero.equipment['weapons'])
    command = await request_body(client, hero, headers, weapon_id=uid)
    response = await client.post(f'/characters/{hero.id}/recall-weapon', headers=headers, json=command)
    assert response.status_code == 200, response.text
    assert response.json()['equipment']['weapons'][-1]['instance_id'] == uid
    assert sum(w.get('quantity', 1) for w in response.json()['equipment']['weapons']) == 3
    retry = await client.post(f'/characters/{hero.id}/recall-weapon', headers=headers, json=command)
    assert response.json() == retry.json()
    await db_session.refresh(session)
    assert session.game_state['world_weapon_locations'][0]['status'] == 'recalled'
