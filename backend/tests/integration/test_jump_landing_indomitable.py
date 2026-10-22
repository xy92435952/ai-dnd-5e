"""Interrupted airborne movement persists a terminal ground-contact save."""
import asyncio
from copy import deepcopy

import pytest

from services.combat_move_continuation_service import PENDING_MOVE
from services.dnd_rules import calc_derived
from tests.integration.test_airborne_jump_route import air_battle
from tests.integration.test_movement_incoming_reactions import incoming_battle  # noqa: F401
from tests.integration.test_indomitable_hazards import choice

pytestmark = pytest.mark.integration


@pytest.fixture
async def landing_battle(db_session, incoming_battle):
    session, hero, combat, auth, _ = incoming_battle
    body = await air_battle(db_session, incoming_battle, sentinel=True)
    hero.level = 13
    hero.derived = {**calc_derived('Fighter', 13, hero.ability_scores, hero.subclass), 'hp_max': 60, 'ac': 14}
    hero.hp_current = 60
    hero.class_resources = {**hero.class_resources, 'indomitable_remaining': 2}
    combat.grid_data = {'6_5': {'type': 'hazard', 'label': 'Landing fire', 'damage_dice': '1d6',
        'damage_type': 'fire', 'save_dc': 12, 'save_ability': 'dex', 'half_on_save': True}}
    await db_session.commit()
    return session, hero, combat, auth, f'/game/combat/{session.id}', body


async def land(client, fixture, dice):
    _, hero, combat, auth, url, body = fixture
    dice(d20=[19], damage=[4])
    first = await client.post(url + '/move', headers=auth, json=body)
    assert first.status_code == 200, first.text
    assert first.json()['movement']['jump']['in_flight']
    defense = choice(hero, combat, first.json()['reaction_prompt'], 'decline')
    dice(d20=[1], damage=[5])
    landed = await client.post(url + '/reaction', headers=auth, json=defense)
    assert landed.status_code == 200, landed.text
    return defense, landed.json()


@pytest.mark.parametrize('kind,reroll,damage,remaining', [
    ('indomitable', 18, 2, 1), ('indomitable', 1, 5, 1), ('decline', 18, 5, 2)])
async def test_interrupted_landing_waits_and_refreshes_all_receipts(client, db_session, landing_battle,
        combat_server_dice, kind, reroll, damage, remaining):
    _, hero, combat, auth, url, body = landing_battle
    defense, pending = await land(client, landing_battle, combat_server_dice)
    moved = pending['movement_result']
    jump = moved['movement']['jump']
    assert pending['pending_save'] and pending['pending_movement']
    assert jump['landed'] and jump['interrupted'] and not jump['in_flight']
    assert jump['actual_landing'] == {'x': 6, 'y': 5} and jump['distance_travelled_feet'] == 15
    assert moved['movement_cost'] == moved['movement_used'] == 5 and moved['movement_max'] == 0
    assert not moved['hazard_results'] and PENDING_MOVE not in str(pending)
    assert 'terminal_move_response' not in str(pending)
    await db_session.refresh(hero)
    hp_after_attack = hero.hp_current
    assert hp_after_attack == 60 - moved['opportunity_attacks'][0]['damage']
    assert (await client.post(url + '/reaction', headers=auth, json=defense)).json() == pending
    assert (await client.post(url + '/move', headers=auth, json=body)).json() == moved
    snapshot = (await client.get(url, headers=auth)).json()
    assert 'jump_in_flight' not in snapshot['turn_states'][hero.id]
    prompt = snapshot['turn_states'][hero.id]['pending_indomitable']
    combat_server_dice(d20=[reroll], damage=[1])
    decision = choice(hero, combat, prompt, kind)
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=auth, json=decision) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json() and not a.json()['pending_movement'] and not a.json()['pending_save']
    final = a.json()['movement_result']
    assert final['movement']['jump'] == jump
    assert final['movement_cost'] == final['movement_used'] == 5 and final['x'] == 6
    assert final['opportunity_attacks'] == moved['opportunity_attacks']
    assert len(final['hazard_results']) == 1 and final['hazard_result']['damage'] == damage
    assert final['hazard_result']['rolled_damage'] == 5
    await db_session.refresh(hero)
    assert hero.hp_current == hp_after_attack - damage
    assert hero.class_resources['indomitable_remaining'] == remaining
    assert (await client.post(url + '/move', headers=auth, json=body)).json() == final
    previous = (await client.post(url + '/reaction', headers=auth, json=defense)).json()
    assert previous['movement_result'] == final and not previous['pending_save']


@pytest.mark.parametrize('stage', ['landing', 'save'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_landing_save_survives_commit_fault(client, db_session, landing_battle,
        combat_server_dice, monkeypatch, stage, after_commit):
    from services import state_revision_service
    _, hero, combat, auth, url, body = landing_battle
    combat_server_dice(d20=[19], damage=[4])
    first = await client.post(url + '/move', headers=auth, json=body)
    assert first.status_code == 200, first.text
    decision = choice(hero, combat, first.json()['reaction_prompt'], 'decline')
    combat_server_dice(d20=[1], damage=[5])
    if stage == 'save':
        pending = await client.post(url + '/reaction', headers=auth, json=decision)
        assert pending.status_code == 200, pending.text
        decision = choice(hero, combat, pending.json()['reaction_prompt'])
        combat_server_dice(d20=[18], damage=[1])
    commit = state_revision_service.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit: await commit(db, session, **kwargs)
        raise RuntimeError('landing commit response lost')
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='landing commit response lost'):
        await client.post(url + '/reaction', headers=auth, json=decision)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', commit)
    combat_server_dice(d20=[18 if stage == 'save' else 1], damage=[1 if stage == 'save' else 5])
    retry = await client.post(url + '/reaction', headers=auth, json=decision)
    assert retry.status_code == 200, retry.text
    if stage == 'landing':
        combat_server_dice(d20=[18], damage=[1])
        retry = await client.post(url + '/reaction', headers=auth,
            json=choice(hero, combat, retry.json()['reaction_prompt']))
        assert retry.status_code == 200, retry.text
    final = retry.json()['movement_result']
    assert not retry.json()['pending_movement'] and final['x'] == 6
    assert final['movement_used'] == final['movement_cost'] == 5
    assert len(final['hazard_results']) == 1 and final['hazard_result']['damage'] == 2
    await db_session.refresh(hero)
    assert hero.hp_current == 58 - final['opportunity_attacks'][0]['damage']
    assert hero.class_resources['indomitable_remaining'] == 1


@pytest.mark.parametrize('mode', ['displaced', 'resource_lost', 'down'])
async def test_landing_choice_rechecks_state_without_repeating_route(client, db_session, landing_battle,
        combat_server_dice, mode):
    _, hero, combat, auth, url, body = landing_battle
    _, pending = await land(client, landing_battle, combat_server_dice)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    if mode == 'displaced':
        combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 5, 'y': 5}}
    elif mode == 'resource_lost':
        hero.class_resources = {**hero.class_resources, 'indomitable_remaining': 0}
    else:
        hero.hp_current = 1
    await db_session.commit()
    request = choice(hero, combat, pending['reaction_prompt'], 'decline' if mode == 'down' else 'indomitable')
    reply = await client.post(url + '/reaction', headers=auth, json=request)
    if mode == 'displaced':
        assert reply.status_code == 409, reply.text
        await db_session.refresh(hero)
        assert hero.class_resources['indomitable_remaining'] == 2
        return
    if mode == 'resource_lost':
        assert reply.status_code == 400, reply.text
        reply = await client.post(url + '/reaction', headers=auth,
            json=choice(hero, combat, pending['reaction_prompt'], 'decline'))
    assert reply.status_code == 200 and not reply.json()['pending_movement'], reply.text
    final = reply.json()['movement_result']
    assert final['movement_cost'] == final['movement_used'] == 5 and final['x'] == 6
    assert len(final['hazard_results']) == 1 and final['hazard_result']['damage'] == 5
    if mode == 'down':
        assert not final['combat_over']
        assert {'prone', 'unconscious'}.issubset(final['conditions'])
        assert final['movement']['jump']['landing_state'] == 'unconscious_prone'
        assert 'prone' in final['hazard_result']['conditions']
        await db_session.refresh(hero)
        assert hero.hp_current == 0
    assert (await client.post(url + '/move', headers=auth, json=body)).json() == final


async def test_landing_check_and_prior_ground_hazard_do_not_repeat(client, db_session, landing_battle,
        combat_server_dice, monkeypatch):
    from services import combat_jump_service
    _, hero, combat, auth, url, body = landing_battle
    # A hazard cell can also be difficult terrain in an imported map.
    combat.grid_data = {**combat.grid_data, '6_5': {**combat.grid_data['6_5'], 'type': 'difficult'},
        '2_5': {'type': 'hazard', 'damage_dice': '1d4', 'damage_type': 'fire'}}
    await db_session.commit()
    original = combat_jump_service.roll_skill_check
    checks = []
    def check(*args, **kwargs):
        value = original(*args, **kwargs)
        checks.append(deepcopy(value))
        return value
    monkeypatch.setattr(combat_jump_service, 'roll_skill_check', check)
    _, pending = await land(client, landing_battle, combat_server_dice)
    moved = pending['movement_result']
    assert len(checks) == 1 and moved['movement']['jump']['landing_check'] == checks[0]
    assert len(moved['hazard_results']) == 1 and moved['hazard_results'][0]['cell'] == '2_5'
    combat_server_dice(d20=[18], damage=[1])
    done = await client.post(url + '/reaction', headers=auth, json=choice(hero, combat, pending['reaction_prompt']))
    assert done.status_code == 200, done.text
    final = done.json()['movement_result']
    assert len(checks) == 1 and final['movement']['jump']['landing_check'] == checks[0]
    assert [hazard['cell'] for hazard in final['hazard_results']] == ['2_5', '6_5']
    assert final['movement_cost'] == 5 and final['x'] == 6


async def test_initial_move_can_wait_at_displaced_midair_landing(client, db_session, landing_battle,
        combat_server_dice, monkeypatch):
    from api.combat import movement
    _, hero, combat, auth, url, body = landing_battle
    combat.entity_positions = {hero.id: {'x': 1, 'y': 5}, 'enemy': {'x': 19, 'y': 11}}
    combat.grid_data = {'4_4': deepcopy(combat.grid_data['6_5'])}
    await db_session.commit()
    original = movement.resolve_ready_actions_for_movement
    calls = []
    async def displace(**kwargs):
        result = await original(**kwargs)
        if kwargs['new_pos'] == {'x': 4, 'y': 5}:
            current = kwargs['combat']
            current.entity_positions = {**current.entity_positions, hero.id: {'x': 4, 'y': 4}}
            calls.append(True)
        return result
    monkeypatch.setattr(movement, 'resolve_ready_actions_for_movement', displace)
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url + '/move', headers=auth, json=body)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    assert first.json()['movement']['jump']['actual_landing'] == {'x': 4, 'y': 4}
    combat_server_dice(d20=[18], damage=[1])
    done = await client.post(url + '/reaction', headers=auth, json=choice(hero, combat, first.json()['reaction_prompt']))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    final = done.json()['movement_result']
    assert final['x'] == final['y'] == 4 and final['movement_cost'] == 3 and calls == [True]
    assert len(final['hazard_results']) == 1 and final['hazard_result']['damage'] == 2
    await db_session.refresh(hero)
    assert hero.hp_current == 58
    assert (await client.post(url + '/move', headers=auth, json=body)).json() == final


async def test_ready_interruption_retains_ready_hit_and_landing_progress(client, db_session, landing_battle,
        combat_server_dice):
    from services.combat_ready_action_service import build_ready_attack_payload
    _, hero, combat, auth, url, body = landing_battle
    combat.grid_data = {'4_5': deepcopy(combat.grid_data['6_5'])}
    combat.turn_states = {**combat.turn_states, 'enemy': {'ready_action': build_ready_attack_payload(
        actor_id='enemy', actor_name='Ready foe', target_id=hero.id,
        target_name=hero.name, trigger_match='enters_reach')}}
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[4])
    first = await client.post(url + '/move', headers=auth, json=body)
    assert first.status_code == 200 and first.json()['x'] == 4, first.text
    await db_session.refresh(combat)
    states = deepcopy(combat.turn_states)
    states[hero.id]['movement_max'] = states[hero.id]['movement_used']
    combat.turn_states = states
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    defense = choice(hero, combat, first.json()['reaction_prompt'], 'decline')
    pending = await client.post(url + '/reaction', headers=auth, json=defense)
    assert pending.status_code == 200 and pending.json()['pending_save'], pending.text
    moved = pending.json()['movement_result']
    assert len(moved['ready_action_results']) == 1 and not moved['opportunity_attacks']
    assert moved['movement']['jump']['actual_landing'] == {'x': 4, 'y': 5}
    combat_server_dice(d20=[18], damage=[1])
    done = await client.post(url + '/reaction', headers=auth, json=choice(hero, combat, pending.json()['reaction_prompt']))
    assert done.status_code == 200, done.text
    final = done.json()['movement_result']
    assert final['ready_action_results'] == moved['ready_action_results']
    assert final['movement_cost'] == 3 and final['x'] == 4 and len(final['hazard_results']) == 1
    assert not done.json()['pending_movement']
    assert (await client.post(url + '/reaction', headers=auth, json=defense)).json()['movement_result'] == final


async def test_landing_prompt_privacy_and_controller_handoff(client, db_session, landing_battle,
        combat_server_dice, monkeypatch):
    from datetime import datetime
    from uuid import uuid4
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, hero, combat, host, url, body = landing_battle
    host_id = hero.user_id
    guest = User(id=str(uuid4()), username='landing-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, host_id
    hero.user_id, hero.is_player = guest.id, True
    set_character_control(session, hero, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=host_id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=hero.id,
            role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[host_id, guest.id]))
    defense, pending = await land(client, (session, hero, combat, auth, url, body), combat_server_dice)
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all(PENDING_MOVE not in str(data) and 'terminal_move_response' not in str(data) for _, data in events)
    assert all('pending_indomitable' not in str(data) for uid, data in events if uid == host_id)
    assert 'pending_indomitable' not in str((await client.get(url, headers=host)).json())
    prompt = (await client.get(url, headers=auth)).json()['turn_states'][hero.id]['pending_indomitable']
    request = choice(hero, combat, prompt)
    assert (await client.post(url + '/reaction', headers=host, json=request)).status_code == 403
    await db_session.refresh(session)
    set_character_control(session, hero, user_id=host_id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=auth, json=request)).status_code == 403
    combat_server_dice(d20=[18], damage=[1])
    done = await client.post(url + '/reaction', headers=host, json=request)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    final = done.json()['movement_result']
    assert (await client.post(url + '/reaction', headers=host, json=defense)).json()['movement_result'] == final
    assert (await client.post(url + '/move', headers=host, json=body)).json() == final
    await db_session.refresh(hero)
    assert hero.hp_current == 58 - pending['movement_result']['opportunity_attacks'][0]['damage']
