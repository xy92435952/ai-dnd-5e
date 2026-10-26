"""Absent participants close saved pre-HP decisions without new costs or rolls."""
from copy import deepcopy
from datetime import datetime
from unittest.mock import Mock
from uuid import uuid4

import pytest

from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from tests.integration.test_active_protection import active_battle, protection_battle, incoming_battle, choice  # noqa: F401
from tests.integration.test_active_hit_confirmation import hit_battle  # noqa: F401
from tests.integration.test_active_after_damage import after_battle, begin  # noqa: F401
from tests.integration.test_legendary_protection import battle as legendary_battle, start  # noqa: F401

pytestmark = pytest.mark.integration
STATUSES = ['active', 'return_pending', 'departed']


async def mark_absent(db, session, combat, character, status='active'):
    marker = {'combat_id': str(combat.id), 'cast_id': 'saved-away', 'status': status}
    if character == 'enemy':
        await db.refresh(session)
        state = deepcopy(session.game_state)
        state['enemies'][0]['class_resources'] = {'banishment': marker}
        session.game_state = state
    else:
        await db.refresh(character)
        character.class_resources = {**(character.class_resources or {}), 'banishment': marker}
    # Deliberately keep old coordinates and omit incapacitation (foreign plane).
    await db.commit()


async def stage(client, db, battle, dice, phase):
    session, guard, combat, headers, ward, actor, attack = battle
    set_character_control(session, ward, user_id=session.user_id)
    if phase != 'protection':
        guard.fighting_style = 'Defense'
        guard.derived = calc_derived('Fighter', 3, guard.ability_scores, 'Champion', fighting_style='Defense')
        ward.known_spells, ward.spell_slots = ['Shield'], {'1st': 3}
    if phase == 'damage':
        ward.char_class, ward.subclass, ward.level = 'Fighter', 'Battle Master', 10
        ward.derived = {**calc_derived('Fighter', 10, ward.ability_scores, 'Battle Master'), 'ac': 14, 'hp_max': 30}
        ward.known_spells = []
        ward.class_resources = {'superiority_dice_remaining': 4, 'maneuvers_known': ['parry']}
        if attack['action_type'] == 'ranged':
            ward.char_class, ward.subclass, ward.level = 'Rogue', 'Thief', 5
            ward.derived = {**calc_derived('Rogue', 5, ward.ability_scores, 'Thief'), 'ac': 14, 'hp_max': 30}
    await db.commit()
    dice(d20=[15], damage=[4])
    url = f'/game/combat/{session.id}'
    reply = await client.post(url+'/attack-roll', headers=headers, json=attack)
    assert reply.status_code == 200, reply.text
    waiting = reply.json()
    origin, route = attack, '/attack-roll'
    if phase == 'damage':
        origin, route = {'pending_attack_id': waiting['pending_attack_id']}, '/damage-roll'
        reply = await client.post(url+route, headers=headers, json=origin)
        assert reply.status_code == 200, reply.text
        waiting = reply.json()
    reactor = guard if phase == 'protection' else ward
    kind = {'protection': 'protection', 'shield': 'shield', 'damage': 'parry'}[phase]
    if phase == 'damage' and attack['action_type'] == 'ranged': kind = 'uncanny_dodge'
    assert waiting['reaction_prompt']['reactor_character_id'] == reactor.id
    return url, route, origin, waiting, reactor, choice(reactor, combat, waiting['reaction_prompt'], kind)


@pytest.mark.parametrize('phase', ['protection', 'shield', 'damage'])
@pytest.mark.parametrize('who', ['actor', 'target'])
@pytest.mark.parametrize('status', STATUSES)
@pytest.mark.parametrize('decline', [False, True])
async def test_cancel_pre_hp_choices_and_replay(client, db_session, active_battle, combat_server_dice,
        monkeypatch, phase, who, status, decline):
    session, guard, combat, headers, ward, actor, _ = active_battle
    url, route, origin, waiting, reactor, command = await stage(client, db_session, active_battle, combat_server_dice, phase)
    await mark_absent(db_session, session, combat, actor if who == 'actor' else ward, status)
    restored = (await client.get(url, headers=headers)).json()['turn_states'][reactor.id][
        'pending_protection' if phase == 'protection' else 'pending_attack_reaction']
    assert restored['can_react'] and restored['pending_reaction_id'] == command['pending_reaction_id']
    if decline: command['reaction_type'] = 'decline'
    dice = Mock(side_effect=AssertionError('expired choice must not roll'))
    monkeypatch.setattr('services.dnd_dice.random.randint', dice)
    reply = await client.post(url+'/reaction', headers=headers, json=command)
    assert reply.status_code == 200, reply.text
    assert not reply.json().get('pending_save') and not reply.json().get('reaction_prompt')
    assert (await client.post(url+'/reaction', headers=headers, json=command)).json() == reply.json()
    root = await client.post(url+route, headers=headers, json=origin)
    assert root.status_code == 200 and root.json()['resolution'] == 'interrupted', root.text
    assert not root.json().get('pending_save') and not root.json().get('reaction_prompt')
    if phase == 'shield':
        assert not root.json()['hit'] and not root.json()['pending_attack_id']
        damage = await client.post(url+'/damage-roll', headers=headers,
            json={'pending_attack_id': waiting['pending_attack_id']})
        assert damage.status_code == 200 and damage.json()['total_damage'] == 0, damage.text
    if phase == 'damage': assert root.json()['total_damage'] == 0 and root.json()['dice_result']['damage_rolled']
    for character in (actor, ward, guard): await db_session.refresh(character)
    await db_session.refresh(combat)
    assert actor.hp_current == ward.hp_current == 30 and not dice.called
    assert combat.turn_states.get(actor.id, {}).get('attacks_made', 0) == (0 if phase == 'protection' else 1)
    assert not combat.turn_states[reactor.id].get('reaction_used')
    assert not any(key.startswith('pending_') for state in combat.turn_states.values() for key in state)
    if phase == 'shield': assert ward.spell_slots['1st'] == 3 and 'shield_spell' not in ward.conditions
    if phase == 'damage': assert ward.class_resources['superiority_dice_remaining'] == 4
    snapshot = (await client.get(url, headers=headers)).json()
    assert 'pending_active_hit' not in str(snapshot) and 'pending_active_damage' not in str(snapshot)


@pytest.mark.parametrize('who', ['actor', 'target'])
@pytest.mark.parametrize('status', STATUSES)
async def test_paid_legendary_protection_cancel_preserves_cost(client, db_session, legendary_battle,
        boss_window_intent, monkeypatch, who, status):
    session, guard, combat, headers, _, ward = legendary_battle
    origin, waiting = await start(client, legendary_battle, boss_window_intent)
    await mark_absent(db_session, session, combat, 'enemy' if who == 'actor' else ward, status)
    dice = Mock(side_effect=AssertionError('cancelled legendary action must not roll'))
    monkeypatch.setattr('services.dnd_dice.random.randint', dice)
    command = choice(guard, combat, waiting['reaction_prompt'])
    url = f'/game/combat/{session.id}'
    result = await client.post(url+'/reaction', headers=headers, json=command)
    assert result.status_code == 200, result.text
    assert (await client.post(url+'/reaction', headers=headers, json=command)).json() == result.json()
    root = await client.post(url+'/legendary-action', headers=headers, json=origin)
    assert root.status_code == 200 and root.json()['resolution'] == 'interrupted', root.text
    assert not root.json().get('reaction_prompt') and not root.json().get('pending_save')
    await db_session.refresh(session)
    await db_session.refresh(ward)
    assert ward.hp_current == 30 and not dice.called
    assert session.game_state['enemies'][0]['legendary_action_uses_remaining'] == 2
    if status == 'departed' and who == 'actor':
        from sqlalchemy import select
        from models import CombatState
        assert root.json()['combat_over'] and not session.combat_active
        assert session.game_state['enemies'][0]['hp_current'] == 100
        assert await db_session.scalar(select(CombatState).where(CombatState.id == combat.id)) is None
        return
    await db_session.refresh(combat)
    assert not combat.turn_states[guard.id].get('reaction_used')
    assert not any(key.startswith('pending_') for state in combat.turn_states.values() for key in state)


@pytest.mark.parametrize('phase', ['protection', 'shield', 'damage'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_absence_cancellation_recovers_commit_fault(client, db_session, active_battle,
        combat_server_dice, monkeypatch, phase, after_commit):
    import importlib
    session, _, combat, headers, ward, _, _ = active_battle
    url, route, origin, _, _, command = await stage(client, db_session, active_battle, combat_server_dice, phase)
    await mark_absent(db_session, session, combat, ward)
    module = importlib.import_module('services.combat_'+{
        'protection': 'active_protection', 'shield': 'active_hit', 'damage': 'active_damage_absence'}[phase]+'_service')
    original = module.commit_revisioned
    async def fault(db, session, **kwargs):
        if after_commit: await original(db, session, **kwargs)
        raise RuntimeError('lost cancellation response')
    monkeypatch.setattr(module, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='lost cancellation response'):
        await client.post(url+'/reaction', headers=headers, json=command)
    monkeypatch.setattr(module, 'commit_revisioned', original)
    result = await client.post(url+'/reaction', headers=headers, json=command)
    assert result.status_code == 200 and not result.json().get('reaction_prompt'), result.text
    assert (await client.post(url+'/reaction', headers=headers, json=command)).json() == result.json()
    root = await client.post(url+route, headers=headers, json=origin)
    assert root.status_code == 200 and root.json()['resolution'] == 'interrupted', root.text
    await db_session.refresh(ward)
    assert ward.hp_current == 30


async def test_absent_guard_skips_without_cancelling_valid_attack(client, db_session, active_battle, combat_server_dice):
    session, guard, combat, headers, ward, actor, _ = active_battle
    url, route, origin, _, _, command = await stage(client, db_session, active_battle, combat_server_dice, 'protection')
    await mark_absent(db_session, session, combat, guard)
    result = await client.post(url+'/reaction', headers=headers, json=command)
    assert result.status_code == 200, result.text
    root = (await client.post(url+route, headers=headers, json=origin)).json()
    assert root['hit'] and not root['awaiting_attack']
    assert not root['dice_result']['attack'].get('protection')
    await db_session.refresh(combat)
    assert combat.turn_states[actor.id]['attacks_made'] == 1
    assert not combat.turn_states[guard.id].get('reaction_used')


@pytest.mark.parametrize('who', ['actor', 'target'])
async def test_decline_after_applied_damage_preserves_hp_and_replay(client, db_session, after_battle,
        combat_server_dice, monkeypatch, who):
    session, _, combat, headers, ward, actor, _ = after_battle
    url, origin, waiting, command = await begin(client, after_battle, combat_server_dice)
    await db_session.refresh(ward)
    paid_hp = ward.hp_current
    await mark_absent(db_session, session, combat, actor if who == 'actor' else ward)
    restored = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    assert restored['can_react'] and restored['pending_reaction_id'] == command['pending_reaction_id']
    command['reaction_type'] = 'decline'
    dice = Mock(side_effect=AssertionError('settled damage must not reroll'))
    monkeypatch.setattr('services.dnd_dice.random.randint', dice)
    result = await client.post(url+'/reaction', headers=headers, json=command)
    assert result.status_code == 200, result.text
    assert (await client.post(url+'/reaction', headers=headers, json=command)).json() == result.json()
    root = (await client.post(url+'/damage-roll', headers=headers, json=origin)).json()
    assert root['total_damage'] == waiting['total_damage'] and not root['pending_save']
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == paid_hp and ward.spell_slots['1st'] == 2 and not dice.called
    assert 'pending_active_aftermath' not in combat.turn_states[actor.id]


async def test_defender_control_handoff_keeps_cancellation_private_and_replayable(client, db_session,
        active_battle, sample_user, combat_server_dice):
    from api.auth import create_token
    from models import User, SessionMember
    session, _, combat, host, ward, _, _ = active_battle
    url, route, origin, _, _, command = await stage(client, db_session, active_battle, combat_server_dice, 'damage')
    await mark_absent(db_session, session, combat, ward)
    guest = User(id=str(uuid4()), username='absence-defender', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    host_view = (await client.get(url, headers=host)).json()
    guest_view = (await client.get(url, headers=guest_headers)).json()
    assert not host_view['turn_states'][ward.id].get('pending_attack_reaction')
    assert guest_view['turn_states'][ward.id]['pending_attack_reaction']['pending_reaction_id'] == command['pending_reaction_id']
    assert 'pending_active_damage' not in str(host_view) and 'pending_active_damage' not in str(guest_view)
    assert (await client.post(url+'/reaction', headers=host, json=command)).status_code == 403
    result = await client.post(url+'/reaction', headers=guest_headers, json=command)
    assert result.status_code == 200 and result.json()['resolution'] == 'interrupted', result.text
    await db_session.refresh(session)
    set_character_control(session, ward, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=guest_headers, json=command)).status_code == 403
    assert (await client.post(url+'/reaction', headers=host, json=command)).json() == result.json()
    root = await client.post(url+route, headers=host, json=origin)
    assert root.status_code == 200 and root.json()['total_damage'] == 0, root.text


@pytest.mark.parametrize('phase', ['protection', 'shield', 'damage'])
async def test_ranged_payment_is_neither_refunded_nor_charged_again(client, db_session, active_battle,
        combat_server_dice, phase):
    session, _, combat, headers, ward, actor, body = active_battle
    actor.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 3}]}
    body['action_type'] = 'ranged'
    combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 9, 'y': 5}}
    url, route, origin, _, _, command = await stage(client, db_session, active_battle, combat_server_dice, phase)
    await mark_absent(db_session, session, combat, ward)
    result = await client.post(url+'/reaction', headers=headers, json=command)
    assert result.status_code == 200, result.text
    assert (await client.post(url+'/reaction', headers=headers, json=command)).json() == result.json()
    assert (await client.post(url+route, headers=headers, json=origin)).json()['resolution'] == 'interrupted'
    await db_session.refresh(actor)
    assert actor.equipment['weapons'][0]['ammo'] == (3 if phase == 'protection' else 2)


async def test_prior_weapon_dice_receipt_advances_when_defense_is_cancelled(client, db_session,
        active_battle, combat_server_dice, monkeypatch):
    session, guard, combat, headers, ward, actor, body = active_battle
    set_character_control(session, ward, user_id=session.user_id)
    guard.fighting_style = 'Defense'
    guard.derived = calc_derived('Fighter', 3, guard.ability_scores, 'Champion', fighting_style='Defense')
    ward.char_class, ward.subclass, ward.level = 'Fighter', 'Battle Master', 10
    ward.derived = {**calc_derived('Fighter', 10, ward.ability_scores, 'Battle Master'), 'ac': 14, 'hp_max': 30}
    ward.known_spells = []
    ward.class_resources = {'superiority_dice_remaining': 4, 'maneuvers_known': ['parry']}
    actor.fighting_style = 'Great Weapon Fighting'
    actor.derived = calc_derived('Fighter', 5, actor.ability_scores, fighting_style='Great Weapon Fighting')
    actor.equipment = {'weapons': [{'name': 'Greatsword', 'equipped': True}]}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[1, 2])
    url = f'/game/combat/{session.id}'
    hit = await client.post(url+'/attack-roll', headers=headers, json=body)
    assert hit.status_code == 200, hit.text
    origin = {'pending_attack_id': hit.json()['pending_attack_id']}
    rolled = await client.post(url+'/damage-roll', headers=headers, json=origin)
    assert rolled.status_code == 200 and rolled.json()['pending_weapon_dice'], rolled.text
    first_choice = choice(actor, combat, {**rolled.json()['reaction_prompt'], 'attacker_id': ward.id}, 'decline')
    result = await client.post(url+'/reaction', headers=headers, json=first_choice)
    assert result.status_code == 200 and result.json()['reaction_prompt']['options'][0]['type'] == 'parry', result.text
    defense = choice(ward, combat, result.json()['reaction_prompt'], 'parry')
    await mark_absent(db_session, session, combat, ward)
    dice = Mock(side_effect=AssertionError('closed defense must not reroll weapon or superiority dice'))
    monkeypatch.setattr('services.dnd_dice.random.randint', dice)
    done = await client.post(url+'/reaction', headers=headers, json=defense)
    assert done.status_code == 200, done.text
    earlier = await client.post(url+'/reaction', headers=headers, json=first_choice)
    assert earlier.status_code == 200 and earlier.json()['resolution'] == 'interrupted', earlier.text
    assert not earlier.json()['pending_save'] and not earlier.json()['reaction_prompt']
    assert earlier.json()['weapon_dice_choice']['rolls'] == [1, 2]
    assert (await client.post(url+'/damage-roll', headers=headers, json=origin)).json()['total_damage'] == 0
    await db_session.refresh(ward)
    assert ward.hp_current == 30 and ward.class_resources['superiority_dice_remaining'] == 4 and not dice.called
