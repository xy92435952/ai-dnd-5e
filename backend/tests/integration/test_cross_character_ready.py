"""Two human controllers complete one saved movement and its retaliation saves."""
from copy import deepcopy
from uuid import uuid4

import pytest
from tests.ready_trigger_helpers import post_with_ready_release

from api.auth import create_token
from services.combat_absorb_elements_service import apply_absorb_elements_state
from models import Character, SessionMember, User
from services.combat_move_continuation_service import PENDING_MOVE
from services.combat_ready_action_service import build_ready_attack_payload
from services.dnd_rules import calc_derived, get_effective_derived
from tests.integration.test_ready_incoming_reactions import incoming_battle, prepare_ready  # noqa: F401
from tests.integration.test_movement_incoming_reactions import choice

pytestmark = pytest.mark.integration


@pytest.fixture
async def cross_ready(db_session, incoming_battle, sample_user):
    session, hero, combat, host_headers, _ = incoming_battle
    body = await prepare_ready(db_session, incoming_battle)
    guest = User(id=str(uuid4()), username='ready-guest', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    attacker = Character(id=str(uuid4()), user_id=guest.id, session_id=session.id, name='Guest knight',
        char_class='Fighter', subclass='Eldritch Knight', race='Human', level=10, hp_current=30,
        ability_scores=deepcopy(hero.ability_scores),
        derived={**calc_derived('Fighter', 10, hero.ability_scores, 'Eldritch Knight'), 'hp_max': 30, 'resistances': ['cold']},
        is_player=True, conditions=[], condition_durations={}, concentration='Bless',
        equipment={'weapons': [{'name': 'Javelin', 'equipped': True}]}, class_resources={'indomitable_remaining': 1})
    db_session.add(attacker)
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=attacker.id, role='player')])
    session.game_state = {**session.game_state, 'companion_ids': [attacker.id]}
    hero.class_resources = {**hero.class_resources, 'temporary_hp': 5, 'temporary_hp_source': 'armor_of_agathys',
        'armor_of_agathys_active': True, 'armor_of_agathys_damage': 5}
    combat.turn_order = [*combat.turn_order, {'character_id': attacker.id, 'name': attacker.name, 'is_player': True, 'is_enemy': False}]
    combat.entity_positions = {**combat.entity_positions, attacker.id: {'x': 5, 'y': 4}}
    combat.turn_states = {**combat.turn_states, 'enemy': {}, attacker.id: {'action_used': True,
        'attacks_made': 2, 'attacks_max': 2, 'ready_action': build_ready_attack_payload(actor_id=attacker.id,
            actor_name=attacker.name, target_id=hero.id, target_name=hero.name, trigger_match='enters_reach')}}
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    return session, hero, attacker, combat, body, host_headers, guest_headers


@pytest.mark.parametrize('kind', ['indomitable', 'decline', 'two_saves', 'cold_immune', 'downed', 'no_defense'])
async def test_retaliation_save_owned_by_attacker_resumes_other_players_move(client, db_session, cross_ready, combat_server_dice, kind):
    session, hero, attacker, combat, body, host, guest = cross_ready
    if kind == 'two_saves':
        hero.concentration = 'Bless'
        hero.class_resources = {**hero.class_resources, 'temporary_hp': 1}
    if kind == 'cold_immune': attacker.derived = {**attacker.derived, 'immunities': ['cold']}
    if kind == 'downed': attacker.hp_current = 1
    if kind == 'no_defense': hero.class_resources = {**hero.class_resources, 'superiority_dice_remaining': 0}
    await db_session.commit()
    combat_server_dice(d20=[19, 1], damage=[3])
    url = f'/game/combat/{session.id}'
    first_response = await post_with_ready_release(client, url, '/move', headers=host, ready_headers=guest, json=body)
    assert first_response.status_code == 200, first_response.text
    first = first_response.json()
    assert first['pending_movement'] and first['x'] == 6
    assert (await client.post(url + '/move', headers=guest, json=body)).status_code == 403
    if kind != 'no_defense':
        decision = choice(hero, combat, first['reaction_prompt'], 'decline' if kind == 'two_saves' else 'parry')
        assert (await client.post(url + '/reaction', headers=guest, json=decision)).status_code == 403
        combat_server_dice(d20=[1], damage=[10])
        resolved = await client.post(url + '/reaction', headers=host, json=decision)
        assert resolved.status_code == 200, resolved.text
        result = resolved.json()
    else:
        result = first
        assert first['reaction_prompt'] is None  # Guest's save is not the mover's choice.
    await db_session.refresh(attacker)
    assert attacker.hp_current == (30 if kind == 'cold_immune' else 0 if kind == 'downed' else 28)
    await db_session.refresh(combat)
    assert combat.turn_states[attacker.id]['reaction_used']
    assert combat.turn_states[attacker.id]['attacks_made'] == 2
    if kind in {'cold_immune', 'downed'}:
        assert not result['pending_movement']
        assert PENDING_MOVE not in combat.turn_states[hero.id]
        return
    assert result['pending_movement'] and result['pending_save']
    if kind == 'two_saves':
        hero_prompt = (await client.get(url, headers=host)).json()['turn_states'][hero.id]['pending_indomitable']
        combat_server_dice(d20=[20], damage=[1])
        hero_done = await client.post(url + '/reaction', headers=host, json=choice(hero, combat, hero_prompt, 'indomitable'))
        assert hero_done.status_code == 200, hero_done.text
        assert hero_done.json()['pending_movement'] and hero_done.json()['reaction_prompt'] is None
    else:
        assert result['reaction_prompt'] is None
    host_snapshot = (await client.get(url, headers=host)).json()
    guest_snapshot = (await client.get(url, headers=guest)).json()
    assert 'pending_indomitable' not in host_snapshot['turn_states'][attacker.id]
    prompt = guest_snapshot['turn_states'][attacker.id]['pending_indomitable']
    assert 'continuation' not in prompt
    await db_session.refresh(combat)
    private = combat.turn_states[attacker.id]['pending_indomitable']['continuation']['pending_hit']
    assert private['movement_owner_id'] == hero.id
    assert private['is_attack'] is False
    answer = choice(attacker, combat, prompt, 'decline' if kind == 'decline' else 'indomitable')
    assert (await client.post(url + '/reaction', headers=host, json=answer)).status_code == 403
    combat_server_dice(d20=[20], damage=[1])
    done_response = await client.post(url + '/reaction', headers=guest, json=answer)
    assert done_response.status_code == 200, done_response.text
    done = done_response.json()
    assert not done['pending_movement'] and done['entity_positions'][hero.id] == {'x': 6, 'y': 5}
    assert done['movement_result']['movement_used'] == 1
    assert PENDING_MOVE not in str(done)
    assert 'pending_indomitable' not in str(done['movement_result']['ready_action_results'])
    returned = done['movement_result']['ready_action_results'][-1]['incoming_attack']['target_state']['retaliation']
    assert returned['concentration_check']['broke'] == (kind == 'decline')
    assert returned['target_state']['concentration'] == (None if kind == 'decline' else 'Bless')
    assert (await client.post(url + '/reaction', headers=guest, json=answer)).json() == done
    assert (await client.post(url + '/reaction', headers=host, json=answer)).status_code == 403
    moved = (await post_with_ready_release(client, url, '/move', headers=host, ready_headers=guest, json=body)).json()
    assert not moved['pending_movement'] and moved['x'] == 6 and moved['movement_used'] == 1
    assert 'pending_indomitable' not in str(moved['ready_action_results'])
    await db_session.refresh(attacker)
    await db_session.refresh(combat)
    assert attacker.hp_current == 28 and attacker.concentration == (None if kind == 'decline' else 'Bless')
    assert attacker.class_resources['indomitable_remaining'] == (1 if kind == 'decline' else 0)
    assert PENDING_MOVE not in combat.turn_states[hero.id]


async def test_shield_blocks_character_hit_before_armor_or_eldritch_strike_and_retains_absorb_rider(client, db_session, cross_ready, combat_server_dice):
    session, hero, attacker, combat, body, host, guest = cross_ready
    hero.known_spells, hero.spell_slots = ['Shield'], {'1st': 1}
    apply_absorb_elements_state(attacker, 'cold', 1, combat=combat)
    await db_session.commit()
    d20 = get_effective_derived(hero)['ac'] + 2 - get_effective_derived(attacker)['attack_bonus']
    combat_server_dice(d20=[d20], damage=[3])
    url = f'/game/combat/{session.id}'
    first = (await post_with_ready_release(client, url, '/move', headers=host, ready_headers=guest, json=body)).json()
    assert first['pending_movement']
    await db_session.refresh(attacker)
    assert attacker.class_resources.get('absorb_elements') and not attacker.condition_durations.get('eldritch_strike_targets')
    decision = choice(hero, combat, first['reaction_prompt'], 'shield')
    response = await client.post(url + '/reaction', headers=host, json=decision)
    assert response.status_code == 200, response.text
    assert response.json()['reaction_effect']['incoming_attack']['hit_blocked']
    assert not response.json()['pending_movement']
    await db_session.refresh(attacker)
    await db_session.refresh(hero)
    assert hero.hp_current == 30 and hero.class_resources['temporary_hp'] == 5
    assert attacker.hp_current == 30 and attacker.class_resources.get('absorb_elements')
    assert not attacker.condition_durations.get('eldritch_strike_targets')


async def pause_on_guest_save(client, db_session, fixture, dice):
    session, hero, attacker, combat, body, host, guest = fixture
    url = f'/game/combat/{session.id}'
    dice(d20=[19], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=host, ready_headers=guest, json=body)
    assert first.status_code == 200, first.text
    dice(d20=[1], damage=[10])
    second = await client.post(url + '/reaction', headers=host,
        json=choice(hero, combat, first.json()['reaction_prompt']))
    assert second.status_code == 200, second.text
    snap = (await client.get(url, headers=guest)).json()
    prompt = snap['turn_states'][attacker.id]['pending_indomitable']
    await db_session.refresh(session)
    await db_session.refresh(combat)
    return url, choice(attacker, combat, prompt, 'indomitable')


@pytest.mark.parametrize('stage', ['before_commit', 'after_commit'])
async def test_cross_character_final_commit_fault_keeps_save_and_move_atomic(client, db_session, cross_ready, combat_server_dice, monkeypatch, stage):
    from services import state_revision_service
    session, hero, attacker, combat, body, host, guest = cross_ready
    url, decision = await pause_on_guest_save(client, db_session, cross_ready, combat_server_dice)
    original = state_revision_service.commit_revisioned
    async def fault(db, current_session, **kwargs):
        if stage == 'after_commit': await original(db, current_session, **kwargs)
        raise RuntimeError('cross actor commit fault')
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fault)
    combat_server_dice(d20=[20], damage=[1])
    with pytest.raises(RuntimeError, match='cross actor commit fault'):
        await client.post(url + '/reaction', headers=guest, json=decision)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', original)
    await db_session.refresh(attacker)
    await db_session.refresh(combat)
    assert attacker.hp_current == 28
    assert attacker.class_resources['indomitable_remaining'] == (1 if stage == 'before_commit' else 0)
    assert bool(combat.turn_states[hero.id].get(PENDING_MOVE)) == (stage == 'before_commit')
    recovered = await client.post(url + '/reaction', headers=guest, json=decision)
    assert recovered.status_code == 200, recovered.text
    assert not recovered.json()['pending_movement']
    assert (await client.post(url + '/reaction', headers=guest, json=decision)).json() == recovered.json()
    moved = (await post_with_ready_release(client, url, '/move', headers=host, ready_headers=guest, json=body)).json()
    assert not moved['pending_movement'] and moved['movement_used'] == 1
    await db_session.refresh(attacker)
    assert attacker.hp_current == 28 and attacker.class_resources['indomitable_remaining'] == 0


@pytest.mark.parametrize('transfer', ['mover', 'reactor'])
async def test_control_transfer_keeps_child_choice_and_parent_receipt_separate(client, db_session, cross_ready, combat_server_dice, transfer):
    from services.character_control_service import set_character_control
    session, hero, attacker, combat, body, host, guest = cross_ready
    url, decision = await pause_on_guest_save(client, db_session, cross_ready, combat_server_dice)
    set_character_control(session, hero if transfer == 'mover' else attacker,
        user_id=attacker.user_id if transfer == 'mover' else hero.user_id)
    await db_session.commit()
    permitted = guest if transfer == 'mover' else host
    denied = host if transfer == 'mover' else guest
    assert (await client.post(url + '/reaction', headers=denied, json=decision)).status_code == 403
    combat_server_dice(d20=[20], damage=[1])
    completed = await client.post(url + '/reaction', headers=permitted, json=decision)
    assert completed.status_code == 200, completed.text
    assert not completed.json()['pending_movement']
    assert (await client.post(url + '/move', headers=permitted, json=body)).status_code == 200
    assert (await client.post(url + '/move', headers=denied, json=body)).status_code == 403


async def test_live_broadcast_exposes_child_save_only_to_its_current_controller(client, db_session, cross_ready, combat_server_dice, monkeypatch):
    from unittest.mock import AsyncMock
    from services.ws_manager import ws_manager
    session, hero, attacker, _, _, _, _ = cross_ready
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, attacker.user_id]))
    await pause_on_guest_save(client, db_session, cross_ready, combat_server_dice)
    by_user = {str(call.args[1]): call.args[2] for call in sent.await_args_list}
    assert hero.user_id in by_user and attacker.user_id in by_user
    assert by_user[hero.user_id]['reaction_prompt'] is None
    assert by_user[attacker.user_id]['reaction_prompt']['reactor_character_id'] == attacker.id
    assert 'pending_indomitable' not in by_user[hero.user_id]['combat']['turn_states'][attacker.id]
    assert 'pending_indomitable' in by_user[attacker.user_id]['combat']['turn_states'][attacker.id]
    assert PENDING_MOVE not in str(by_user)
