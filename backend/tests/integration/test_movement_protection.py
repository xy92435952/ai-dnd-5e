"""A third party protects the mover before OA or Ready attack dice."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.combat_ready_action_service import build_ready_attack_payload
from services.dnd_rules import calc_derived
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_protection_style import protection_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def prepare(db, battle, source):
    session, guard, combat, _, _, ward = battle
    set_character_control(session, ward, user_id=session.user_id)
    combat.current_turn_index = 2
    combat.turn_states = {ward.id: {'movement_used': 0, 'movement_max': 6, 'base_movement_max': 6}}
    attacker = session.game_state['enemies'][0]
    source_id = 'enemy'
    if source == 'character_ready':
        attacker = Character(id=str(uuid4()), session_id=session.id, name='Readied fighter', race='Human',
            char_class='Fighter', level=3, ability_scores=deepcopy(guard.ability_scores),
            derived={**calc_derived('Fighter', 3, guard.ability_scores), 'hp_max': 30}, hp_current=30,
            equipment={'weapons': [{'name': 'Longsword', 'equipped': True}]},
            is_player=False, conditions=[], class_resources={})
        db.add(attacker)
        await db.flush()
        source_id = attacker.id
        session.game_state = {**session.game_state, 'companion_ids': [ward.id, attacker.id]}
        combat.turn_order = [*combat.turn_order, {'character_id': source_id, 'name': attacker.name}]
        combat.entity_positions = {**combat.entity_positions, 'enemy': {'x': 12, 'y': 5}, source_id: {'x': 7, 'y': 6}}
    elif source == 'enemy_ready':
        combat.entity_positions = {**combat.entity_positions, 'enemy': {'x': 7, 'y': 6}}
    if source != 'opportunity':
        ready = build_ready_attack_payload(actor_id=source_id, actor_name='Readied attack',
            target_id=ward.id, target_name=ward.name)
        combat.turn_states = {**combat.turn_states, source_id: {'ready_action': ready,
            'action_used': True, 'attacks_made': 2, 'attacks_max': 2}}
    await db.commit()
    body = {'entity_id': ward.id, 'to_x': 8, 'to_y': 5, 'request_id': str(uuid4()),
        'combat_id': combat.id, 'expected_turn_token': f'1:2:{ward.id}'}
    return body, source_id, attacker


def choice(character, combat, prompt, kind='protection'):
    return {'character_id': character.id, 'combat_id': combat.id, 'reaction_type': kind,
        'pending_reaction_id': prompt['pending_reaction_id']}


@pytest.mark.parametrize('source', ['opportunity', 'enemy_ready', 'character_ready'])
@pytest.mark.parametrize('kind', ['protection', 'decline', 'advantage'])
async def test_protection_preserves_trigger_position_and_does_not_spend_attack_early(client, db_session,
        protection_battle, combat_server_dice, monkeypatch, source, kind):
    from api.combat._shared import svc as ready_service
    from services.combat_opportunity_attack_service import svc as opportunity_service
    session, guard, combat, headers, decision, ward = protection_battle
    body, source_id, _ = await prepare(db_session, protection_battle, source)
    if kind == 'advantage': ward.conditions = ['blinded']
    await db_session.commit()
    service = opportunity_service if source == 'opportunity' else ready_service
    original = service.resolve_melee_attack
    calls = []
    def observe(*args, **kwargs):
        calls.append(kwargs)
        return original(*args, **kwargs)
    # Patch the actual injected instance: earlier tests may restore an instance
    # attribute which shadows the class method without changing its behavior.
    monkeypatch.setattr(service, 'resolve_melee_attack', observe)
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/move', headers=headers, json=body)
    assert first.status_code == 200, first.text
    first = first.json()
    assert first['pending_movement'] and first['reaction_prompt']['resolution_stage'] == 'before_attack'
    assert first['reaction_prompt']['reactor_character_id'] == guard.id and not calls
    assert first['x'] == (6 if source == 'opportunity' else 7)
    assert first['movement_used'] == (0 if source == 'opportunity' else 1)
    await db_session.refresh(combat)
    assert not combat.turn_states[source_id].get('reaction_used')
    assert not combat.turn_states[guard.id].get('reaction_used')
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['turn_states'][guard.id]['pending_protection']['pending_reaction_id'] == first['reaction_prompt']['pending_reaction_id']
    assert 'pending_movement_attack' not in str(snapshot)
    assert 'pending_movement_continuation' not in str(first)
    assert (await client.post(url + '/move', headers=headers, json=body)).json() == first
    combat_server_dice(d20=[18, 2], damage=[4])
    answer = choice(guard, combat, first['reaction_prompt'], 'decline' if kind == 'decline' else 'protection')
    replies = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
    assert replies[0].json() == replies[1].json()
    result = replies[0].json()
    assert not result['pending_movement'] and len(calls) == 1 and decision.await_count == 0
    final = (await client.post(url + '/move', headers=headers, json=body)).json()
    assert final == result['movement_result'] and final['x'] == 8 and final['movement_used'] == 2
    attacks = final['opportunity_attacks'] if source == 'opportunity' else final['ready_action_results']
    assert len(attacks) == 1 and not attacks[0].get('awaiting_attack')
    attack = attacks[0]['attack_result']
    assert attack['d20'] == (2 if kind == 'protection' else 18)
    assert result['dice_roll']['result'] == attack['d20']
    assert bool(attack.get('protection')) == (kind != 'decline')
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert (ward.hp_current < 30) == (kind != 'protection')
    assert combat.turn_states[source_id]['reaction_used']
    assert not combat.turn_states[source_id].get('pending_movement_attack')
    if source != 'opportunity':
        assert combat.turn_states[source_id]['attacks_made'] == 2
        assert not combat.turn_states[source_id].get('ready_action')


@pytest.mark.parametrize('source', ['opportunity', 'enemy_ready', 'character_ready'])
async def test_protection_then_shield_updates_move_and_guard_receipt(client, db_session,
        protection_battle, combat_server_dice, source):
    session, guard, combat, headers, _, ward = protection_battle
    body, _, _ = await prepare(db_session, protection_battle, source)
    ward.known_spells, ward.spell_slots = ['Shield'], {'1st': 2}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    first = (await client.post(url + '/move', headers=headers, json=body)).json()
    guard_body = choice(guard, combat, first['reaction_prompt'])
    combat_server_dice(d20=[12, 12], damage=[4])
    accepted = await client.post(url + '/reaction', headers=headers, json=guard_body)
    assert accepted.status_code == 200, accepted.text
    pending = accepted.json()
    assert pending['pending_movement'] and pending['reaction_prompt']['resolution_stage'] == 'before_damage'
    shield = choice(ward, combat, pending['reaction_prompt'], 'shield')
    reply = await client.post(url + '/reaction', headers=headers, json=shield)
    assert reply.status_code == 200, reply.text
    assert not reply.json()['pending_movement']
    final = (await client.post(url + '/move', headers=headers, json=body)).json()
    assert final['x'] == 8 and final['movement_used'] == 2
    guard_replay = (await client.post(url + '/reaction', headers=headers, json=guard_body)).json()
    assert not guard_replay['reaction_prompt'] and not guard_replay['pending_movement']
    assert guard_replay['movement_result'] == final
    await db_session.refresh(ward)
    assert ward.hp_current == 30 and ward.spell_slots['1st'] == 1


@pytest.mark.parametrize('source,guard_x,expected', [
    ('opportunity', 5, True), ('opportunity', 8, False),
    ('enemy_ready', 5, False), ('enemy_ready', 8, True)])
async def test_adjacent_to_mover_at_actual_trigger_position(client, db_session, protection_battle,
        combat_server_dice, source, guard_x, expected):
    session, guard, combat, headers, _, _ = protection_battle
    body, _, _ = await prepare(db_session, protection_battle, source)
    combat.entity_positions = {**combat.entity_positions, guard.id: {'x': guard_x, 'y': 6}}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[4])
    reply = await client.post(f'/game/combat/{session.id}/move', headers=headers, json=body)
    assert reply.status_code == 200, reply.text
    assert reply.json()['pending_movement'] == expected
    assert bool(reply.json()['reaction_prompt']) == expected


@pytest.mark.parametrize('source', ['enemy_ready', 'character_ready'])
async def test_ranged_ready_keeps_ammo_and_help_until_protection_finishes(client, db_session,
        protection_battle, combat_server_dice, source):
    session, guard, combat, headers, _, ward = protection_battle
    body, source_id, actor = await prepare(db_session, protection_battle, source)
    bow = {'name': 'Shortbow', 'equipped': True, 'ammo': 3}
    if source == 'character_ready':
        actor.equipment = {'weapons': [bow]}
    else:
        actor = deepcopy(actor)
        actor.update(equipment={'weapons': [bow]}, actions=[{'name': 'Shortbow', 'type': 'ranged_attack',
            'required_weapon': 'Shortbow', 'damage_dice': '1d6', 'damage_type': 'piercing', 'attack_bonus': 5}])
        session.game_state = {**session.game_state, 'enemies': [actor]}
    combat.entity_positions = {**combat.entity_positions, source_id: {'x': 7, 'y': 8}}
    state = deepcopy(combat.turn_states[source_id])
    state['ready_action']['is_ranged'] = True
    state['being_helped'] = True
    combat.turn_states = {**combat.turn_states, source_id: state}
    ward.conditions = ['blinded']
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    first = (await client.post(url + '/move', headers=headers, json=body)).json()
    assert first['reaction_prompt']['resolution_stage'] == 'before_attack'
    await db_session.refresh(session)
    await db_session.refresh(combat)
    if source == 'character_ready': await db_session.refresh(actor)
    inventory = actor.equipment if source == 'character_ready' else session.game_state['enemies'][0]['equipment']
    assert inventory['weapons'][0]['ammo'] == 3 and combat.turn_states[source_id]['being_helped']
    combat_server_dice(d20=[18, 2], damage=[4])
    answer = choice(guard, combat, first['reaction_prompt'])
    reply = await client.post(url + '/reaction', headers=headers, json=answer)
    assert reply.status_code == 200, reply.text
    assert not reply.json()['pending_movement']
    final = reply.json()['movement_result']['ready_action_results'][0]['attack_result']
    assert final['d20'] == 18 and final.get('other_roll') is None
    assert final['protection']['protector_id'] == guard.id
    await db_session.refresh(session)
    if source == 'character_ready': await db_session.refresh(actor)
    inventory = actor.equipment if source == 'character_ready' else session.game_state['enemies'][0]['equipment']
    assert inventory['weapons'][0]['ammo'] == 2
    await db_session.refresh(combat)
    assert not combat.turn_states[source_id]['being_helped']
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == reply.json()


@pytest.mark.parametrize('source', ['opportunity', 'character_ready'])
@pytest.mark.parametrize('stage', ['before', 'after'])
async def test_guard_choice_attack_and_movement_commit_together(client, db_session,
        protection_battle, combat_server_dice, monkeypatch, source, stage):
    from services import state_revision_service as continuation
    session, guard, combat, headers, _, ward = protection_battle
    body, source_id, _ = await prepare(db_session, protection_battle, source)
    url = f'/game/combat/{session.id}'
    first = (await client.post(url + '/move', headers=headers, json=body)).json()
    answer = choice(guard, combat, first['reaction_prompt'])
    combat_server_dice(d20=[18, 18], damage=[4])
    original = continuation.commit_revisioned
    async def fail(db, session, **kwargs):
        if db.sync_session.info.get(continuation.COMBAT_BATCH_KEY):
            return await original(db, session, **kwargs)
        if stage == 'after': await original(db, session, **kwargs)
        raise RuntimeError('movement Protection commit fault')
    monkeypatch.setattr(continuation, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='movement Protection commit fault'):
        await client.post(url + '/reaction', headers=headers, json=answer)
    monkeypatch.setattr(continuation, 'commit_revisioned', original)
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    assert bool(combat.turn_states[guard.id].get('reaction_used')) == (stage == 'after')
    assert bool(combat.turn_states[source_id].get('reaction_used')) == (stage == 'after')
    assert (ward.hp_current < 30) == (stage == 'after')
    reply = await client.post(url + '/reaction', headers=headers, json=answer)
    assert reply.status_code == 200, reply.text
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == reply.json()
    final = (await client.post(url + '/move', headers=headers, json=body)).json()
    assert final['x'] == 8 and final['movement_used'] == 2
    attacks = final['opportunity_attacks'] if source == 'opportunity' else final['ready_action_results']
    assert len(attacks) == 1


async def test_source_loses_reaction_while_waiting_does_not_leave_move_stuck(client, db_session, protection_battle):
    session, guard, combat, headers, _, _ = protection_battle
    body, _, actor = await prepare(db_session, protection_battle, 'character_ready')
    url = f'/game/combat/{session.id}'
    first = (await client.post(url + '/move', headers=headers, json=body)).json()
    actor.conditions = ['incapacitated']
    await db_session.commit()
    reply = await client.post(url + '/reaction', headers=headers,
        json=choice(guard, combat, first['reaction_prompt'], 'decline'))
    assert reply.status_code == 200, reply.text
    assert not reply.json()['pending_movement'] and reply.json()['movement_result']['x'] == 8
    await db_session.refresh(combat)
    assert not combat.turn_states[actor.id].get('pending_movement_attack')
    assert not combat.turn_states[actor.id].get('reaction_used')


@pytest.mark.parametrize('source', ['opportunity', 'enemy_ready'])
async def test_airborne_move_protection_preserves_paid_distance(client, db_session, protection_battle,
        combat_server_dice, source):
    session, guard, combat, headers, _, ward = protection_battle
    body, _, _ = await prepare(db_session, protection_battle, source)
    ward.ability_scores = {**ward.ability_scores, 'str': 30}
    combat.entity_positions = {**combat.entity_positions, 'enemy': {'x': 7, 'y': 6},
        guard.id: {'x': 7, 'y': 4}}
    body.update(to_x=9, jump_mode='standing')
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/move', headers=headers, json=body)
    assert first.status_code == 200, first.text
    first = first.json()
    expected_paid = 2 if source == 'opportunity' else 1
    assert first['x'] == 6 + expected_paid and first['movement_used'] == expected_paid
    assert first['pending_movement'] and first['movement']['jump']['in_flight']
    combat_server_dice(d20=[18, 1], damage=[4])
    reply = await client.post(url + '/reaction', headers=headers, json=choice(guard, combat, first['reaction_prompt']))
    assert reply.status_code == 200, reply.text
    final = reply.json()['movement_result']
    assert not final['pending_movement'] and final['x'] == 9 and final['movement_used'] == 3
    assert final['movement']['jump']['landed']


async def test_two_owners_and_transferred_guard_complete_same_move(client, db_session, protection_battle,
        sample_user, combat_server_dice, monkeypatch):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.ws_manager import ws_manager
    session, guard, combat, host, _, ward = protection_battle
    body, _, _ = await prepare(db_session, protection_battle, 'opportunity')
    guest = User(id=str(uuid4()), username='movement-guest', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    ward.is_player, ward.user_id = True, guest.id
    set_character_control(session, ward, user_id=guest.id)
    ward.known_spells, ward.spell_slots = ['Shield'], {'1st': 2}
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=guard.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    url = f'/game/combat/{session.id}'
    reply = await client.post(url + '/move', headers=guest_headers, json=body)
    assert reply.status_code == 200, reply.text
    assert reply.json()['pending_movement'] and reply.json()['reaction_prompt'] is None
    snapshot = (await client.get(url, headers=host)).json()
    prompt = snapshot['turn_states'][guard.id]['pending_protection']
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert any('pending_protection' in str(data) for uid, data in events if uid == sample_user.id)
    assert all('pending_protection' not in str(data) for uid, data in events if uid == guest.id)
    assert all('pending_movement_attack' not in str(data) and 'pending_movement_continuation' not in str(data)
        for _, data in events)
    guard_body = choice(guard, combat, prompt)
    assert (await client.post(url + '/reaction', headers=guest_headers, json=guard_body)).status_code == 403
    combat_server_dice(d20=[12, 12], damage=[4])
    accepted = await client.post(url + '/reaction', headers=host, json=guard_body)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()['pending_movement'] and accepted.json()['reaction_prompt'] is None
    assert 'pending_attack_reaction' not in str(accepted.json())
    assert (await client.post(url + '/move', headers=host, json=body)).status_code == 403
    await db_session.refresh(session)
    set_character_control(session, guard, user_id=guest.id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=host, json=guard_body)).status_code == 403
    transferred = (await client.post(url + '/reaction', headers=guest_headers, json=guard_body)).json()
    prompt = transferred['reaction_prompt']
    assert prompt['reactor_character_id'] == ward.id
    shield = choice(ward, combat, prompt, 'shield')
    result = await client.post(url + '/reaction', headers=guest_headers, json=shield)
    assert result.status_code == 200, result.text
    final = (await client.post(url + '/move', headers=guest_headers, json=body)).json()
    replay = (await client.post(url + '/reaction', headers=guest_headers, json=guard_body)).json()
    assert final['x'] == 8 and final['movement_used'] == 2
    assert replay['movement_result'] == final and not replay['pending_movement'] and not replay['reaction_prompt']


async def test_ready_retaliation_save_preserves_protection_and_move_receipts(client, db_session,
        protection_battle, combat_server_dice):
    from services.combat_temporary_hp_service import apply_armor_of_agathys_to_character
    session, guard, combat, headers, _, ward = protection_battle
    body, _, actor = await prepare(db_session, protection_battle, 'character_ready')
    actor.level, actor.concentration = 9, 'Web'
    actor.derived = {**calc_derived('Fighter', 9, actor.ability_scores), 'hp_max': 30}
    actor.class_resources = {'indomitable_remaining': 1}
    set_character_control(session, actor, user_id=session.user_id)
    apply_armor_of_agathys_to_character(ward, spell_level=1)
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    first = (await client.post(url + '/move', headers=headers, json=body)).json()
    assert first['reaction_prompt']['trigger'] == 'readied_attack'
    ready = await client.post(url + '/reaction', headers=headers, json={
        'character_id': actor.id, 'combat_id': combat.id, 'reaction_type': 'ready_attack',
        'target_id': ward.id, 'pending_reaction_id': first['reaction_prompt']['pending_reaction_id']})
    assert ready.status_code == 200, ready.text
    first = ready.json()
    guard_body = choice(guard, combat, first['reaction_prompt'])
    combat_server_dice(d20=[18, 18, 1], damage=[4])
    accepted = await client.post(url + '/reaction', headers=headers, json=guard_body)
    assert accepted.status_code == 200, accepted.text
    prompt = accepted.json()['reaction_prompt']
    assert prompt['trigger'] == 'failed_saving_throw' and prompt['reactor_character_id'] == actor.id
    await db_session.refresh(actor)
    await db_session.refresh(ward)
    ward_hp = ward.hp_current
    assert actor.hp_current == 25 and ward_hp < 30
    combat_server_dice(d20=[20], damage=[4])
    answer = choice(actor, combat, prompt, 'indomitable')
    reply = await client.post(url + '/reaction', headers=headers, json=answer)
    assert reply.status_code == 200, reply.text
    assert reply.json()['movement_result']['x'] == 8
    replay = (await client.post(url + '/reaction', headers=headers, json=guard_body)).json()
    assert not replay['pending_movement'] and not replay['reaction_prompt']
    await db_session.refresh(actor)
    await db_session.refresh(ward)
    assert actor.hp_current == 25 and actor.concentration == 'Web'
    assert actor.class_resources['indomitable_remaining'] == 0 and ward.hp_current == ward_hp


async def test_two_protectors_then_defense_refresh_all_guard_choices(client, db_session, protection_battle,
        combat_server_dice):
    session, guard, combat, headers, _, ward = protection_battle
    body, _, _ = await prepare(db_session, protection_battle, 'opportunity')
    second = Character(id=str(uuid4()), session_id=session.id, name='Second shield', race='Human',
        char_class='Fighter', level=3, fighting_style='Protection', hp_current=30,
        ability_scores=deepcopy(guard.ability_scores), derived=deepcopy(guard.derived),
        equipment=deepcopy(guard.equipment), conditions=[], is_player=False)
    db_session.add(second)
    await db_session.flush()
    set_character_control(session, second, user_id=session.user_id)
    session.game_state = {**session.game_state, 'companion_ids': [ward.id, second.id]}
    combat.turn_order = [*combat.turn_order, {'character_id': second.id, 'name': second.name}]
    combat.entity_positions = {**combat.entity_positions, second.id: {'x': 7, 'y': 6}}
    ward.known_spells, ward.spell_slots = ['Shield'], {'1st': 2}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    first = (await client.post(url + '/move', headers=headers, json=body)).json()
    decline = choice(guard, combat, first['reaction_prompt'], 'decline')
    next_guard = await client.post(url + '/reaction', headers=headers, json=decline)
    assert next_guard.status_code == 200, next_guard.text
    prompt = next_guard.json()['reaction_prompt']
    assert prompt['reactor_character_id'] == second.id
    protect = choice(second, combat, prompt)
    combat_server_dice(d20=[12, 12], damage=[4])
    next_defense = await client.post(url + '/reaction', headers=headers, json=protect)
    assert next_defense.status_code == 200, next_defense.text
    shield = choice(ward, combat, next_defense.json()['reaction_prompt'], 'shield')
    final = await client.post(url + '/reaction', headers=headers, json=shield)
    assert final.status_code == 200, final.text
    for previous in [decline, protect]:
        replay = (await client.post(url + '/reaction', headers=headers, json=previous)).json()
        assert not replay['pending_movement'] and not replay['reaction_prompt']
        assert replay['movement_result'] == final.json()['movement_result']


@pytest.mark.parametrize('first_choice', ['protection', 'decline'])
async def test_two_threats_do_not_share_protection_or_replay_completed_attacks(client, db_session,
        protection_battle, combat_server_dice, first_choice):
    session, guard, combat, headers, _, ward = protection_battle
    body, _, _ = await prepare(db_session, protection_battle, 'opportunity')
    second = {**deepcopy(session.game_state['enemies'][0]), 'id': 'second', 'name': 'Second threat'}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], second]}
    combat.entity_positions = {**combat.entity_positions, 'second': {'x': 5, 'y': 6}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    first = (await client.post(url + '/move', headers=headers, json=body)).json()
    combat_server_dice(d20=[18, 1, 18] if first_choice == 'protection' else [18], damage=[4])
    answer = choice(guard, combat, first['reaction_prompt'], first_choice)
    reply = await client.post(url + '/reaction', headers=headers, json=answer)
    assert reply.status_code == 200, reply.text
    if first_choice == 'decline':
        prompt = reply.json()['reaction_prompt']
        assert prompt['attacker_id'] == 'second' and prompt['pending_reaction_id'] != first['reaction_prompt']['pending_reaction_id']
        combat_server_dice(d20=[18, 1], damage=[4])
        reply = await client.post(url + '/reaction', headers=headers, json=choice(guard, combat, prompt))
        assert reply.status_code == 200, reply.text
    final = reply.json()['movement_result']
    assert not final['pending_movement'] and final['movement_used'] == 2
    attacks = final['opportunity_attacks']
    assert len(attacks) == 2
    assert [bool(entry['attack_result'].get('protection')) for entry in attacks] == (
        [True, False] if first_choice == 'protection' else [False, True])
    await db_session.refresh(ward)
    assert ward.hp_current == 26
    replay = (await client.post(url + '/reaction', headers=headers, json=answer)).json()
    assert not replay['pending_movement'] and replay['movement_result'] == final


async def test_evasive_die_is_paid_once_across_third_party_protection(client, db_session,
        protection_battle, combat_server_dice):
    from services.dnd_rules import get_effective_derived
    session, guard, combat, headers, _, ward = protection_battle
    body, _, _ = await prepare(db_session, protection_battle, 'opportunity')
    ward.level, ward.subclass = 10, 'Battle Master'
    ward.class_resources = {'maneuvers_known': ['evasive'], 'superiority_dice_remaining': 3}
    ward.derived = {**calc_derived('Fighter', 10, ward.ability_scores, 'Battle Master'), 'hp_max': 30, 'ac': 14}
    body['evasive_footwork'] = True
    await db_session.commit()
    base_ac = get_effective_derived(ward)['ac']
    combat_server_dice(d20=[12], damage=[3])
    url = f'/game/combat/{session.id}'
    first = (await client.post(url + '/move', headers=headers, json=body)).json()
    assert first['movement']['evasive_footwork']['total'] == 3
    combat_server_dice(d20=[12, 12], damage=[4])
    reply = await client.post(url + '/reaction', headers=headers, json=choice(guard, combat, first['reaction_prompt']))
    assert reply.status_code == 200, reply.text
    final = reply.json()['movement_result']
    assert final['movement']['evasive_footwork']['total'] == 3
    assert final['opportunity_attacks'][0]['attack_result']['target_ac'] == base_ac + 3
    await db_session.refresh(ward)
    assert ward.class_resources['superiority_dice_remaining'] == 2 and get_effective_derived(ward)['ac'] == base_ac
