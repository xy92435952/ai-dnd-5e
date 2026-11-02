"""Concentration and manual combat-end commands own their saved arrivals."""
import asyncio
from copy import deepcopy
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from models import CombatState
from services.combat_banishment_service import begin_banishment, LEDGER_KEY
from services.combat_death_save_service import turn_token
from services.combat_ready_action_service import build_ready_attack_payload
from tests.integration.test_banishment_return_hazards import (
    turn_hazard_battle, hazard_battle, add_passenger, choice,  # noqa: F401
)

pytestmark = pytest.mark.integration


async def setup(db, battle, kind, mode='hazard', *, keep_concentration=False):
    session, hero, ward, combat, headers, url = battle
    hero.concentration = 'Banishment'
    ward.class_resources = {**ward.class_resources, 'native_plane': 'astral'}
    if mode == 'ready':
        combat.grid_data = {}
    if mode in {'ready', 'chain'}:
        combat.turn_states = {hero.id: {'movement_used': 2, 'ready_action': build_ready_attack_payload(
            actor_id=hero.id, actor_name=hero.name, target_id=ward.id, target_name=ward.name, is_ranged=False)}}
    await begin_banishment(db, session=session, combat=combat, caster_id=hero.id,
        target_ids=[ward.id], spell_level=4, cast_id='command-return')
    if kind == 'end' and not keep_concentration:
        # Encounter exit no longer dispels a live effect. Exercise the original
        # exit/Ready/hazard recovery against an actually lost concentration.
        hero.concentration = None
    await db.commit()
    body = {'request_id': str(uuid4()), 'combat_id': combat.id}
    if kind == 'concentration':
        body['character_id'] = hero.id
    return url, headers, '/concentration/end' if kind == 'concentration' else '/end', body


@pytest.mark.parametrize('kind', ['concentration', 'end'])
@pytest.mark.parametrize('mode', ['hazard', 'ready', 'chain'])
async def test_command_waits_for_all_arrival_choices_then_updates_original_receipt(
        client, db_session, turn_hazard_battle, combat_server_dice, kind, mode):
    session, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, endpoint, body = await setup(db_session, turn_hazard_battle, kind, mode)
    token = turn_token(combat)
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+endpoint, headers=headers, json=body)
    assert first.status_code == 200 and first.json()['reaction_prompt'], first.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.concentration is None and turn_token(combat) == token
    assert (await client.post(url+endpoint, headers=headers, json=body)).json() == first.json()
    assert (await client.post(url+endpoint, headers=headers,
        json={**body, 'request_id': str(uuid4())})).status_code == 409
    snap = await client.get(url, headers=headers)
    assert '_banishment_return_command' not in snap.text and 'return_event_id' not in snap.text
    answers = []
    response = first
    while response.json()['reaction_prompt']:
        prompt = response.json()['reaction_prompt']
        actor = ward if prompt['reactor_character_id'] == ward.id else hero
        req = choice(actor, combat, prompt, 'decline')
        answers.append(req)
        a, b = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=req) for _ in range(2)))
        assert a.status_code == b.status_code == 200 and a.json() == b.json(), (a.text, b.text)
        response = a
    await db_session.refresh(ward)
    await db_session.refresh(session)
    assert ward.hp_current == (60 if mode == 'ready' else 55)
    assert len(answers) == (2 if mode == 'chain' else 1)
    assert bool(response.json()['combat_over']) is (kind == 'end')
    current = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    assert (current is None) is (kind == 'end')
    if current:
        await db_session.refresh(current)
        assert turn_token(current) == token and '_banishment_return_command' not in current.grid_data
        saved = current.grid_data[LEDGER_KEY]['casts']['command-return']['targets'][ward.id]['return_event']
        assert saved['status'] == 'complete'
    for path, request in [(endpoint, body), *[('/reaction', req) for req in answers]]:
        replay = await client.post(url+path, headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        assert replay.json()['combat_over'] is (kind == 'end')
        assert '_banishment_return_command' not in replay.text and 'return_event_id' not in replay.text


async def test_replayed_end_concentration_does_not_end_a_new_spell(client, db_session, turn_hazard_battle, combat_server_dice):
    _, hero, _, combat, _, _ = turn_hazard_battle
    url, headers, endpoint, body = await setup(db_session, turn_hazard_battle, 'concentration')
    combat_server_dice(d20=[18], damage=[4])
    first = await client.post(url+endpoint, headers=headers, json=body)
    assert first.status_code == 200 and not first.json()['reaction_prompt'], first.text
    await db_session.refresh(hero)
    hero.concentration = 'Bless'
    await db_session.commit()
    replay = await client.post(url+endpoint, headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == first.json(), replay.text
    await db_session.refresh(hero)
    assert hero.concentration == 'Bless'
    assert (await client.post(url+endpoint, headers=headers, json={**body, 'combat_id': 'other'})).status_code == 409
    next_command = {**body, 'request_id': str(uuid4())}
    newer = await client.post(url+endpoint, headers=headers, json=next_command)
    assert newer.status_code == 200 and newer.json()['banishment_return']['hazards'] == [], newer.text
    assert newer.json()['banishment_return']['ready_action_results'] == []


@pytest.mark.parametrize('kind', ['concentration', 'end'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_return_command_initial_commit_fault_preserves_intent(client, db_session,
        turn_hazard_battle, combat_server_dice, monkeypatch, kind, after_commit):
    from api.combat import concentration, ai_end
    _, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, endpoint, body = await setup(db_session, turn_hazard_battle, kind)
    combat_server_dice(d20=[1], damage=[5])
    module = concentration if kind == 'concentration' else ai_end
    original = module.commit_revisioned
    async def fault(db, session, **options):
        if after_commit:
            await original(db, session, **options)
        raise RuntimeError('return parent commit fault')
    monkeypatch.setattr(module, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='return parent commit fault'):
        await client.post(url+endpoint, headers=headers, json=body)
    await db_session.refresh(hero)
    await db_session.refresh(ward)
    assert (hero.concentration is None) is (after_commit or kind == 'end') and ward.hp_current == 60
    monkeypatch.setattr(module, 'commit_revisioned', original)
    retry = await client.post(url+endpoint, headers=headers, json=body)
    assert retry.status_code == 200 and retry.json()['reaction_prompt'], retry.text
    done = await client.post(url+'/reaction', headers=headers,
        json=choice(ward, combat, retry.json()['reaction_prompt'], 'decline'))
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    await db_session.refresh(ward)
    assert ward.hp_current == 55


async def test_full_board_end_retries_same_intent_and_waits_for_return_hazard(
        client, db_session, turn_hazard_battle, combat_server_dice):
    session, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, endpoint, body = await setup(db_session, turn_hazard_battle, 'end')
    combat.entity_positions = {f'occupied-{x}-{y}': {'x': x, 'y': y}
        for x in range(20) for y in range(12)}
    await db_session.commit()
    first = await client.post(url+endpoint, headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_return_placement'], first.text
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    assert hero.concentration is None
    assert not first.json()['combat_over']
    combat.entity_positions = {key: pos for key, pos in combat.entity_positions.items()
        if key != 'occupied-1-2'}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    second = await client.post(url+endpoint, headers=headers, json=body)
    assert second.status_code == 200 and second.json()['reaction_prompt'], second.text
    assert not second.json()['pending_return_placement'] and not second.json()['combat_over']
    done = await client.post(url+'/reaction', headers=headers,
        json=choice(ward, combat, second.json()['reaction_prompt'], 'decline'))
    assert done.status_code == 200 and done.json()['combat_over'], done.text
    await db_session.refresh(ward)
    await db_session.refresh(session)
    assert ward.hp_current == 55 and not session.combat_active
    assert (await client.post(url+endpoint, headers=headers, json=body)).json()['combat_over']


async def test_end_recovers_old_queued_arrival_without_erasing_historical_turn(
        client, db_session, turn_hazard_battle, combat_server_dice):
    from services.combat_concentration_end_service import end_concentration_for_character
    session, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, endpoint, body = await setup(db_session, turn_hazard_battle, 'end', keep_concentration=True)
    await end_concentration_for_character(db_session, session, hero)
    await db_session.commit()
    await db_session.refresh(combat)
    original = deepcopy(combat.grid_data[LEDGER_KEY]['casts']['command-return']['targets'][ward.id]['return_event'])
    combat.round_number += 1
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+endpoint, headers=headers, json=body)
    assert first.status_code == 200 and first.json()['reaction_prompt'], first.text
    await db_session.refresh(combat)
    saved = combat.grid_data[LEDGER_KEY]['casts']['command-return']['targets'][ward.id]['return_event']
    assert saved['at_turn'] == original['at_turn'] and saved['id'] == original['id']
    assert saved['execution_turn']['round'] == combat.round_number
    done = await client.post(url+'/reaction', headers=headers,
        json=choice(ward, combat, first.json()['reaction_prompt'], 'decline'))
    assert done.status_code == 200 and done.json()['combat_over'], done.text
    await db_session.refresh(ward)
    assert ward.hp_current == 55


@pytest.mark.parametrize('kind', ['concentration', 'end'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_return_child_commit_fault_preserves_original_parent(client, db_session,
        turn_hazard_battle, combat_server_dice, monkeypatch, kind, after_commit):
    from services import state_revision_service
    _, _, ward, combat, _, _ = turn_hazard_battle
    url, headers, endpoint, body = await setup(db_session, turn_hazard_battle, kind)
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+endpoint, headers=headers, json=body)
    assert first.status_code == 200, first.text
    answer = choice(ward, combat, first.json()['reaction_prompt'], 'decline')
    original = state_revision_service.commit_revisioned
    async def fault(db, session, **options):
        if after_commit:
            await original(db, session, **options)
        raise RuntimeError('return child commit fault')
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='return child commit fault'):
        await client.post(url+'/reaction', headers=headers, json=answer)
    await db_session.refresh(ward)
    assert ward.hp_current == (55 if after_commit else 60)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', original)
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    await db_session.refresh(ward)
    assert ward.hp_current == 55
    replay = await client.post(url+endpoint, headers=headers, json=body)
    assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
    assert replay.json()['combat_over'] is (kind == 'end')


@pytest.mark.parametrize('kind', ['concentration', 'end'])
async def test_ready_damage_defense_current_controller_and_ws_projection(client, db_session,
        turn_hazard_battle, combat_server_dice, monkeypatch, kind):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, endpoint, body = await setup(db_session, turn_hazard_battle, kind, 'ready')
    guest = User(id=str(uuid4()), username='return-command-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    ward.user_id, ward.is_player = guest.id, True
    ward.known_spells, ward.spell_slots = ['Shield'], {'1st': 2}
    ward.derived = {**ward.derived, 'ac': 15}
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    first = await client.post(url+endpoint, headers=headers, json=body)
    assert first.status_code == 200 and first.json()['reaction_prompt'], first.text
    launch = choice(hero, combat, first.json()['reaction_prompt'], 'ready_attack')
    assert (await client.post(url+'/reaction', headers=guest_headers, json=launch)).status_code == 403
    combat_server_dice(d20=[18], damage=[3])
    second = await client.post(url+'/reaction', headers=headers, json=launch)
    assert second.status_code == 200 and not second.json()['reaction_prompt'], second.text
    assert not second.json()['combat_over']
    assert all(not row.get('reaction_prompt') for row in second.json()['banishment_return']['ready_action_results'])
    snapshot = await client.get(url, headers=guest_headers)
    prompt = snapshot.json()['turn_states'][ward.id]['pending_attack_reaction']
    defense = choice(ward, combat, prompt, 'shield')
    assert (await client.post(url+'/reaction', headers=headers, json=defense)).status_code == 403
    await db_session.refresh(session)
    await db_session.refresh(ward)
    assert ward.hp_current == 60
    set_character_control(session, ward, user_id=hero.user_id)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=guest_headers, json=defense)).status_code == 403
    done = await client.post(url+'/reaction', headers=headers, json=defense)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    await db_session.refresh(ward)
    assert ward.hp_current == 56 and ward.spell_slots['1st'] == 1
    assert done.json()['actor_state']['target_id'] == ward.id
    assert done.json()['combat_over'] is (kind == 'end')
    for path, request in [(endpoint, body), ('/reaction', launch), ('/reaction', defense)]:
        replay = await client.post(url+path, headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        assert replay.json()['combat_over'] is (kind == 'end')
    packets = [call.args[2] for call in sent.await_args_list]
    assert packets and all('return_event_id' not in str(packet) and '_banishment_return_command' not in str(packet)
        and 'pending_movement_continuation' not in str(packet) for packet in packets)


async def test_old_end_receipt_cannot_end_a_new_combat(client, db_session, turn_hazard_battle, combat_server_dice):
    session, _, _, combat, _, _ = turn_hazard_battle
    url, headers, endpoint, body = await setup(db_session, turn_hazard_battle, 'end', 'ready')
    first = await client.post(url+endpoint, headers=headers, json=body)
    hero = turn_hazard_battle[1]
    done = await client.post(url+'/reaction', headers=headers,
        json=choice(hero, combat, first.json()['reaction_prompt'], 'decline'))
    assert done.status_code == 200 and done.json()['combat_over'], done.text
    await db_session.refresh(session)
    session.combat_active = True
    replacement = CombatState(session_id=session.id, turn_order=[], entity_positions={}, turn_states={}, grid_data={})
    db_session.add(replacement)
    await db_session.commit()
    replay = await client.post(url+endpoint, headers=headers, json=body)
    assert replay.status_code == 200 and replay.json()['combat_over'], replay.text
    await db_session.refresh(session)
    assert session.combat_active and await db_session.get(CombatState, replacement.id)


@pytest.mark.parametrize('kind', ['concentration', 'end'])
async def test_ready_move_child_hazard_returns_to_original_end_command(client, db_session,
        turn_hazard_battle, combat_server_dice, kind):
    from services.combat_ready_action_service import build_ready_move_payload
    _, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, endpoint, body = await setup(db_session, turn_hazard_battle, kind, 'ready')
    ready = build_ready_move_payload(actor_id=hero.id, actor_name=hero.name, target_id=ward.id,
        target_name=ward.name, move_from={'x': 1, 'y': 1}, move_to={'x': 2, 'y': 1}, move_distance=1)
    combat.turn_states = {hero.id: {'ready_action': ready, 'movement_used': 2}}
    combat.grid_data = {**combat.grid_data, '2_1': {'type': 'hazard', 'label': 'Fire jet',
        'damage_dice': '1d6', 'damage_type': 'fire', 'save_dc': 12, 'save_ability': 'dex', 'half_on_save': True}}
    await db_session.commit()
    first = await client.post(url+endpoint, headers=headers, json=body)
    assert first.status_code == 200 and first.json()['reaction_prompt'], first.text
    launch = choice(hero, combat, first.json()['reaction_prompt'], 'ready_move')
    combat_server_dice(d20=[1], damage=[5])
    second = await client.post(url+'/reaction', headers=headers, json=launch)
    assert second.status_code == 200 and second.json()['pending_save'], second.text
    await db_session.refresh(combat)
    assert combat.entity_positions[hero.id] == {'x': 2, 'y': 1}
    assert combat.turn_states[hero.id]['movement_used'] == 2
    defense = choice(hero, combat, second.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=defense)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    await db_session.refresh(hero)
    assert hero.hp_current == 55 and done.json()['combat_over'] is (kind == 'end')
    for path, req in [(endpoint, body), ('/reaction', launch), ('/reaction', defense)]:
        replay = await client.post(url+path, headers=headers, json=req)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        assert replay.json()['combat_over'] is (kind == 'end')


@pytest.mark.parametrize('kind', ['concentration', 'end'])
async def test_enemy_ready_spell_defense_preserves_end_parent_and_prepaid_slot(client, db_session,
        turn_hazard_battle, combat_server_dice, kind):
    from services.combat_ready_action_service import build_ready_spell_payload
    session, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, endpoint, body = await setup(db_session, turn_hazard_battle, kind, 'ready')
    ready = build_ready_spell_payload(actor_id='enemy', actor_name='Watcher', target_id=ward.id,
        target_name=ward.name, spell_name='魔法飞弹', spell_level=1,
        slot_already_consumed=True, slot_key='1st', slots_remaining=2)
    combat.turn_states = {'enemy': {'ready_action': ready}}
    combat.entity_positions = {**combat.entity_positions, 'enemy': {'x': 2, 'y': 2}}
    session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0],
        'concentration': ready['concentration_spell_name'], 'spell_slots': {'1st': 2},
        'known_spells': ['魔法飞弹'], 'level': 5}]}
    ward.known_spells, ward.spell_slots = ['Shield'], {'1st': 2}
    await db_session.commit()
    combat_server_dice(d20=[18], damage=[3])
    first = await client.post(url+endpoint, headers=headers, json=body)
    assert first.status_code == 200 and first.json()['reaction_prompt'], first.text
    assert first.json()['reaction_prompt']['reactor_character_id'] == ward.id
    defense = choice(ward, combat, first.json()['reaction_prompt'], 'shield')
    done = await client.post(url+'/reaction', headers=headers, json=defense)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    await db_session.refresh(ward)
    await db_session.refresh(session)
    assert ward.hp_current == 60 and ward.spell_slots['1st'] == 1
    assert session.game_state['enemies'][0]['spell_slots']['1st'] == 2
    assert done.json()['combat_over'] is (kind == 'end')
    replay = await client.post(url+endpoint, headers=headers, json=body)
    assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text


async def test_noop_concentration_receipt_does_not_end_a_later_spell_or_advance_versions(
        client, db_session, turn_hazard_battle):
    session, hero, _, combat, headers, url = turn_hazard_battle
    body = {'character_id': hero.id, 'request_id': str(uuid4()), 'combat_id': combat.id}
    before = (session.session_revision, session.combat_revision)
    first = await client.post(url+'/concentration/end', headers=headers, json=body)
    assert first.status_code == 200 and not first.json()['concentration_ended'], first.text
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert (session.session_revision, session.combat_revision) == before
    hero.concentration = 'Bless'
    await db_session.commit()
    replay = await client.post(url+'/concentration/end', headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == first.json(), replay.text
    await db_session.refresh(hero)
    assert hero.concentration == 'Bless'


async def test_partial_return_placement_wait_keeps_earlier_dice_after_turn_changes(
        client, db_session, turn_hazard_battle, combat_server_dice):
    session, hero, ward, combat, headers, url = turn_hazard_battle
    hero.concentration = 'Banishment'
    ward.class_resources = {**ward.class_resources, 'native_plane': 'astral'}
    session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0],
        'class_resources': {'native_plane': 'astral'}}]}
    await begin_banishment(db_session, session=session, combat=combat, caster_id=hero.id,
        target_ids=[ward.id, 'enemy'], spell_level=5, cast_id='two-returns')
    hero.concentration = None
    combat.entity_positions = {f'occupied-{x}-{y}': {'x': x, 'y': y}
        for x in range(20) for y in range(12) if (x, y) != (1, 2)}
    await db_session.commit()
    body = {'request_id': str(uuid4()), 'combat_id': combat.id}
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+'/end', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['reaction_prompt'], first.text
    answer = choice(ward, combat, first.json()['reaction_prompt'], 'decline')
    wait = await client.post(url+'/reaction', headers=headers, json=answer)
    assert wait.status_code == 200 and wait.json()['pending_return_placement'], wait.text
    before = wait.json()['banishment_return']['hazards']
    assert len(before) == 1 and before[0]['rolled_damage'] == 5
    await db_session.refresh(combat)
    combat.entity_positions = {key: pos for key, pos in combat.entity_positions.items()
        if key != 'occupied-15-10'}
    combat.round_number += 1
    await db_session.commit()
    done = await client.post(url+'/end', headers=headers, json=body)
    assert done.status_code == 200 and done.json()['combat_over'], done.text
    assert done.json()['banishment_return']['hazards'] == before
    replay = await client.post(url+'/reaction', headers=headers, json=answer)
    assert replay.status_code == 200 and replay.json()['combat_over'], replay.text
    assert replay.json()['banishment_return']['hazards'] == before


async def test_original_concentration_patches_keep_resources_spent_on_return(client, db_session,
        turn_hazard_battle, combat_server_dice):
    _, _, ward, combat, _, _ = turn_hazard_battle
    url, headers, endpoint, body = await setup(db_session, turn_hazard_battle, 'concentration')
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+endpoint, headers=headers, json=body)
    assert first.status_code == 200, first.text
    combat_server_dice(d20=[18])
    done = await client.post(url+'/reaction', headers=headers,
        json=choice(ward, combat, first.json()['reaction_prompt'], 'indomitable'))
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    await db_session.refresh(ward)
    assert ward.hp_current == 58 and ward.class_resources['indomitable_remaining'] == 1
    replay = await client.post(url+endpoint, headers=headers, json=body)
    assert replay.status_code == 200, replay.text
    result = replay.json()
    for value in (result, result['actor_state'], result['dice_result'], result['special_action']):
        update = next(row for row in value['concentration_effect_updates'] if row['target_id'] == ward.id)
        assert update['class_resources']['indomitable_remaining'] == 1
