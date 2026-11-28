"""Legendary window -> pre-roll Protection -> defenses, saves and stable receipts."""
import asyncio
from copy import deepcopy
from unittest.mock import Mock

import pytest

from services.dnd_rules import calc_derived
from services.character_control_service import set_character_control
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_protection_style import protection_battle, choice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def battle(db_session, protection_battle):
    session, _, _, _, _, _ = protection_battle
    enemy = {**session.game_state['enemies'][0], 'legendary_action_uses': 3,
        'legendary_action_uses_remaining': 3, 'legendary_actions': [{'id': 'tail', 'name': 'Tail',
            'cost': 1, 'attack_bonus': 5, 'damage_dice': '1d6', 'damage_type': 'slashing'}]}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()
    return protection_battle


async def start(client, battle, boss_window_intent):
    session, _, _, headers, _, ward = battle
    body = await boss_window_intent(session.id, 'legendary',
        {'actor_id': 'enemy', 'action_id': 'tail', 'target_id': ward.id}, declare=True)
    response = await client.post(f'/game/combat/{session.id}/legendary-action', headers=headers, json=body)
    assert response.status_code == 200, response.text
    return body, response.json()


@pytest.mark.parametrize('kind', ['use', 'decline', 'advantage', 'lost_shield', 'target_down'])
async def test_roll_only_after_choice_and_replay_latest_result(client, db_session, battle,
        boss_window_intent, combat_server_dice, monkeypatch, kind):
    from api.combat import legendary_actions
    session, guard, combat, headers, decision, ward = battle
    if kind == 'advantage': ward.conditions = ['restrained']
    await db_session.commit()
    rolls = Mock(wraps=legendary_actions.roll_attack)
    monkeypatch.setattr(legendary_actions, 'roll_attack', rolls)
    body, first = await start(client, battle, boss_window_intent)
    prompt = first['reaction_prompt']
    assert first['resolution'] == 'before_attack' and 'attack' not in first['dice_result']
    assert rolls.call_count == 0 and decision.await_count == 0
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['legendary_action_uses_remaining'] == 2
    url = f'/game/combat/{session.id}'
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['turn_states'][guard.id]['pending_protection']['pending_reaction_id'] == prompt['pending_reaction_id']
    assert 'pending_legendary_resolution' not in str(snapshot)
    assert (await client.post(url + '/legendary-action', headers=headers, json=body)).json() == first
    assert (await client.post(url + '/legendary-action/skip', headers=headers,
        json={key: body[key] for key in ('combat_id', 'window_id')})).status_code == 409
    if kind == 'lost_shield': guard.equipment = {}
    if kind == 'target_down': ward.hp_current = 0
    await db_session.commit()
    use = kind not in {'decline', 'lost_shield'}
    reaction = choice(guard, combat, prompt, 'protection' if use else 'decline')
    if kind == 'lost_shield':
        assert (await client.post(url + '/reaction', headers=headers,
            json={**reaction, 'reaction_type': 'protection'})).status_code == 409
    combat_server_dice(d20=[18, 2], damage=[4])
    replies = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=reaction) for _ in range(2)))
    assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
    assert replies[0].json() == replies[1].json()
    final = (await client.post(url + '/legendary-action', headers=headers, json=body)).json()
    assert not final['pending_save'] and not final['reaction_prompt']
    assert 'pending_legendary_resolution' not in str(final)
    if kind == 'target_down':
        assert final['resolution'] == 'interrupted' and rolls.call_count == 0
    else:
        attack = final['dice_result']['attack']
        assert attack['d20'] == (2 if kind == 'use' else 18)
        assert bool(attack.get('other_roll')) == (kind == 'use')
        assert bool(attack.get('protection')) == use
        assert rolls.call_count == 1
        await db_session.refresh(ward)
        assert ward.hp_current == (30 if kind == 'use' else 26)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert bool(combat.turn_states[guard.id].get('reaction_used')) == use
    assert session.game_state['enemies'][0]['legendary_action_uses_remaining'] == 2
    assert not combat.turn_states['enemy'].get('pending_legendary_resolution')


@pytest.mark.parametrize('defense', ['shield', 'parry', 'decline'])
async def test_protection_then_defense_updates_original_and_guard_receipts(client, db_session, battle,
        boss_window_intent, combat_server_dice, defense):
    session, guard, combat, headers, _, ward = battle
    set_character_control(session, ward, user_id=guard.user_id)
    if defense == 'parry':
        ward.char_class, ward.subclass, ward.level = 'Fighter', 'Battle Master', 3
        ward.class_resources = {'maneuvers_known': ['parry'], 'superiority_dice_remaining': 3}
        ward.derived = {**calc_derived('Fighter', 3, ward.ability_scores, 'Battle Master'), 'hp_max': 30, 'ac': 14}
    else:
        ward.known_spells, ward.spell_slots = ['Shield'], {'1st': 3}
    await db_session.commit()
    body, first = await start(client, battle, boss_window_intent)
    url = f'/game/combat/{session.id}'
    guard_body = choice(guard, combat, first['reaction_prompt'])
    combat_server_dice(d20=[12, 12], damage=[6])
    accepted = await client.post(url + '/reaction', headers=headers, json=guard_body)
    assert accepted.status_code == 200, accepted.text
    pending = accepted.json()
    assert pending['combat_revision'] == first['combat_revision'] + 1
    assert pending['dice_roll']['rolls'] == [12, 12]
    assert pending['pending_save'] and pending['reaction_prompt']['resolution_stage'] == 'before_damage'
    await db_session.refresh(ward)
    assert ward.hp_current == 30
    attack = pending['legendary_action']['attack']
    combat_server_dice(d20=[20], damage=[3])
    defense_body = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': defense,
        'pending_reaction_id': pending['reaction_prompt']['pending_reaction_id']}
    reply = await client.post(url + '/reaction', headers=headers, json=defense_body)
    assert reply.status_code == 200, reply.text
    assert reply.json()['combat_revision'] == pending['combat_revision'] + 1
    final = (await client.post(url + '/legendary-action', headers=headers, json=body)).json()
    if defense == 'shield':
        attack = {**attack, 'target_ac': attack['target_ac'] + 5, 'hit': False}
    assert final['attack'] == final['dice_result']['attack'] == attack
    assert not final['pending_save'] and not final['reaction_prompt']
    await db_session.refresh(ward)
    expected = 0 if defense == 'shield' else max(0, 6 - 3 - (ward.ability_scores['dex'] - 10) // 2) if defense == 'parry' else 6
    assert final['total_damage'] == expected and ward.hp_current == 30 - expected
    guard_replay = (await client.post(url + '/reaction', headers=headers, json=guard_body)).json()
    assert not guard_replay['pending_save'] and not guard_replay['reaction_prompt']
    assert guard_replay['legendary_action'] == final['dice_result']
    assert (await client.post(url + '/reaction', headers=headers, json=defense_body)).json() == reply.json()


@pytest.mark.parametrize('stage', ['before', 'after'])
async def test_choice_and_resumed_attack_commit_together(client, db_session, battle,
        boss_window_intent, monkeypatch, combat_server_dice, stage):
    from services import combat_legendary_continuation_service as continuation
    session, guard, combat, headers, _, ward = battle
    original_body, first = await start(client, battle, boss_window_intent)
    url = f'/game/combat/{session.id}'
    body = choice(guard, combat, first['reaction_prompt'], 'decline')
    original = continuation.commit_revisioned
    async def fail(db, session, **kwargs):
        if stage == 'after': await original(db, session, **kwargs)
        raise RuntimeError('legendary commit fault')
    monkeypatch.setattr(continuation, 'commit_revisioned', fail)
    combat_server_dice(d20=[12], damage=[4])
    with pytest.raises(RuntimeError, match='legendary commit fault'):
        await client.post(url + '/reaction', headers=headers, json=body)
    monkeypatch.setattr(continuation, 'commit_revisioned', original)
    await db_session.refresh(ward)
    assert ward.hp_current == (26 if stage == 'after' else 30)
    reply = await client.post(url + '/reaction', headers=headers, json=body)
    assert reply.status_code == 200, reply.text
    await db_session.refresh(ward)
    assert ward.hp_current == 26
    assert (await client.post(url + '/reaction', headers=headers, json=body)).json() == reply.json()
    root = (await client.post(url + '/legendary-action', headers=headers, json=original_body)).json()
    assert root['total_damage'] == 4 and not root['pending_save']


@pytest.mark.parametrize('indomitable', ['indomitable', 'decline'])
async def test_concentration_then_rebuke_keeps_attack_and_all_receipts(client, db_session, battle,
        boss_window_intent, combat_server_dice, indomitable):
    from services.character_control_service import set_character_control
    session, guard, combat, headers, _, ward = battle
    set_character_control(session, ward, user_id=session.user_id)
    ward.level = 9
    ward.derived = {**calc_derived('Fighter', 9, ward.ability_scores), 'hp_max': 30, 'ac': 14}
    ward.class_resources = {'indomitable_remaining': 1}
    ward.known_spells, ward.spell_slots, ward.concentration = ['Hellish Rebuke'], {'1st': 2}, 'Web'
    await db_session.commit()
    body, first = await start(client, battle, boss_window_intent)
    url = f'/game/combat/{session.id}'
    guard_body = choice(guard, combat, first['reaction_prompt'])
    combat_server_dice(d20=[12, 12, 1], damage=[4])
    accepted = await client.post(url + '/reaction', headers=headers, json=guard_body)
    assert accepted.status_code == 200, accepted.text
    prompt = accepted.json()['reaction_prompt']
    assert prompt['trigger'] == 'failed_saving_throw'
    await db_session.refresh(ward)
    assert ward.hp_current == 26 and ward.concentration == 'Web'
    root = (await client.post(url + '/legendary-action', headers=headers, json=body)).json()
    attack = root['attack']
    combat_server_dice(d20=[20], damage=[3])
    save_body = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': indomitable,
        'pending_reaction_id': prompt['pending_reaction_id']}
    saved = await client.post(url + '/reaction', headers=headers, json=save_body)
    assert saved.status_code == 200, saved.text
    prompt = saved.json()['reaction_prompt']
    assert prompt['resolution_stage'] == 'after_damage'
    combat_server_dice(d20=[1], damage=[3])
    rebuke_body = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'hellish_rebuke',
        'pending_reaction_id': prompt['pending_reaction_id']}
    rebuke = await client.post(url + '/reaction', headers=headers, json=rebuke_body)
    assert rebuke.status_code == 200, rebuke.text
    final = (await client.post(url + '/legendary-action', headers=headers, json=body)).json()
    assert final['attack'] == attack and final['total_damage'] == 4 and not final['pending_save']
    assert final['target_state']['concentration'] == ('Web' if indomitable == 'indomitable' else None)
    assert final['actor_state']['hp_current'] < 100
    for previous in [guard_body, save_body, rebuke_body]:
        replay = (await client.post(url + '/reaction', headers=headers, json=previous)).json()
        assert not replay['pending_save'] and not replay['reaction_prompt']
        assert replay['legendary_action']['attack'] == attack
    await db_session.refresh(ward)
    assert ward.hp_current == 26 and ward.spell_slots['1st'] == 1
    assert ward.class_resources['indomitable_remaining'] == (0 if indomitable == 'indomitable' else 1)


@pytest.mark.parametrize('kill', [False, True])
async def test_protection_miss_then_riposte_finishes_once(client, db_session, battle,
        boss_window_intent, combat_server_dice, kill):
    from tests.integration.test_battle_master_riposte import prepare
    session, guard, combat, headers, decision, ward = battle
    await prepare(db_session, (session, ward, combat, headers, decision))
    if kill:
        session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0], 'hp_current': 1}]}
        await db_session.commit()
    body, first = await start(client, battle, boss_window_intent)
    url = f'/game/combat/{session.id}'
    guard_body = choice(guard, combat, first['reaction_prompt'])
    combat_server_dice(d20=[18, 1], damage=[3])
    accepted = await client.post(url + '/reaction', headers=headers, json=guard_body)
    assert accepted.status_code == 200, accepted.text
    prompt = accepted.json()['reaction_prompt']
    assert any(option['type'] == 'riposte' for option in prompt['options'])
    combat_server_dice(d20=[18], damage=[3])
    riposte_body = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'riposte',
        'pending_reaction_id': prompt['pending_reaction_id']}
    reply = await client.post(url + '/reaction', headers=headers, json=riposte_body)
    assert reply.status_code == 200, reply.text
    assert reply.json()['combat_over'] == kill
    assert (await client.post(url + '/reaction', headers=headers, json=riposte_body)).json() == reply.json()
    root = (await client.post(url + '/legendary-action', headers=headers, json=body)).json()
    assert not root['pending_save'] and not root['hit'] and root['combat_over'] == kill
    await db_session.refresh(ward)
    await db_session.refresh(session)
    assert ward.hp_current == 30 and ward.class_resources['superiority_dice_remaining'] == 2
    assert session.game_state['enemies'][0]['legendary_action_uses_remaining'] == 2


async def test_second_guard_decline_chain_keeps_first_receipt_current(client, db_session, battle,
        boss_window_intent, combat_server_dice):
    from models import Character
    from services.character_control_service import set_character_control
    from uuid import uuid4
    session, guard, combat, headers, _, ward = battle
    second = Character(id=str(uuid4()), session_id=session.id, name='Second guard', race='Human',
        char_class='Fighter', level=3, subclass='Champion', fighting_style='Protection', hp_current=30,
        ability_scores=deepcopy(guard.ability_scores), derived=deepcopy(guard.derived),
        equipment=deepcopy(guard.equipment), is_player=False, conditions=[], class_resources={})
    db_session.add(second)
    await db_session.flush()
    set_character_control(session, second, user_id=session.user_id)
    session.game_state = {**session.game_state, 'companion_ids': [ward.id, second.id]}
    combat.turn_order = [*combat.turn_order, {'character_id': second.id, 'name': second.name}]
    combat.entity_positions = {**combat.entity_positions, second.id: {'x': 7, 'y': 5}}
    await db_session.commit()
    body, first = await start(client, battle, boss_window_intent)
    url = f'/game/combat/{session.id}'
    decline = choice(guard, combat, first['reaction_prompt'], 'decline')
    reply = await client.post(url + '/reaction', headers=headers, json=decline)
    assert reply.status_code == 200, reply.text
    prompt = reply.json()['reaction_prompt']
    assert prompt['reactor_character_id'] == second.id
    assert reply.json()['legendary_action']['resolution'] == 'before_attack'
    combat_server_dice(d20=[18, 1], damage=[3])
    reply = await client.post(url + '/reaction', headers=headers, json=choice(second, combat, prompt))
    assert reply.status_code == 200, reply.text
    final = (await client.post(url + '/legendary-action', headers=headers, json=body)).json()
    assert final['attack']['protection']['protector_id'] == second.id
    replay = (await client.post(url + '/reaction', headers=headers, json=decline)).json()
    assert not replay['reaction_prompt'] and replay['legendary_action'] == final['dice_result']


async def test_two_owners_private_prompts_and_control_transfer(client, db_session, battle,
        sample_user, boss_window_intent, monkeypatch, combat_server_dice):
    from datetime import datetime
    from uuid import uuid4
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, guard, combat, headers, _, ward = battle
    guest = User(id=str(uuid4()), username='legendary-guest', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    ward.is_player, ward.user_id = True, guest.id
    ward.known_spells, ward.spell_slots = ['Shield'], {'1st': 2}
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id,
        character_id=guard.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id,
            character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    body, first = await start(client, battle, boss_window_intent)
    url = f'/game/combat/{session.id}'
    snapshot = (await client.get(url, headers=guest_headers)).json()
    assert snapshot['reaction_pending'] and 'pending_protection' not in str(snapshot)
    assert 'pending_legendary_resolution' not in str(snapshot)
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert any(uid == sample_user.id and data.get('reaction_prompt') for uid, data in events)
    assert all(not data.get('reaction_prompt') for uid, data in events if uid == guest.id)
    assert all('pending_legendary_resolution' not in str(data) for _, data in events)
    guard_body = choice(guard, combat, first['reaction_prompt'])
    assert (await client.post(url + '/reaction', headers=guest_headers, json=guard_body)).status_code == 403
    await db_session.refresh(session)
    set_character_control(session, guard, user_id=guest.id)
    await db_session.commit()
    snapshot = (await client.get(url, headers=guest_headers)).json()
    assert snapshot['turn_states'][guard.id]['pending_protection']['pending_reaction_id'] == guard_body['pending_reaction_id']
    assert (await client.post(url + '/reaction', headers=headers, json=guard_body)).status_code == 403
    combat_server_dice(d20=[12, 12], damage=[4])
    sent.reset_mock()
    accepted = await client.post(url + '/reaction', headers=guest_headers, json=guard_body)
    assert accepted.status_code == 200, accepted.text
    prompt = accepted.json()['reaction_prompt']
    assert prompt['reactor_character_id'] == ward.id
    host_root = (await client.post(url + '/legendary-action', headers=headers, json=body)).json()
    assert host_root['pending_save'] and host_root['reaction_prompt'] is None
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert all(not data.get('reaction_prompt') and 'pending_attack_reaction' not in str(data)
        for uid, data in events if uid == sample_user.id)
    assert any(data.get('reaction_prompt') for uid, data in events if uid == guest.id)
    answer = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'shield',
        'pending_reaction_id': prompt['pending_reaction_id']}
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).status_code == 403
    final = await client.post(url + '/reaction', headers=guest_headers, json=answer)
    assert final.status_code == 200, final.text
    assert not final.json()['pending_save']
    assert (await client.post(url + '/reaction', headers=headers, json=guard_body)).status_code == 403
    replay = (await client.post(url + '/reaction', headers=guest_headers, json=guard_body)).json()
    assert not replay['reaction_prompt'] and not replay['pending_save']


@pytest.mark.parametrize('stage', ['before', 'after'])
async def test_initial_pause_commit_failure_preserves_paid_window(client, db_session, battle,
        boss_window_intent, monkeypatch, stage):
    from api.combat import legendary_actions
    session, guard, combat, headers, _, ward = battle
    body = await boss_window_intent(session.id, 'legendary',
        {'actor_id': 'enemy', 'action_id': 'tail', 'target_id': ward.id}, declare=True)
    original = legendary_actions.commit_revisioned
    async def fail(db, session, **kwargs):
        if stage == 'after': await original(db, session, **kwargs)
        raise RuntimeError('initial legendary commit fault')
    monkeypatch.setattr(legendary_actions, 'commit_revisioned', fail)
    url = f'/game/combat/{session.id}/legendary-action'
    with pytest.raises(RuntimeError, match='initial legendary commit fault'):
        await client.post(url, headers=headers, json=body)
    monkeypatch.setattr(legendary_actions, 'commit_revisioned', original)
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['legendary_action_uses_remaining'] == (2 if stage == 'after' else 3)
    reply = await client.post(url, headers=headers, json=body)
    assert reply.status_code == 200, reply.text
    assert reply.json()['resolution'] == 'before_attack'
    assert (await client.post(url, headers=headers, json=body)).json() == reply.json()
    await db_session.refresh(combat)
    assert not combat.turn_states[guard.id].get('reaction_used')


@pytest.mark.parametrize('kind', ['save', 'ineligible', 'automatic', 'ranged'])
async def test_save_exclusion_and_nonhuman_or_ranged_guard_paths(client, db_session, battle,
        boss_window_intent, combat_server_dice, kind):
    from services.character_control_service import set_character_control
    session, guard, combat, headers, _, ward = battle
    enemy = deepcopy(session.game_state['enemies'][0])
    if kind == 'save': enemy['legendary_actions'][0].update(save_dc=14, save_ability='dex', type='save')
    if kind == 'ineligible': guard.equipment = {}
    if kind == 'automatic': set_character_control(session, guard, user_id=None)
    if kind == 'ranged':
        enemy['legendary_actions'][0].update(name='Ranged ray', range=60)
        combat.entity_positions = {**combat.entity_positions, 'enemy': {'x': 1, 'y': 5}}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()
    combat_server_dice(d20=[18, 1], damage=[4])
    body, first = await start(client, battle, boss_window_intent)
    url = f'/game/combat/{session.id}'
    if kind == 'ranged':
        assert first['resolution'] == 'before_attack'
        reply = await client.post(url + '/reaction', headers=headers, json=choice(guard, combat, first['reaction_prompt']))
        assert reply.status_code == 200, reply.text
        first = (await client.post(url + '/legendary-action', headers=headers, json=body)).json()
    assert first['resolution'] == ('save' if kind == 'save' else 'attack')
    if kind in {'automatic', 'ranged'}:
        assert first['attack']['d20'] == 1 and first['attack']['protection']['protector_id'] == guard.id
    await db_session.refresh(combat)
    assert bool(combat.turn_states.get(guard.id, {}).get('reaction_used')) == (kind in {'automatic', 'ranged'})
    assert not combat.turn_states.get('enemy', {}).get('pending_legendary_resolution')
