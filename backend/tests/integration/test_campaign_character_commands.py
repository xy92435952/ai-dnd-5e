import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from models import Character, CombatState
from schemas.gameplay import CharacterController, RestPlan
from services.gameplay_domain import read_gameplay_state, write_gameplay_state

pytestmark = pytest.mark.asyncio


async def headers(client, user):
    res = await client.post('/auth/login', json={'username': user.username, 'password': 'password'})
    return {'Authorization': f"Bearer {res.json()['token']}"}


async def intent(client, char, auth, **payload):
    res = await client.get(f'/characters/{char.id}', headers=auth)
    assert res.status_code == 200, res.text
    return {**res.json()['command_context'], 'request_id': str(uuid4()), **payload}


async def setup_item(db, session, char, *, combat=True):
    char.hp_current = 2
    char.equipment = {'gold': 200, 'gear': [{'name': 'Healing Potion'} for _ in range(2)]}
    session.combat_active = combat
    battle = CombatState(session_id=session.id, current_turn_index=0, round_number=1,
                         turn_order=[{'character_id': char.id, 'is_player': True, 'is_enemy': False}],
                         turn_states={char.id: {'action_used': False, 'attacks_made': 0}},
                         entity_positions={char.id: {'x': 0, 'y': 0}})
    if combat:
        db.add(battle)
    await db.commit()
    return battle


@pytest.mark.parametrize('path,payload', [
    ('gold', {'amount': 1000}), ('ammo', {'weapon_name': 'Longbow', 'change': 100}),
    ('equipment-bulk', {'equipment': {'gold': 9999}}), ('exhaustion', {'change': -6}),
])
async def test_campaign_rejects_manual_resource_edits(client, db_session, sample_session, sample_character, sample_user, path, payload):
    auth = await headers(client, sample_user)
    before = deepcopy(sample_character.equipment)
    res = await client.patch(f'/characters/{sample_character.id}/{path}', headers=auth, json=payload)
    assert res.status_code == 409, res.text
    await db_session.refresh(sample_character)
    await db_session.refresh(sample_session)
    assert sample_character.equipment == before
    assert sample_session.session_revision == 0


async def test_false_combat_flag_consumes_action_and_duplicate_replays_after_battle_deleted(client, db_session, sample_session, sample_character, sample_user):
    battle = await setup_item(db_session, sample_session, sample_character)
    auth = await headers(client, sample_user)
    body = await intent(client, sample_character, auth, item_name='Healing Potion', use_in_combat=False)
    url = f'/characters/{sample_character.id}/use-item'
    responses = await asyncio.gather(*(client.post(url, headers=auth, json=body) for _ in range(2)))
    assert [r.status_code for r in responses] == [200, 200], [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    await db_session.refresh(sample_character)
    await db_session.refresh(battle)
    await db_session.refresh(sample_session)
    assert len(sample_character.equipment['gear']) == 1
    assert battle.turn_states[sample_character.id]['action_used'] is True
    assert sample_session.session_revision == sample_session.combat_revision == 1
    sample_session.combat_active = False
    sample_session.game_state = {**sample_session.game_state, 'last_turn': {'needs_check': {'required': True}}}
    await db_session.delete(battle)
    await db_session.commit()
    replay = await client.post(url, headers=auth, json=body)
    assert replay.json() == responses[0].json()
    changed = await client.post(url, headers=auth, json={**body, 'item_name': 'Rope'})
    assert changed.status_code == 409
    await db_session.refresh(sample_character)
    assert len(sample_character.equipment['gear']) == 1


@pytest.mark.parametrize('pending', ['attack', 'spell', 'smite', 'check', 'rest', 'partial_attack'])
async def test_pending_work_and_partial_attack_block_item_without_consumption(client, db_session, sample_session, sample_character, sample_user, pending):
    battle = await setup_item(db_session, sample_session, sample_character)
    if pending in {'attack', 'spell', 'smite'}:
        battle.turn_states = {sample_character.id: {f'pending_{pending}': {'hit': True, 'used': False}}}
    elif pending == 'partial_attack':
        battle.turn_states = {sample_character.id: {'action_used': False, 'attacks_made': 1, 'attacks_per_action': 2}}
    elif pending == 'check':
        sample_session.game_state = {'last_turn': {'needs_check': {'required': True}}}
    else:
        state = read_gameplay_state(sample_session)
        state.rests.pending = RestPlan(id='rest', rest_type='short', started_at_minute=0,
                                      character_ids=[sample_character.id], required_user_ids=[sample_user.id])
        write_gameplay_state(sample_session, state)
    await db_session.commit()
    auth = await headers(client, sample_user)
    body = await intent(client, sample_character, auth, item_name='Healing Potion')
    res = await client.post(f'/characters/{sample_character.id}/use-item', headers=auth, json=body)
    assert res.status_code == (400 if pending == 'partial_attack' else 409), res.text
    await db_session.refresh(sample_character)
    assert sample_character.hp_current == 2
    assert len(sample_character.equipment['gear']) == 2


async def test_buy_receipt_stale_revision_and_failed_commit_are_atomic(client, db_session, sample_session, sample_character, sample_user, monkeypatch):
    await setup_item(db_session, sample_session, sample_character, combat=False)
    auth = await headers(client, sample_user)
    body = await intent(client, sample_character, auth, item_name='Healing Potion', item_category='gear')
    url = f'/characters/{sample_character.id}/shop/buy'
    original_commit = AsyncSession.commit
    fail = True

    async def failing_commit(db):
        nonlocal fail
        if fail and db.info.get('character_mutation_deferred_commit'):
            fail = False
            raise RuntimeError('simulated commit failure')
        return await original_commit(db)

    monkeypatch.setattr(AsyncSession, 'commit', failing_commit)
    with pytest.raises(RuntimeError, match='simulated commit'):
        await client.post(url, headers=auth, json=body)
    await db_session.refresh(sample_character)
    await db_session.refresh(sample_session)
    assert sample_character.equipment['gold'] == 200
    assert sample_session.session_revision == 0
    first = await client.post(url, headers=auth, json=body)
    assert first.status_code == 200, first.text
    replay = await client.post(url, headers=auth, json=body)
    assert replay.json() == first.json()
    stale = await client.post(url, headers=auth, json={**body, 'request_id': str(uuid4())})
    assert stale.status_code == 409
    await db_session.refresh(sample_character)
    assert sample_character.equipment['gold'] == 150
    assert len(sample_character.equipment['gear']) == 3


async def test_item_rejects_foreign_session_and_stale_turn(client, db_session, sample_session, sample_character, sample_user):
    battle = await setup_item(db_session, sample_session, sample_character)
    auth = await headers(client, sample_user)
    body = await intent(client, sample_character, auth, item_name='Healing Potion')
    url = f'/characters/{sample_character.id}/use-item'
    foreign = await client.post(url, headers=auth, json={**body, 'session_id': 'other-campaign'})
    assert foreign.status_code == 409
    battle.round_number = 2
    await db_session.commit()
    stale = await client.post(url, headers=auth, json=body)
    assert stale.status_code == 409
    await db_session.refresh(sample_character)
    assert len(sample_character.equipment['gear']) == 2


async def test_kit_can_help_another_controller_only_within_touch_range(client, db_session, sample_session, sample_character, sample_user):
    battle = await setup_item(db_session, sample_session, sample_character)
    sample_character.equipment = {'gear': [{'name': "Healer's Kit", 'uses': 10}]}
    target = Character(session_id=sample_session.id, user_id='other-owner', is_player=True,
                       name='Ally', race='Human', char_class='Fighter', level=1, hp_current=0,
                       ability_scores={}, derived={'hp_max': 10}, equipment={},
                       death_saves={'failures': 2, 'successes': 0, 'stable': False})
    db_session.add(target)
    await db_session.flush()
    battle.turn_order = [*battle.turn_order, {'character_id': target.id, 'is_player': True, 'is_enemy': False}]
    battle.entity_positions = {**battle.entity_positions, target.id: {'x': 3, 'y': 0}}
    await db_session.commit()
    auth = await headers(client, sample_user)
    body = await intent(client, sample_character, auth, item_name="Healer's Kit", target_character_id=target.id)
    url = f'/characters/{sample_character.id}/use-item'
    distant = await client.post(url, headers=auth, json=body)
    assert distant.status_code == 400, distant.text
    await db_session.refresh(target)
    assert target.death_saves['stable'] is False
    battle.entity_positions = {**battle.entity_positions, target.id: {'x': 1, 'y': 0}}
    await db_session.commit()
    adjacent = await client.post(url, headers=auth, json=body)
    assert adjacent.status_code == 200, adjacent.text
    await db_session.refresh(target)
    assert target.death_saves['stable'] is True
    await db_session.refresh(sample_character)
    assert sample_character.equipment['gear'][0]['uses'] == 9


async def test_committed_buy_survives_lost_response_and_requires_current_controller(client, db_session, sample_session, sample_character, sample_user, monkeypatch):
    await setup_item(db_session, sample_session, sample_character, combat=False)
    auth = await headers(client, sample_user)
    body = await intent(client, sample_character, auth, item_name='Healing Potion', item_category='gear')
    url = f'/characters/{sample_character.id}/shop/buy'
    original = AsyncSession.commit
    lose_response = True

    async def commit_then_lose(db):
        nonlocal lose_response
        await original(db)
        if lose_response and db.info.get('character_mutation_deferred_commit'):
            lose_response = False
            raise RuntimeError('lost response after commit')

    monkeypatch.setattr(AsyncSession, 'commit', commit_then_lose)
    with pytest.raises(RuntimeError, match='lost response'):
        await client.post(url, headers=auth, json=body)
    await db_session.refresh(sample_session)
    state = read_gameplay_state(sample_session)
    state.controllers[sample_character.id] = CharacterController(kind='human', user_id='new-controller')
    write_gameplay_state(sample_session, state)
    await db_session.commit()
    forbidden = await client.post(url, headers=auth, json=body)
    assert forbidden.status_code == 403
    state.controllers[sample_character.id] = CharacterController(kind='human', user_id=sample_user.id)
    write_gameplay_state(sample_session, state)
    await db_session.commit()
    replay = await client.post(url, headers=auth, json=body)
    assert replay.status_code == 200, replay.text
    await db_session.refresh(sample_character)
    await db_session.refresh(sample_session)
    assert sample_character.equipment['gold'] == 150
    assert len(sample_character.equipment['gear']) == 3
    assert sample_session.session_revision == 1


async def test_transfer_replay_moves_exactly_one_item_and_updates_both_sheets(client, db_session, sample_session, sample_character, sample_user):
    await setup_item(db_session, sample_session, sample_character, combat=False)
    target = Character(session_id=sample_session.id, is_player=False, name='Ally', race='Human',
                       char_class='Fighter', level=1, hp_current=10, ability_scores={},
                       derived={'hp_max': 10}, equipment={'gear': []})
    db_session.add(target)
    await db_session.commit()
    auth = await headers(client, sample_user)
    body = await intent(client, sample_character, auth, target_character_id=target.id,
                        item_name='Healing Potion', item_category='gear', item_index=0)
    url = f'/characters/{sample_character.id}/transfer-item'
    first = await client.post(url, headers=auth, json=body)
    assert first.status_code == 200, first.text
    replay = await client.post(url, headers=auth, json=body)
    assert replay.json() == first.json()
    await db_session.refresh(sample_character)
    await db_session.refresh(target)
    await db_session.refresh(sample_session)
    assert len(sample_character.equipment['gear']) == len(target.equipment['gear']) == 1
    assert sample_session.session_revision == 1
