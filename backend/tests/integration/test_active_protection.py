"""Real two-step attack, third-party Protection and command recovery."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_protection_style import protection_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def active_battle(db_session, protection_battle, monkeypatch):
    session, guard, combat, headers, _, ward = protection_battle
    actor = Character(id=str(uuid4()), session_id=session.id, name='Active fighter', race='Human',
        char_class='Fighter', level=5, ability_scores=deepcopy(guard.ability_scores),
        derived={**calc_derived('Fighter', 5, guard.ability_scores), 'hp_max': 30}, hp_current=30,
        equipment={'weapons': [{'name': 'Longsword', 'equipped': True}]},
        is_player=False, conditions=[], class_resources={})
    db_session.add(actor)
    await db_session.flush()
    set_character_control(session, actor, user_id=session.user_id)
    combat.turn_order = [*combat.turn_order, {'character_id': actor.id, 'name': actor.name}]
    combat.current_turn_index = 3
    combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 7, 'y': 5}}
    session.game_state = {**session.game_state, 'companion_ids': [ward.id, actor.id]}
    import api.combat.attack_rolls as endpoint
    monkeypatch.setattr(endpoint, 'narrate_action', AsyncMock(return_value=None))
    await db_session.commit()
    body = {'request_id': str(uuid4()), 'combat_id': combat.id, 'expected_turn_token': f'1:3:{actor.id}',
        'entity_id': actor.id, 'target_id': ward.id, 'action_type': 'melee'}
    return session, guard, combat, headers, ward, actor, body


def choice(guard, combat, prompt, kind='protection'):
    return {'character_id': guard.id, 'combat_id': combat.id, 'reaction_type': kind,
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': prompt['attacker_id']}


@pytest.mark.parametrize('mode', ['use', 'decline', 'advantage', 'ranged', 'unarmed'])
async def test_attack_declaration_survives_reload_and_guard_does_not_roll_damage(client, db_session,
        active_battle, combat_server_dice, monkeypatch, mode):
    import services.combat_attack_prepare_service as prepare
    session, guard, combat, headers, ward, actor, body = active_battle
    if mode == 'advantage': ward.conditions = ['restrained']
    if mode == 'ranged':
        actor.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 3}]}
        combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 9, 'y': 5}}
        body['action_type'] = 'ranged'
    if mode == 'unarmed': actor.equipment = {}
    await db_session.commit()
    original = prepare.prepare_attack_roll
    rolled = Mock()
    async def observing(*args, **kwargs):
        def roll(**params):
            rolled(params)
            return prepare.roll_attack(**params)
        return await original(*args, **kwargs, roll_attack_func=roll)
    monkeypatch.setattr('api.combat.attack_rolls.prepare_attack_roll', observing)
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert first.status_code == 200, first.text
    first = first.json()
    assert first['awaiting_attack'] and first['pending_save'] and rolled.call_count == 0
    assert not first.get('pending_attack_id') and first['dice_result']['attack'] == {}
    await db_session.refresh(combat)
    assert combat.turn_states[actor.id].get('attacks_made', 0) == 0
    assert not combat.turn_states[guard.id].get('reaction_used')
    snapshot = (await client.get(url, headers=headers)).json()
    assert 'pending_attack_declaration' not in str(snapshot)
    assert snapshot['turn_states'][actor.id]['pending_attack_intent']['request_id'] == body['request_id']
    assert snapshot['turn_states'][guard.id]['pending_protection'] == first['reaction_prompt']
    assert (await client.post(url + '/attack-roll', headers=headers, json=body)).json() == first
    assert (await client.post(url + '/attack-roll', headers=headers, json={**body, 'request_id': 'other'})).status_code == 409
    reaction = choice(guard, combat, first['reaction_prompt'], 'decline' if mode == 'decline' else 'protection')
    combat_server_dice(d20=[18, 16], damage=[4])
    replies = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=reaction) for _ in range(2)))
    assert all(item.status_code == 200 for item in replies), [item.text for item in replies]
    assert replies[0].json() == replies[1].json()
    assert replies[0].json()['attack_roll_resumed'] and not replies[0].json()['pending_save']
    assert replies[0].json()['combat_revision'] == first['combat_revision'] + 1
    assert rolled.call_count == 1
    rolled_result = (await client.post(url + '/attack-roll', headers=headers, json=body)).json()
    assert rolled_result['hit'] and not rolled_result['awaiting_attack']
    assert rolled_result['d20'] == (18 if mode in {'decline', 'advantage'} else 16)
    assert bool(rolled_result['dice_result']['attack'].get('protection')) == (mode != 'decline')
    await db_session.refresh(ward)
    assert ward.hp_current == 30
    await db_session.refresh(actor)
    if mode == 'ranged': assert actor.equipment['weapons'][0]['ammo'] == 2
    final = await client.post(url + '/damage-roll', headers=headers, json={'pending_attack_id': rolled_result['pending_attack_id']})
    assert final.status_code == 200, final.text
    assert final.json()['total_damage'] > 0
    assert (await client.post(url + '/damage-roll', headers=headers, json={'pending_attack_id': rolled_result['pending_attack_id']})).json() == final.json()
    await db_session.refresh(combat)
    assert combat.turn_states[actor.id]['attacks_made'] == 1
    assert bool(combat.turn_states[guard.id].get('reaction_used')) == (mode != 'decline')
    assert 'pending_attack_declaration' not in str(combat.turn_states)


@pytest.mark.parametrize('invalid', ['range', 'ammo', 'lucky', 'bardic'])
async def test_invalid_declarations_do_not_offer_guard(client, db_session, active_battle, invalid):
    session, guard, combat, headers, ward, actor, body = active_battle
    if invalid == 'range': combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 9, 'y': 5}}
    if invalid == 'ammo':
        actor.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 0}]}
        body.update(action_type='ranged', weapon_name='Longbow')
    if invalid == 'lucky': body['use_lucky'] = True
    if invalid == 'bardic': body['use_bardic_inspiration'] = True
    await db_session.commit()
    reply = await client.post(f'/game/combat/{session.id}/attack-roll', headers=headers, json=body)
    assert reply.status_code == 400, reply.text
    await db_session.refresh(combat)
    assert not combat.turn_states.get(guard.id, {}).get('pending_protection')
    assert not combat.turn_states.get(actor.id, {}).get('pending_attack_declaration')


async def test_invalidated_source_cancels_without_spending_attack(client, db_session, active_battle):
    session, guard, combat, headers, ward, actor, body = active_battle
    url = f'/game/combat/{session.id}'
    first = (await client.post(url + '/attack-roll', headers=headers, json=body)).json()
    actor.conditions = ['incapacitated']
    await db_session.commit()
    reply = await client.post(url + '/reaction', headers=headers, json=choice(guard, combat, first['reaction_prompt'], 'decline'))
    assert reply.status_code == 200, reply.text
    assert reply.json()['attack_roll_resumed'] and not reply.json().get('dice_roll')
    original = (await client.post(url + '/attack-roll', headers=headers, json=body)).json()
    assert original['resolution'] == 'interrupted' and not original['awaiting_attack']
    await db_session.refresh(combat)
    assert combat.turn_states[actor.id].get('attacks_made', 0) == 0


@pytest.mark.parametrize('stage', ['before', 'after'])
@pytest.mark.parametrize('phase', ['declaration', 'choice'])
async def test_commit_loss_retries_original_declaration_and_choice(client, db_session, active_battle,
        combat_server_dice, monkeypatch, stage, phase):
    import services.combat_active_protection_service as protection
    from services.state_revision_service import COMBAT_BATCH_KEY
    session, guard, combat, headers, ward, actor, body = active_battle
    actor.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 3}]}
    body['action_type'] = 'ranged'
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    if phase == 'choice':
        first = (await client.post(url + '/attack-roll', headers=headers, json=body)).json()
        request, suffix = choice(guard, combat, first['reaction_prompt']), '/reaction'
    else: request, suffix = body, '/attack-roll'
    original = protection.commit_revisioned
    async def fail(db, session, **kwargs):
        if db.sync_session.info.get(COMBAT_BATCH_KEY):
            return await original(db, session, **kwargs)
        if stage == 'after': await original(db, session, **kwargs)
        raise RuntimeError('active Protection commit fault')
    monkeypatch.setattr(protection, 'commit_revisioned', fail)
    combat_server_dice(d20=[18, 16], damage=[4])
    with pytest.raises(RuntimeError, match='active Protection commit fault'):
        await client.post(url + suffix, headers=headers, json=request)
    monkeypatch.setattr(protection, 'commit_revisioned', original)
    await db_session.refresh(combat)
    await db_session.refresh(actor)
    was_rolled = phase == 'choice' and stage == 'after'
    assert actor.equipment['weapons'][0]['ammo'] == (2 if was_rolled else 3)
    assert combat.turn_states.get(actor.id, {}).get('attacks_made', 0) == int(was_rolled)
    retry = await client.post(url + suffix, headers=headers, json=request)
    assert retry.status_code == 200, retry.text
    assert (await client.post(url + suffix, headers=headers, json=request)).json() == retry.json()
    if phase == 'declaration':
        reply = await client.post(url + '/reaction', headers=headers, json=choice(guard, combat, retry.json()['reaction_prompt']))
        assert reply.status_code == 200, reply.text
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.equipment['weapons'][0]['ammo'] == 2
    assert combat.turn_states[actor.id]['attacks_made'] == 1


async def test_multiple_guards_decline_then_use_refreshes_all_receipts(client, db_session, active_battle):
    session, guard, combat, headers, ward, actor, body = active_battle
    other = Character(id=str(uuid4()), session_id=session.id, name='Other guard', race='Human',
        char_class='Fighter', level=3, fighting_style='Protection', ability_scores=deepcopy(guard.ability_scores),
        hp_current=30, derived=deepcopy(guard.derived), equipment=deepcopy(guard.equipment), conditions=[], class_resources={})
    db_session.add(other)
    await db_session.flush()
    set_character_control(session, other, user_id=session.user_id)
    combat.turn_order = [*combat.turn_order, {'character_id': other.id, 'name': other.name}]
    combat.entity_positions = {**combat.entity_positions, other.id: {'x': 5, 'y': 6}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    first = (await client.post(url + '/attack-roll', headers=headers, json=body)).json()
    decline = choice(guard, combat, first['reaction_prompt'], 'decline')
    second = await client.post(url + '/reaction', headers=headers, json=decline)
    assert second.status_code == 200, second.text
    assert second.json()['awaiting_attack']
    prompt = second.json()['reaction_prompt']
    assert prompt['reactor_character_id'] == other.id
    root = (await client.post(url + '/attack-roll', headers=headers, json=body)).json()
    assert root['reaction_prompt'] == prompt
    third = await client.post(url + '/reaction', headers=headers, json=choice(other, combat, prompt))
    assert third.status_code == 200, third.text
    old = (await client.post(url + '/reaction', headers=headers, json=decline)).json()
    assert old['reaction_prompt'] is None and old['attack_roll_resumed'] and not old['awaiting_attack']
    await db_session.refresh(combat)
    assert not combat.turn_states[guard.id].get('reaction_used') and combat.turn_states[other.id]['reaction_used']


@pytest.mark.parametrize('mode', ['offhand', 'war_magic', 'surge', 'lunging', 'precision'])
async def test_protected_attack_preserves_fighter_action_and_maneuver_choices(client, db_session,
        active_battle, combat_server_dice, mode):
    session, guard, combat, headers, ward, actor, body = active_battle
    if mode == 'offhand':
        actor.equipment = {'weapons': [{'name': 'Shortsword', 'equipped': True}, {'name': 'Dagger', 'equipped': True}]}
        combat.turn_states = {actor.id: {'action_used': True, 'attacks_made': 1, 'attacks_max': 2,
            'offhand_weapons': [deepcopy(actor.equipment['weapons'][1])]}}
        body.update(is_offhand=True, weapon_name='Dagger')
    if mode == 'war_magic':
        actor.level, actor.subclass = 7, 'Eldritch Knight'
        actor.derived = calc_derived('Fighter', 7, actor.ability_scores, 'Eldritch Knight')
        combat.turn_states = {actor.id: {'action_used': True, 'war_magic_ready': True}}
        body['use_war_magic'] = True
    if mode == 'surge':
        combat.turn_states = {actor.id: {'action_used': True, 'attacks_made': 2, 'attacks_max': 2,
            'additional_actions_remaining': 0}}
        actor.class_resources = {'action_surge_remaining': 1}
    if mode in {'lunging', 'precision'}:
        actor.subclass = 'Battle Master'
        actor.class_resources = {'superiority_dice_remaining': 4, 'maneuvers_known': [mode]}
        if mode == 'precision': ward.derived = {**ward.derived, 'ac': 20}
        if mode == 'lunging':
            body['maneuver'] = mode
            combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 8, 'y': 5}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    if mode == 'surge':
        surge = await client.post(url + '/class-feature', headers=headers, json={
            'request_id': str(uuid4()), 'combat_id': combat.id, 'entity_id': actor.id,
            'expected_turn_token': body['expected_turn_token'], 'feature_name': 'action_surge'})
        assert surge.status_code == 200, surge.text
    first = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert first.json()['awaiting_attack']
    combat_server_dice(d20=[9, 8] if mode == 'precision' else [18, 16], damage=[4])
    reply = await client.post(url + '/reaction', headers=headers, json=choice(guard, combat, first.json()['reaction_prompt']))
    assert reply.status_code == 200, reply.text
    root = (await client.post(url + '/attack-roll', headers=headers, json=body)).json()
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    state = combat.turn_states[actor.id]
    if mode in {'offhand', 'war_magic'}:
        assert state['bonus_action_used']
        assert state.get('attacks_made', 0) == (1 if mode == 'offhand' else 0)
    if mode == 'lunging': assert actor.class_resources['superiority_dice_remaining'] == 3
    if mode == 'surge': assert state['attacks_made'] == 1
    if mode == 'precision':
        assert root['pending_maneuver'] and not root['hit']
        assert actor.class_resources['superiority_dice_remaining'] == 4
        reply = await client.post(url + '/reaction', headers=headers, json={
            'character_id': actor.id, 'combat_id': combat.id, 'reaction_type': 'precision_attack',
            'pending_reaction_id': root['reaction_prompt']['pending_reaction_id'], 'target_id': ward.id})
        assert reply.status_code == 200, reply.text
        await db_session.refresh(actor)
        assert actor.class_resources['superiority_dice_remaining'] == 3
        saved = (await client.post(url + '/attack-roll', headers=headers, json=body)).json()
        assert saved['attack_maneuver_resolved']


async def test_legacy_action_waits_and_retries_same_attack(client, db_session, active_battle):
    session, guard, combat, headers, ward, actor, body = active_battle
    body = {key: value for key, value in body.items() if key != 'action_type'}
    body['action_text'] = '攻击'
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/action', headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert first.json()['awaiting_attack'] and not first.json()['attack_result']
    reply = await client.post(url + '/reaction', headers=headers, json=choice(guard, combat, first.json()['reaction_prompt'], 'decline'))
    assert reply.status_code == 200, reply.text
    final = await client.post(url + '/action', headers=headers, json=body)
    assert final.status_code == 200, final.text
    assert not final.json()['awaiting_attack'] and final.json()['damage'] > 0
    await db_session.refresh(combat)
    assert combat.turn_states[actor.id]['attacks_made'] == 1


async def test_control_transfer_keeps_guard_private_and_damage_with_current_attacker(client, db_session,
        active_battle, sample_user, monkeypatch, combat_server_dice):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.ws_manager import ws_manager
    session, guard, combat, host, ward, actor, body = active_battle
    guest = User(id=str(uuid4()), username='active-guest', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    actor.is_player, actor.user_id = True, guest.id
    set_character_control(session, actor, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=guard.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=actor.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/attack-roll', headers=guest_headers, json=body)
    assert first.status_code == 200, first.text
    assert first.json()['awaiting_attack'] and first.json()['reaction_prompt'] is None
    snapshot = (await client.get(url, headers=host)).json()
    assert 'pending_attack_intent' not in snapshot['turn_states'][actor.id]
    from api.combat._shared import _project_turn_states_for_viewer
    own = (await client.get(url, headers=guest_headers)).json()
    reprojected = _project_turn_states_for_viewer(own['turn_states'], viewer_character_id={guard.id})
    assert 'pending_attack_intent' not in reprojected[actor.id]
    prompt = snapshot['turn_states'][guard.id]['pending_protection']
    answer = choice(guard, combat, prompt)
    assert (await client.post(url + '/reaction', headers=guest_headers, json=answer)).status_code == 403
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all('pending_attack_declaration' not in str(data) for _, data in events)
    assert all('pending_protection' not in str(data) for uid, data in events if uid == guest.id)
    # Both owners change before the choice: the old guard cannot answer, and the
    # new guard cannot alter or complete damage for the other player's attack.
    await db_session.refresh(session)
    set_character_control(session, guard, user_id=guest.id)
    set_character_control(session, actor, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=host, json=answer)).status_code == 403
    combat_server_dice(d20=[18, 16], damage=[4])
    accepted = await client.post(url + '/reaction', headers=guest_headers, json=answer)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()['attack_roll_resumed']
    assert (await client.post(url + '/attack-roll', headers=guest_headers, json=body)).status_code == 403
    root = (await client.post(url + '/attack-roll', headers=host, json=body)).json()
    damage_body = {'pending_attack_id': root['pending_attack_id']}
    assert (await client.post(url + '/damage-roll', headers=guest_headers, json=damage_body)).status_code == 403
    final = await client.post(url + '/damage-roll', headers=host, json=damage_body)
    assert final.status_code == 200, final.text
    assert (await client.post(url + '/reaction', headers=guest_headers, json=answer)).json() == accepted.json()


@pytest.mark.parametrize('resource', ['help', 'lucky', 'bardic', 'ai_guard'])
async def test_attack_resources_wait_for_guard_then_pay_once(client, db_session, active_battle,
        combat_server_dice, resource):
    session, guard, combat, headers, ward, actor, body = active_battle
    if resource == 'help': combat.turn_states = {actor.id: {'being_helped': True}}
    if resource == 'lucky':
        actor.class_resources = {'lucky_points_remaining': 2}
        body['use_lucky'] = True
    if resource == 'bardic':
        actor.class_resources = {'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1}}
        body['use_bardic_inspiration'] = True
    if resource == 'ai_guard': set_character_control(session, guard, user_id=None)
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[18, 16, 19], damage=[4])
    first = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert first.status_code == 200, first.text
    if resource == 'ai_guard':
        assert not first.json()['awaiting_attack'] and first.json()['dice_result']['attack']['protection']['automatic']
    else:
        assert first.json()['awaiting_attack']
        await db_session.refresh(actor)
        await db_session.refresh(combat)
        if resource == 'help': assert combat.turn_states[actor.id]['being_helped']
        if resource == 'lucky': assert actor.class_resources['lucky_points_remaining'] == 2
        if resource == 'bardic': assert actor.class_resources['bardic_inspiration']['uses_remaining'] == 1
        reply = await client.post(url + '/reaction', headers=headers, json=choice(guard, combat, first.json()['reaction_prompt']))
        assert reply.status_code == 200, reply.text
    root = (await client.post(url + '/attack-roll', headers=headers, json=body)).json()
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    if resource == 'help':
        assert not combat.turn_states[actor.id]['being_helped']
        assert root['d20'] == 18 and root['other_roll'] is None
    if resource == 'lucky': assert actor.class_resources['lucky_points_remaining'] == 1
    if resource == 'bardic': assert actor.class_resources['bardic_inspiration']['uses_remaining'] == 0
    assert combat.turn_states[actor.id]['attacks_made'] == 1
