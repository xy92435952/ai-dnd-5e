"""Saved Ready hit confirmation and pre-roll Protection close absent attacks."""
import asyncio
from copy import deepcopy
from unittest.mock import Mock

import pytest

from tests.integration.test_incoming_attack_timing import incoming_battle, ai_turn  # noqa: F401
from tests.integration.test_protection_style import protection_battle  # noqa: F401
from tests.integration.test_ready_hit_maneuvers import stage
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_movement_protection import prepare, choice
from tests.integration.test_banishment_defense_recovery import mark_absent, STATUSES

pytestmark = pytest.mark.integration


async def remove_position(db, combat, identity):
    await db.refresh(combat)
    positions = deepcopy(combat.entity_positions)
    positions.pop(str(identity), None)
    combat.entity_positions = positions
    await db.commit()


def forbid_roll(*args, **kwargs):
    raise AssertionError('An absent attack must not roll again')


@pytest.mark.parametrize('who', ['source', 'target'])
@pytest.mark.parametrize('status', STATUSES)
@pytest.mark.parametrize('removed', [False, True])
@pytest.mark.parametrize('kind', ['shield', 'decline'])
async def test_ready_hit_closes_original_move_without_shield_cost(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, who, status, removed, kind):
    session, hero, actor, combat, headers, url, move, release, prompt = await stage(client, db_session,
        incoming_battle, combat_server_dice, 'trip', shield=True, roll=14)
    assert prompt['resolution_stage'] == 'before_hit_confirmation'
    absent = actor if who == 'source' else hero
    await mark_absent(db_session, session, combat, absent, status)
    if removed:
        await remove_position(db_session, combat, absent.id)
    from services.combat_service import CombatService
    monkeypatch.setattr(CombatService, 'resolve_melee_attack', forbid_roll)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    snap = (await client.get(url, headers=headers)).json()
    projected = snap['turn_states'][hero.id]['pending_attack_reaction']
    assert projected['options'] == [] and projected['can_react']
    body = ready_choice(hero, combat, prompt, kind)
    responses = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=body) for _ in range(2)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    result = responses[0].json()
    assert not result['pending_movement'] and not result['reaction_prompt']
    assert result['reaction_effect']['cancelled']
    final = result['movement_result']
    attack, = final['ready_action_results']
    assert attack['cancelled'] and not attack['awaiting_attack'] and attack['damage'] == 0
    assert attack['attack_result']['d20'] == 14 and not attack['attack_result']['hit']
    await db_session.refresh(hero)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert hero.hp_current == 50 and hero.spell_slots == {'1st': 1}
    assert actor.class_resources['superiority_dice_remaining'] == 3
    source_state = combat.turn_states[actor.id]
    assert source_state['reaction_used']
    assert not any(source_state.get(key) for key in (
        'movement_attack_continuation', 'pending_movement_maneuver', 'ready_action', 'ready_trigger_decision'))
    assert not combat.turn_states[hero.id].get('pending_attack_reaction')
    if who == 'target':
        assert hero.id not in combat.entity_positions
        assert final['movement_stop']['reason'] == 'banished'
    for path, payload in (('/move', move), ('/reaction', release), ('/reaction', body)):
        replay = await client.post(url+path, headers=headers, json=payload)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
        assert (replay.json() if path == '/move' else replay.json()['movement_result']) == final


@pytest.mark.parametrize('source', ['opportunity', 'enemy_ready', 'character_ready'])
@pytest.mark.parametrize('who', ['source', 'target'])
@pytest.mark.parametrize('status', STATUSES)
async def test_movement_protection_cancels_before_roll_and_clears_parent(client, db_session,
        protection_battle, monkeypatch, source, who, status):
    session, guard, combat, headers, decision, ward = protection_battle
    move, actor_id, actor = await prepare(db_session, protection_battle, source)
    url = f'/game/combat/{session.id}'
    first = await client.post(url+'/move', headers=headers, json=move)
    assert first.status_code == 200, first.text
    prompt = first.json()['reaction_prompt']
    assert prompt['resolution_stage'] == 'before_attack'
    await mark_absent(db_session, session, combat,
        ward if who == 'target' else actor if source == 'character_ready' else 'enemy', status)
    await remove_position(db_session, combat, ward.id if who == 'target' else actor_id)
    from services.combat_service import CombatService
    monkeypatch.setattr(CombatService, 'resolve_melee_attack', forbid_roll)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    body = choice(guard, combat, prompt)
    answer = await client.post(url+'/reaction', headers=headers, json=body)
    assert answer.status_code == 200, answer.text
    result = answer.json()
    assert not result['pending_movement'] and not result['reaction_prompt']
    final = result['movement_result']
    attacks = final['opportunity_attacks'] if source == 'opportunity' else final['ready_action_results']
    assert len(attacks) == 1 and attacks[0]['cancelled'] and not attacks[0]['awaiting_attack']
    assert not attacks[0].get('attack_result') and attacks[0]['damage'] == 0
    await db_session.refresh(ward)
    assert ward.hp_current == 30 and decision.await_count == 0
    if final['combat_over']:
        from sqlalchemy import select
        from models import CombatState
        assert who == 'source' and status == 'departed' and source != 'character_ready'
        assert await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id)) is None
    else:
        await db_session.refresh(combat)
        assert not combat.turn_states[actor_id].get('pending_movement_attack')
        assert not combat.turn_states[actor_id].get('reaction_used')
        assert not combat.turn_states[guard.id].get('reaction_used')
        if source != 'opportunity':
            assert combat.turn_states[actor_id]['ready_action']
            assert combat.turn_states[actor_id]['attacks_made'] == 2
    for path, payload in (('/move', move), ('/reaction', body)):
        replay = await client.post(url+path, headers=headers, json=payload)
        assert replay.status_code == 200, replay.text
        assert (replay.json() if path == '/move' else replay.json()['movement_result']) == final


@pytest.mark.parametrize('who', ['source', 'target'])
@pytest.mark.parametrize('status', STATUSES)
async def test_ai_protection_resume_does_not_retarget_or_roll(client, db_session, protection_battle,
        monkeypatch, who, status):
    session, guard, combat, headers, decision, ward = protection_battle
    first = await ai_turn(client, protection_battle[:5])
    prompt = first['reaction_prompt']
    await mark_absent(db_session, session, combat, 'enemy' if who == 'source' else ward, status)
    await remove_position(db_session, combat, 'enemy' if who == 'source' else ward.id)
    from api.combat.ai_turn_attack import svc
    rolls = Mock(side_effect=forbid_roll)
    monkeypatch.setattr(svc, 'resolve_melee_attack', rolls)
    url = f'/game/combat/{session.id}'
    body = choice(guard, combat, prompt)
    answer = await client.post(url+'/reaction', headers=headers, json=body)
    assert answer.status_code == 200, answer.text
    assert answer.json()['reaction_effect']['protection']['cancelled']
    result = await ai_turn(client, protection_battle[:5])
    assert result['damage'] == 0 and not result.get('reaction_prompt')
    assert decision.await_count == 1 and rolls.call_count == 0
    await db_session.refresh(ward)
    await db_session.refresh(guard)
    await db_session.refresh(combat)
    assert ward.hp_current == 30 and guard.hp_current == 30
    assert not combat.turn_states.get('enemy', {}).get('ai_attack_continuation')
    replay = await client.post(url+'/reaction', headers=headers, json=body)
    assert replay.status_code == 200 and not replay.json()['reaction_prompt']


@pytest.mark.parametrize('who', ['source', 'target'])
async def test_ai_cancel_remains_final_if_participant_returns_before_resume(client, db_session,
        protection_battle, monkeypatch, who):
    session, guard, combat, headers, decision, ward = protection_battle
    first = await ai_turn(client, protection_battle[:5])
    absent = 'enemy' if who == 'source' else ward
    await mark_absent(db_session, session, combat, absent)
    url = f'/game/combat/{session.id}'
    body = choice(guard, combat, first['reaction_prompt'])
    answer = await client.post(url+'/reaction', headers=headers, json=body)
    assert answer.status_code == 200, answer.text
    if who == 'source':
        await db_session.refresh(session)
        state = deepcopy(session.game_state)
        state['enemies'][0]['class_resources'] = {}
        session.game_state = state
    else:
        await db_session.refresh(ward)
        ward.class_resources = {}
    await db_session.commit()
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    resumed = await ai_turn(client, protection_battle[:5])
    assert resumed['damage'] == 0 and not resumed['attack_result']
    assert decision.await_count == 1


@pytest.mark.parametrize('source', ['opportunity', 'enemy_ready', 'character_ready', 'ai'])
@pytest.mark.parametrize('status', STATUSES)
async def test_absent_guard_skips_only_its_reaction(client, db_session, protection_battle,
        combat_server_dice, source, status):
    session, guard, combat, headers, decision, ward = protection_battle
    url = f'/game/combat/{session.id}'
    if source == 'ai':
        first = await ai_turn(client, protection_battle[:5])
    else:
        move, _, _ = await prepare(db_session, protection_battle, source)
        response = await client.post(url+'/move', headers=headers, json=move)
        assert response.status_code == 200, response.text
        first = response.json()
    await mark_absent(db_session, session, combat, guard, status)
    await remove_position(db_session, combat, guard.id)
    snap = (await client.get(url, headers=headers)).json()
    assert not snap['turn_states'][guard.id]['pending_protection']['options']
    combat_server_dice(d20=[18], damage=[4])
    body = choice(guard, combat, first['reaction_prompt'])
    response = await client.post(url+'/reaction', headers=headers, json=body)
    assert response.status_code == 200, response.text
    assert response.json()['reaction_effect']['protection']['used'] is False
    if source == 'ai':
        result = await ai_turn(client, protection_battle[:5])
        attack = result['attack_result']
    else:
        result = response.json()['movement_result']
        attack = (result['opportunity_attacks'] if source == 'opportunity' else result['ready_action_results'])[0]['attack_result']
        assert not result['pending_movement']
    assert attack['d20'] == 18 and not attack.get('protection')
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current < 30 and not combat.turn_states.get(guard.id, {}).get('reaction_used')
    assert decision.await_count == (1 if source == 'ai' else 0)


@pytest.mark.parametrize('after_commit', [False, True])
async def test_ready_cancel_is_atomic_with_parent_and_receipts(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, after_commit):
    session, hero, actor, combat, headers, url, move, _, prompt = await stage(client, db_session,
        incoming_battle, combat_server_dice, 'trip', shield=True, roll=14)
    body = ready_choice(hero, combat, prompt, 'shield')
    await mark_absent(db_session, session, combat, actor)
    await check_atomic_cancel(client, db_session, monkeypatch, after_commit, combat=combat,
        reactor=hero, hero=hero, pending_key='pending_attack_reaction', url=url, headers=headers, move=move, body=body)


@pytest.mark.parametrize('after_commit', [False, True])
async def test_protection_cancel_is_atomic_with_parent_and_receipts(client, db_session,
        protection_battle, monkeypatch, after_commit):
    session, reactor, combat, headers, _, hero = protection_battle
    move, _, _ = await prepare(db_session, protection_battle, 'opportunity')
    url = f'/game/combat/{session.id}'
    first = await client.post(url+'/move', headers=headers, json=move)
    assert first.status_code == 200, first.text
    body = choice(reactor, combat, first.json()['reaction_prompt'])
    await mark_absent(db_session, session, combat, hero)
    await check_atomic_cancel(client, db_session, monkeypatch, after_commit, combat=combat,
        reactor=reactor, hero=hero, pending_key='pending_protection', url=url, headers=headers, move=move, body=body)


async def check_atomic_cancel(client, db_session, monkeypatch, after_commit, *, combat,
        reactor, hero, pending_key, url, headers, move, body):
    from services import state_revision_service
    commit = state_revision_service.commit_revisioned
    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await commit(db, session, **kwargs)
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('lost cancellation response')
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='lost cancellation response'):
        await client.post(url+'/reaction', headers=headers, json=body)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', commit)
    await db_session.refresh(combat)
    assert bool(combat.turn_states[reactor.id].get(pending_key)) == (not after_commit)
    assert bool(combat.turn_states[hero.id].get('pending_movement_continuation')) == (not after_commit)
    response = await client.post(url+'/reaction', headers=headers, json=body)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    assert (await client.post(url+'/reaction', headers=headers, json=body)).json() == response.json()
    assert (await client.post(url+'/move', headers=headers, json=move)).json() == response.json()['movement_result']


@pytest.mark.parametrize('change', ['turn', 'actor_position', 'target_position', 'target', 'identity', 'depth', 'spell'])
async def test_ready_cancellation_still_checks_event_binding(client, db_session, incoming_battle,
        combat_server_dice, change):
    session, hero, actor, combat, headers, url, _, _, prompt = await stage(client, db_session,
        incoming_battle, combat_server_dice, 'trip', shield=True, roll=14)
    await mark_absent(db_session, session, combat, actor)
    await db_session.refresh(combat)
    body = ready_choice(hero, combat, prompt, 'shield')
    if change == 'turn': combat.round_number += 1
    elif change.endswith('_position'):
        identity = actor.id if change == 'actor_position' else hero.id
        combat.entity_positions = {**combat.entity_positions, identity: {'x': 9, 'y': 9}}
    elif change == 'target': body['target_id'] = 'enemy'
    elif change == 'identity': body['pending_reaction_id'] = 'unrelated'
    elif change == 'spell': body['pending_spell_id'] = 'unrelated'
    else:
        states = deepcopy(combat.turn_states)
        states[actor.id]['movement_attack_continuation']['movement_depth'] = 99
        combat.turn_states = states
    await db_session.commit()
    response = await client.post(url+'/reaction', headers=headers, json=body)
    assert response.status_code == 409, response.text
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    assert combat.turn_states[hero.id]['pending_attack_reaction'] and hero.spell_slots == {'1st': 1}


async def test_ready_ranged_cancellation_keeps_spent_weapon_and_reaction(client, db_session,
        incoming_battle, combat_server_dice):
    session, hero, actor, combat, headers, url, _, _, prompt = await stage(client, db_session,
        incoming_battle, combat_server_dice, 'trip', shield=True, roll=14, ranged=True)
    await mark_absent(db_session, session, combat, actor)
    result = await client.post(url+'/reaction', headers=headers, json=ready_choice(hero, combat, prompt, 'shield'))
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert not actor.equipment['weapons'] and combat.turn_states[actor.id]['reaction_used']


async def test_ready_cancel_follows_current_controller_even_on_replay(client, db_session, incoming_battle,
        sample_user, combat_server_dice):
    from datetime import datetime
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    session, hero, actor, combat, host, url, move, _, prompt = await stage(client, db_session,
        incoming_battle, combat_server_dice, 'trip', shield=True, roll=14)
    await mark_absent(db_session, session, combat, hero)
    guest = User(id=str(uuid4()), username='absent-ready-defender', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    set_character_control(session, hero, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=hero.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    host_view = (await client.get(url, headers=host)).json()
    guest_view = (await client.get(url, headers=guest_headers)).json()
    assert not host_view['turn_states'][hero.id].get('pending_attack_reaction')
    assert guest_view['turn_states'][hero.id]['pending_attack_reaction']['options'] == []
    assert 'movement_attack_continuation' not in str(host_view) + str(guest_view)
    body = ready_choice(hero, combat, prompt, 'shield')
    assert (await client.post(url+'/reaction', headers=host, json=body)).status_code == 403
    result = await client.post(url+'/reaction', headers=guest_headers, json=body)
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    await db_session.refresh(session)
    set_character_control(session, hero, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=guest_headers, json=body)).status_code == 403
    assert (await client.post(url+'/reaction', headers=host, json=body)).json() == result.json()
    assert (await client.post(url+'/move', headers=host, json=move)).json() == result.json()['movement_result']


async def test_absent_hit_confirmation_closes_without_available_reaction_or_slots(client, db_session,
        incoming_battle, combat_server_dice):
    session, hero, actor, combat, headers, url, _, _, prompt = await stage(client, db_session,
        incoming_battle, combat_server_dice, 'trip', shield=True, roll=14)
    await mark_absent(db_session, session, combat, actor)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    hero.spell_slots = {'1st': 0}
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    state = get_turn_state(combat, hero.id)
    state.update(reaction_used=True, bonus_action_spell_cast=True)
    save_turn_state(combat, hero.id, state)
    await db_session.commit()
    view = (await client.get(url, headers=headers)).json()
    projected = view['turn_states'][hero.id]['pending_attack_reaction']
    assert projected['can_react'] and projected['options'] == []
    assert projected['cancellation_reason'] == 'participant_absent'
    result = await client.post(url+'/reaction', headers=headers, json=ready_choice(hero, combat, prompt, 'shield'))
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.spell_slots == {'1st': 0} and combat.turn_states[hero.id]['reaction_used']
