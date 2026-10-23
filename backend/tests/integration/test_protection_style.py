"""2014 shield Protection through real AI/reaction HTTP and saved snapshots."""
import asyncio
from copy import deepcopy
from unittest.mock import Mock
from uuid import uuid4

import pytest

from models import Character
from services.dnd_rules import calc_derived
from tests.integration.test_incoming_attack_timing import incoming_battle, ai_turn  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def protection_battle(db_session, incoming_battle):
    session, guard, combat, headers, decision = incoming_battle
    guard.char_class, guard.subclass, guard.level = 'Fighter', 'Champion', 3
    guard.fighting_style = 'Protection'
    guard.known_spells, guard.prepared_spells, guard.concentration = [], [], None
    guard.equipment = {'shield': {'name': 'Shield', 'equipped': True}}
    guard.derived = {**calc_derived('Fighter', 3, guard.ability_scores, 'Champion', fighting_style='Protection'),
        'hp_max': 30, 'ac': 16}
    ward = Character(id=str(uuid4()), session_id=session.id, name='Protected ally', race='Human',
        char_class='Fighter', level=1, hp_current=30, ability_scores=deepcopy(guard.ability_scores),
        derived={'hp_max': 30, 'ac': 14}, is_player=False, conditions=[], class_resources={})
    db_session.add(ward)
    session.game_state = {**session.game_state, 'companion_ids': [ward.id],
        'enemies': [{**session.game_state['enemies'][0], 'multiattack': 1}]}
    combat.turn_order = [*combat.turn_order, {'character_id': ward.id, 'name': ward.name, 'is_player': False}]
    combat.entity_positions = {'enemy': {'x': 5, 'y': 5}, guard.id: {'x': 6, 'y': 6}, ward.id: {'x': 6, 'y': 5}}
    decision.return_value = {'action_type': 'attack', 'target_id': ward.id}
    await db_session.commit()
    return (*incoming_battle, ward)


def choice(guard, combat, prompt, kind='protection'):
    return {'character_id': guard.id, 'combat_id': combat.id, 'reaction_type': kind,
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': 'enemy'}


@pytest.mark.parametrize('kind', ['protection', 'decline', 'advantage', 'ranged'])
async def test_before_roll_choice_restores_and_only_then_rolls(client, db_session, protection_battle,
        combat_server_dice, monkeypatch, kind):
    from api.combat.ai_turn_attack import svc
    session, guard, combat, headers, decision, ward = protection_battle
    if kind == 'advantage':
        ward.conditions = ['restrained']
    if kind == 'ranged':
        combat.entity_positions = {**combat.entity_positions, 'enemy': {'x': 1, 'y': 5}}
        enemy = deepcopy(session.game_state['enemies'][0])
        enemy['derived'].update(attack_bonus=5, ranged_attack_bonus=5)
        enemy['is_ranged'] = True
        enemy['actions'] = [{'name': 'Shortbow', 'type': 'ranged', 'attack_bonus': 5,
            'damage_dice': '1d6', 'damage_type': 'piercing', 'range': 80}]
        session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()
    rolls = Mock(wraps=svc.resolve_melee_attack)
    monkeypatch.setattr(svc, 'resolve_melee_attack', rolls)
    first = await ai_turn(client, protection_battle[:5])
    prompt = first['reaction_prompt']
    assert prompt['resolution_stage'] == 'before_attack' and prompt['protected_id'] == ward.id
    assert 'attack_roll' not in prompt and 'incoming_damage' not in prompt and first['attack_result'] == {}
    assert rolls.call_count == 0 and decision.await_count == 1
    await db_session.refresh(combat)
    assert not combat.turn_states[guard.id].get('reaction_used')
    assert combat.turn_states['enemy']['attacks_made'] == 0
    url = f'/game/combat/{session.id}'
    snap = (await client.get(url, headers=headers)).json()
    assert snap['turn_states'][guard.id]['pending_protection']['pending_reaction_id'] == prompt['pending_reaction_id']
    assert 'ai_attack_continuation' not in str(snap)
    assert (await client.post(url + '/ai-turn', headers=headers)).status_code == 409
    body = choice(guard, combat, prompt, 'decline' if kind == 'decline' else 'protection')
    replies = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=body) for _ in range(2)))
    assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
    assert replies[0].json() == replies[1].json() and rolls.call_count == 0
    conflict = {**body, 'reaction_type': 'protection' if body['reaction_type'] == 'decline' else 'decline'}
    assert (await client.post(url + '/reaction', headers=headers, json=conflict)).status_code == 409
    await db_session.refresh(combat)
    assert bool(combat.turn_states[guard.id].get('reaction_used')) == (kind != 'decline')
    combat_server_dice(d20=[18, 2], damage=[4])
    final = await ai_turn(client, protection_battle[:5])
    attack = final['attack_result']
    assert attack['d20'] == (18 if kind in {'advantage', 'decline'} else 2)
    assert bool(attack.get('protection')) == (kind != 'decline')
    assert bool(attack.get('other_roll')) == (kind not in {'advantage', 'decline'})
    assert rolls.call_count == 1 and decision.await_count == 1
    await db_session.refresh(ward)
    assert (ward.hp_current < 30) == (kind in {'advantage', 'decline'})
    assert (await client.post(url + '/reaction', headers=headers, json=body)).json() == replies[0].json()


@pytest.mark.parametrize('kind', ['no_shield', 'empty_shield', 'stowed', 'used', 'incapacitated', 'distant', 'blind',
    'invisible', 'wall', 'plane', 'self', 'wrong_style', 'wild_shape', 'early_second_style'])
async def test_ineligible_guard_cannot_offer_or_forge_protection(client, db_session, protection_battle, kind):
    session, guard, combat, headers, decision, ward = protection_battle
    if kind == 'no_shield': guard.equipment = {}
    if kind == 'empty_shield': guard.equipment = {'shield': {}}
    if kind == 'stowed': guard.equipment = {'shield': {'name': 'Shield', 'equipped': False}}
    if kind == 'used': combat.turn_states = {guard.id: {'reaction_used': True}}
    if kind == 'incapacitated': guard.conditions = ['incapacitated']
    if kind == 'distant': combat.entity_positions = {**combat.entity_positions, guard.id: {'x': 10, 'y': 5}}
    if kind == 'blind': guard.conditions = ['blinded']
    if kind == 'invisible': session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0], 'conditions': ['invisible']}]}
    if kind == 'wall': combat.grid_data = {'6_6': 'opaque'}
    if kind == 'plane': guard.class_resources = {'current_plane': 'ethereal'}
    if kind == 'self': decision.return_value = {'action_type': 'attack', 'target_id': guard.id}
    if kind == 'wrong_style': guard.fighting_style = 'Defense'
    if kind == 'wild_shape': guard.class_resources = {'wild_shape_active': True}
    if kind == 'early_second_style':
        guard.fighting_style, guard.level = 'Defense', 9
        guard.class_resources = {'feature_choices': {'additional_fighting_style': 'Protection'}}
        guard.derived = {**guard.derived, 'subclass_effects': {'additional_fighting_style': 'Protection'}}
    await db_session.commit()
    result = await ai_turn(client, protection_battle[:5])
    assert not result.get('reaction_prompt')
    assert 'protection' not in result.get('attack_result', {})
    forged = await client.post(f'/game/combat/{session.id}/reaction', headers=headers,
        json=choice(guard, combat, {'pending_reaction_id': 'invented'}))
    assert forged.status_code == 409


async def test_multistrike_second_attack_gets_its_own_choice_after_decline(client, db_session, protection_battle, combat_server_dice):
    session, guard, combat, headers, decision, ward = protection_battle
    session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0], 'multiattack': 2}]}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    first = await ai_turn(client, protection_battle[:5])
    response = await client.post(url + '/reaction', headers=headers, json=choice(guard, combat, first['reaction_prompt'], 'decline'))
    assert response.status_code == 200, response.text
    combat_server_dice(d20=[18], damage=[4])
    second = await ai_turn(client, protection_battle[:5])
    assert second['reaction_prompt']['attack_index'] == 1
    assert second['reaction_prompt']['pending_reaction_id'] != first['reaction_prompt']['pending_reaction_id']
    await db_session.refresh(ward)
    prior_hp = ward.hp_current
    assert prior_hp < 30
    response = await client.post(url + '/reaction', headers=headers, json=choice(guard, combat, second['reaction_prompt']))
    assert response.status_code == 200, response.text
    combat_server_dice(d20=[18, 2])
    third = await ai_turn(client, protection_battle[:5])
    assert third['attack_result']['d20'] == 2 and not third['reaction_prompt']
    await db_session.refresh(ward)
    assert ward.hp_current == prior_hp and decision.await_count == 1


async def test_lost_shield_cannot_be_used_but_decline_unblocks_original_attack(client, db_session, protection_battle):
    session, guard, combat, headers, _, ward = protection_battle
    first = await ai_turn(client, protection_battle[:5])
    await db_session.refresh(guard)
    guard.equipment = {}
    await db_session.commit()
    url = f'/game/combat/{session.id}/reaction'
    body = choice(guard, combat, first['reaction_prompt'])
    assert (await client.post(url, headers=headers, json=body)).status_code == 409
    response = await client.post(url, headers=headers, json={**body, 'reaction_type': 'decline'})
    assert response.status_code == 200, response.text
    await ai_turn(client, protection_battle[:5])
    await db_session.refresh(ward)
    assert ward.hp_current < 30


@pytest.mark.parametrize('automatic', [False, True])
async def test_second_guard_after_decline_or_ai_policy(client, db_session, protection_battle, combat_server_dice, automatic):
    from services.character_control_service import set_character_control
    session, guard, combat, headers, decision, ward = protection_battle
    other = Character(id=str(uuid4()), session_id=session.id, name='Second guard', race='Human',
        char_class='Fighter', level=1, hp_current=20, ability_scores=deepcopy(guard.ability_scores),
        derived={'hp_max': 20, 'ac': 16}, fighting_style='Protection', equipment=deepcopy(guard.equipment),
        conditions=[], is_player=False)
    db_session.add(other)
    await db_session.flush()
    if not automatic:
        set_character_control(session, other, user_id=session.user_id)
    session.game_state = {**session.game_state, 'companion_ids': [ward.id, other.id]}
    combat.turn_order = [*combat.turn_order, {'character_id': other.id, 'name': other.name}]
    combat.entity_positions = {**combat.entity_positions, other.id: {'x': 7, 'y': 5}}
    await db_session.commit()
    first = await ai_turn(client, protection_battle[:5])
    url = f'/game/combat/{session.id}/reaction'
    reply = await client.post(url, headers=headers, json=choice(guard, combat, first['reaction_prompt'], 'decline'))
    assert reply.status_code == 200, reply.text
    if not automatic:
        prompt = reply.json()['reaction_prompt']
        assert prompt['reactor_character_id'] == other.id
        reply = await client.post(url, headers=headers, json=choice(other, combat, prompt))
        assert reply.status_code == 200, reply.text
    assert not reply.json()['reaction_prompt']
    combat_server_dice(d20=[18, 2])
    final = await ai_turn(client, protection_battle[:5])
    assert final['attack_result']['protection']['protector_id'] == other.id
    assert final['attack_result']['d20'] == 2 and decision.await_count == 1
    await db_session.refresh(combat)
    assert combat.turn_states[other.id]['reaction_used'] and not combat.turn_states[guard.id].get('reaction_used')


async def test_protection_does_not_spend_ammunition_early_or_protect_remaining_attacks(client, db_session, protection_battle, combat_server_dice):
    session, guard, combat, headers, _, ward = protection_battle
    enemy = deepcopy(session.game_state['enemies'][0])
    enemy.update(multiattack=2, is_ranged=True,
        actions=[{'name': 'Shortbow', 'required_weapon': 'Shortbow', 'type': 'ranged_attack',
            'damage_dice': '1d6+1', 'attack_bonus': 8, 'ammo': 3}],
        equipment={'weapons': [{'name': 'Shortbow', 'instance_id': 'bow', 'equipped': True, 'ammo': 3}]})
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.entity_positions = {**combat.entity_positions, 'enemy': {'x': 1, 'y': 5}}
    await db_session.commit()
    first = await ai_turn(client, protection_battle[:5])
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['equipment']['weapons'][0]['ammo'] == 3
    reply = await client.post(f'/game/combat/{session.id}/reaction', headers=headers,
        json=choice(guard, combat, first['reaction_prompt']))
    assert reply.status_code == 200, reply.text
    combat_server_dice(d20=[18, 2, 18], damage=[4])
    final = await ai_turn(client, protection_battle[:5])
    assert final['attack_result']['d20'] == 2 and not final['reaction_prompt']
    await db_session.refresh(session)
    await db_session.refresh(ward)
    assert session.game_state['enemies'][0]['equipment']['weapons'][0]['ammo'] == 1
    assert ward.hp_current < 30  # The second attack had no Protection disadvantage.


@pytest.mark.parametrize('phase', ['pause', 'choice'])
@pytest.mark.parametrize('stage', ['before', 'after'])
async def test_pause_and_choice_commit_faults_are_recoverable(client, db_session, protection_battle,
        monkeypatch, combat_server_dice, phase, stage):
    from services import combat_protection_service
    session, guard, combat, headers, _, ward = protection_battle
    url = f'/game/combat/{session.id}'
    first = await ai_turn(client, protection_battle[:5]) if phase == 'choice' else None
    from sqlalchemy.ext.asyncio import AsyncSession
    owner = combat_protection_service if phase == 'choice' else AsyncSession
    method = 'commit_revisioned' if phase == 'choice' else 'commit'
    original = getattr(owner, method)

    async def fail(db, *args, **kwargs):
        from models import CombatState
        active = await db.get(CombatState, combat.id)
        if phase == 'pause' and not active.turn_states.get(guard.id, {}).get('pending_protection'):
            return await original(db, *args, **kwargs)
        if stage == 'after':
            await original(db, *args, **kwargs)
        raise RuntimeError('protection commit fault')
    monkeypatch.setattr(owner, method, fail)
    body = choice(guard, combat, first['reaction_prompt']) if first else None
    with pytest.raises(RuntimeError, match='protection commit fault'):
        await client.post(url + ('/reaction' if first else '/ai-turn'), headers=headers, json=body or {})
    monkeypatch.setattr(owner, method, original)
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    assert ward.hp_current == 30
    assert bool(combat.turn_states.get(guard.id, {}).get('reaction_used')) == (phase == 'choice' and stage == 'after')
    if phase == 'pause':
        if stage == 'before':
            first = await ai_turn(client, protection_battle[:5])
        else:
            snapshot = (await client.get(url, headers=headers)).json()
            first = {'reaction_prompt': snapshot['turn_states'][guard.id]['pending_protection']}
        body = choice(guard, combat, first['reaction_prompt'])
    reply = await client.post(url + '/reaction', headers=headers, json=body)
    assert reply.status_code == 200, reply.text
    assert (await client.post(url + '/reaction', headers=headers, json=body)).json() == reply.json()
    combat_server_dice(d20=[18, 2])
    final = await ai_turn(client, protection_battle[:5])
    assert final['attack_result']['d20'] == 2


async def test_only_current_operator_sees_prompt_and_can_choose_or_replay(client, db_session, protection_battle, sample_user, monkeypatch):
    from datetime import datetime
    from api.auth import create_token
    from unittest.mock import AsyncMock
    from services.ws_manager import ws_manager
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    session, guard, combat, headers, _, ward = protection_battle
    guest = User(id=str(uuid4()), username='shield-guest', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    ward.is_player, ward.user_id = True, guest.id
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=guard.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    first = await ai_turn(client, protection_battle[:5])
    prompt = first['reaction_prompt']
    url = f'/game/combat/{session.id}'
    snapshot = (await client.get(url, headers=guest_headers)).json()
    assert 'pending_protection' not in str(snapshot) and 'ai_attack_continuation' not in str(snapshot)
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert any(uid == sample_user.id and data.get('reaction_prompt') for uid, data in events)
    assert any(uid == guest.id for uid, _ in events)
    assert all(not data.get('reaction_prompt') and 'pending_protection' not in str(data) for uid, data in events if uid == guest.id)
    body = choice(guard, combat, prompt)
    assert (await client.post(url + '/reaction', headers=guest_headers, json=body)).status_code == 403
    assert (await client.post(url + '/reaction', headers=headers, json={**body, 'target_id': ward.id})).status_code == 409
    await db_session.refresh(session)
    set_character_control(session, guard, user_id=guest.id)
    await db_session.commit()
    snapshot = (await client.get(url, headers=guest_headers)).json()
    assert snapshot['turn_states'][guard.id]['pending_protection']['pending_reaction_id'] == prompt['pending_reaction_id']
    assert (await client.post(url + '/reaction', headers=headers, json=body)).status_code == 403
    reply = await client.post(url + '/reaction', headers=guest_headers, json=body)
    assert reply.status_code == 200, reply.text
    assert (await client.post(url + '/reaction', headers=guest_headers, json=body)).json() == reply.json()
    assert (await client.post(url + '/reaction', headers=headers, json=body)).status_code == 403


async def test_champion_second_style_then_targets_own_shield_reaction(client, db_session, protection_battle, combat_server_dice):
    session, guard, combat, headers, decision, ward = protection_battle
    guard.fighting_style, guard.level = 'Defense', 10
    guard.class_resources = {'feature_choices': {'additional_fighting_style': 'Protection'}}
    ward.char_class, ward.level = 'Wizard', 5
    ward.known_spells, ward.spell_slots = ['Shield'], {'1st': 2}
    await db_session.commit()
    first = await ai_turn(client, protection_battle[:5])
    url = f'/game/combat/{session.id}/reaction'
    response = await client.post(url, headers=headers, json=choice(guard, combat, first['reaction_prompt']))
    assert response.status_code == 200, response.text
    combat_server_dice(d20=[18, 12], damage=[4])
    incoming = await ai_turn(client, protection_battle[:5])
    assert incoming['reaction_prompt']['resolution_stage'] == 'before_damage'
    assert incoming['reaction_prompt']['reactor_character_id'] == ward.id
    assert incoming['attack_result']['d20'] == 12 and incoming['attack_result']['protection']['protector_id'] == guard.id
    response = await client.post(url, headers=headers, json=choice(ward, combat, incoming['reaction_prompt'], 'shield'))
    assert response.status_code == 200, response.text
    await db_session.refresh(ward)
    assert ward.hp_current == 30 and ward.spell_slots['1st'] == 1
    final = await ai_turn(client, protection_battle[:5])
    assert not final['reaction_prompt'] and decision.await_count == 1
