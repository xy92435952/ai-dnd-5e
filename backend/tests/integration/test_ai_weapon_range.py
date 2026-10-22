from copy import deepcopy
import pytest

from tests.integration.test_ai_battle_master import setup_ai, maneuver_battle, trip_battle, battle  # noqa: F401

pytestmark = pytest.mark.integration


async def arm(db, fixture, monkeypatch, *, weapon='Dagger', distance=5, quantity=1, mobile=False, sharpshooter=False):
    session, combat, hero, actor, _, _, _ = fixture
    url, body, decision = await setup_ai(db, fixture, monkeypatch, None)
    actor.equipment = {'weapons': [{'name': weapon, 'equipped': True, 'quantity': quantity, 'ammo': 3}]}
    actor.conditions = [] if mobile else ['grappled']
    actor.feats = ['Sharpshooter'] if sharpshooter else []
    combat.entity_positions = {hero.id: {'x': 19, 'y': 11}, actor.id: {'x': 0, 'y': 5},
        'target': {'x': distance, 'y': 5}}
    await db.commit()
    return url, body, decision


@pytest.mark.parametrize('weapon,distance,quantity,damage,penalty', [
    ('Dagger', 1, 1, 12, False), ('Dagger', 4, 1, 6, False), ('Dagger', 5, 1, 6, True),
    ('Dagger', 12, 1, 6, True), ('Dagger', 13, 1, 0, False),
    ('Javelin', 6, 2, 6, False), ('Javelin', 13, 1, 6, True), ('Javelin', 25, 1, 0, False),
    ('Shortbow', 18, 1, 10, True), ('Longbow', 18, 1, 10, False)])
async def test_ai_uses_actual_weapon_mode_range_and_resources(client, db_session, maneuver_battle,
        monkeypatch, combat_server_dice, weapon, distance, quantity, damage, penalty):
    session, combat, _, actor, headers, _, _ = maneuver_battle
    url, body, decision = await arm(db_session, maneuver_battle, monkeypatch,
        weapon=weapon, distance=distance, quantity=quantity)
    combat_server_dice(d20=[15], damage=[3])
    response = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['damage'] == damage, {key: result.get(key) for key in ('damage', 'narration', 'attack_result')}
    if damage:
        assert bool(result['attack_result'].get('disadvantage')) is penalty
    await db_session.refresh(actor)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['hp_current'] == 100 - damage
    if weapon.endswith('bow'):
        assert actor.equipment['weapons'][0]['ammo'] == 1
    elif damage and distance > 1:
        if quantity > 1:
            assert actor.equipment['weapons'][0]['quantity'] == quantity - 1
            assert not actor.equipment['weapons'][0]['equipped']
        else:
            assert not actor.equipment['weapons']
    else:
        assert actor.equipment['weapons'][0]['quantity'] == quantity
    assert combat.entity_positions[actor.id] == {'x': 0, 'y': 5}
    assert (await client.post(url + '/ai-turn', headers=headers, json=body)).status_code == 409
    assert decision.await_count == 1


async def test_sharpshooter_removes_long_range_disadvantage_without_extending_maximum(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice):
    _, _, _, actor, headers, _, _ = maneuver_battle
    url, body, _ = await arm(db_session, maneuver_battle, monkeypatch, sharpshooter=True)
    combat_server_dice(d20=[15, 1], damage=[3])
    result = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert result.status_code == 200, result.text
    roll = result.json()['attack_result']
    assert roll['d20'] == 15 and not roll['disadvantage']
    assert roll['weapon_range'] == {'normal': 20, 'long': 60, 'distance': 25, 'disadvantage': False}
    await db_session.refresh(actor)
    assert not actor.equipment['weapons']


async def test_ai_can_approach_then_throw_using_remaining_distance(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice):
    _, combat, _, actor, headers, _, _ = maneuver_battle
    url, body, _ = await arm(db_session, maneuver_battle, monkeypatch, distance=15, mobile=True)
    combat_server_dice(d20=[15], damage=[3])
    result = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert result.status_code == 200 and result.json()['damage'] == 6, result.text
    await db_session.refresh(combat)
    await db_session.refresh(actor)
    assert combat.entity_positions[actor.id] == {'x': 6, 'y': 5}
    assert not actor.equipment['weapons']


@pytest.mark.parametrize('after_commit', [False, True])
async def test_throw_and_recovery_inventory_share_the_ai_transaction(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice, after_commit):
    from api.combat import ai_turn
    from services.state_revision_service import COMBAT_BATCH_KEY
    session, _, _, actor, headers, _, _ = maneuver_battle
    url, body, decision = await arm(db_session, maneuver_battle, monkeypatch)
    commit = ai_turn.commit_revisioned
    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(COMBAT_BATCH_KEY):
            return await commit(db, session, **kwargs)
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('throw commit fault')
    monkeypatch.setattr(ai_turn, 'commit_revisioned', fault)
    combat_server_dice(d20=[15], damage=[3])
    with pytest.raises(RuntimeError, match='throw commit fault'):
        await client.post(url + '/ai-turn', headers=headers, json=body)
    monkeypatch.setattr(ai_turn, 'commit_revisioned', commit)
    await db_session.refresh(actor)
    assert bool(actor.equipment['weapons']) is (not after_commit)
    retried = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert retried.status_code == (409 if after_commit else 200), retried.text
    await db_session.refresh(actor)
    await db_session.refresh(session)
    assert not actor.equipment['weapons'] and session.game_state['enemies'][0]['hp_current'] == 94
    assert decision.await_count == (1 if after_commit else 2)


@pytest.mark.parametrize('distance,damage', [(8, 12), (15, 6)])
async def test_second_held_weapon_is_rechecked_after_first_throw(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice, distance, damage):
    _, _, _, actor, headers, _, _ = maneuver_battle
    url, body, _ = await arm(db_session, maneuver_battle, monkeypatch, weapon='Javelin', distance=distance)
    actor.equipment = {'weapons': [*actor.equipment['weapons'], {'name': 'Dagger', 'equipped': True, 'quantity': 1}]}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    response = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert response.status_code == 200 and response.json()['damage'] == damage, response.text
    await db_session.refresh(actor)
    assert len(actor.equipment['weapons']) == (0 if distance == 8 else 1)
    if distance == 15:
        assert actor.equipment['weapons'][0]['name'] == 'Dagger' and actor.equipment['weapons'][0]['equipped']


@pytest.mark.parametrize('handoff', [False, True])
async def test_approach_and_throw_resume_once_after_ready_and_driver_handoff(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice, handoff):
    from datetime import datetime, timedelta
    from uuid import uuid4
    from api.auth import create_token
    from models import SessionMember, User
    from services.combat_ready_action_service import build_ready_attack_payload
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await arm(db_session, maneuver_battle, monkeypatch, distance=15, mobile=True)
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': []}
    combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 2, 'y': 6}}
    states = deepcopy(combat.turn_states)
    states[hero.id].update(reaction_used=False, ready_action=build_ready_attack_payload(
        actor_id=hero.id, actor_name=hero.name, target_id=actor.id, target_name=actor.name))
    combat.turn_states = states
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    waiting = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    await db_session.refresh(actor)
    assert actor.equipment['weapons'][0]['quantity'] == 1
    prompt = waiting.json()['reaction_prompt']
    released = await client.post(url + '/reaction', headers=headers, json={
        'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'ready_attack',
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': actor.id})
    assert released.status_code == 200 and not released.json()['pending_movement'], released.text
    operator = headers
    if handoff:
        guest = User(id=str(uuid4()), username=f'throw-{uuid4()}', password_hash='unused')
        db_session.add(guest)
        session.is_multiplayer, session.host_user_id = True, hero.user_id
        now = datetime.utcnow()
        db_session.add_all([
            SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
                role='host', last_seen_at=now - timedelta(minutes=10)),
            SessionMember(session_id=session.id, user_id=guest.id, role='player', last_seen_at=now)])
        await db_session.commit()
        operator = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
        assert (await client.post(url + '/ai-turn', headers=headers, json=body)).status_code == 403
    assert (await client.get(url, headers=operator)).status_code == 200
    done = await client.post(url + '/ai-turn', headers=operator, json=body)
    assert done.status_code == 200 and done.json()['damage'] == 6, done.text
    await db_session.refresh(actor)
    assert not actor.equipment['weapons'] and actor.hp_current == 21
    assert decision.await_count == 1
    assert (await client.post(url + '/ai-turn', headers=operator, json=body)).status_code == 409


async def test_dagger_lunge_stays_melee_and_does_not_throw_or_grant_second_long_attack(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice):
    _, _, _, actor, headers, _, _ = maneuver_battle
    url, body, decision = await arm(db_session, maneuver_battle, monkeypatch, distance=2)
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['lunging']}
    decision.return_value = {**decision.return_value, 'attack_maneuver': 'lunging'}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    result = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert result.status_code == 200 and result.json()['damage'] == 9, result.text
    assert len(result.json()['maneuver_results']) == 1
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert actor.equipment['weapons'][0]['quantity'] == 1 and actor.equipment['weapons'][0]['equipped']


async def test_model_cannot_extend_weapon_range_or_force_an_illegal_throw(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice):
    _, _, _, actor, headers, _, _ = maneuver_battle
    url, body, decision = await arm(db_session, maneuver_battle, monkeypatch, distance=13)
    decision.return_value = {**decision.return_value, 'is_ranged': True, 'weapon_range': 10000,
        'ignore_range': True, 'damage': 999}
    combat_server_dice(d20=[20], damage=[3])
    result = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert result.status_code == 200 and result.json()['damage'] == 0, result.text
    await db_session.refresh(actor)
    assert actor.equipment['weapons'][0]['quantity'] == 1
