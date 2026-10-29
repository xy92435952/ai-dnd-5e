"""Paid boss windows resume their original arrival hazards and choices."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest
from models import Character
from services.character_control_service import set_character_control
from services.combat_banishment_service import begin_banishment, LEDGER_KEY
from tests.integration.test_authoritative_boss_actions import boss_battle, boss_url  # noqa: F401
from tests.integration.test_indomitable_hazards import choice

pytestmark = pytest.mark.integration


async def setup(db_session, boss_battle):
    session, hero, combat, headers, kind, intent = boss_battle
    for obj in (session, hero, combat): await db_session.refresh(obj)
    passenger = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id,
        name='Boss return traveler', race='Human', char_class='Fighter', level=13, hp_current=60,
        ability_scores={'str': 10, 'dex': 10, 'con': 10, 'int': 10, 'wis': 10, 'cha': 10},
        derived={'hp_max': 60, 'ac': 12, 'speed': 30}, conditions=[], condition_durations={},
        class_resources={'indomitable_remaining': 2}, equipment={})
    db_session.add(passenger)
    await db_session.flush()
    hero.concentration = 'Banishment'
    hero.class_resources = {**(hero.class_resources or {}), 'indomitable_remaining': 0}
    session.game_state = {**session.game_state, 'companion_ids': [passenger.id]}
    set_character_control(session, passenger, user_id=hero.user_id)
    combat.entity_positions = {**combat.entity_positions, passenger.id: {'x': 10, 'y': 5}}
    combat.turn_order = [*combat.turn_order, {'character_id': passenger.id, 'name': passenger.name}]
    combat.grid_data = {**(combat.grid_data or {}), '10_5': {'type': 'hazard', 'damage_dice': '1d6',
        'damage_type': 'fire', 'save_dc': 20, 'save_ability': 'dex', 'half_on_save': True}}
    await begin_banishment(db_session, session=session, combat=combat, caster_id=hero.id,
        target_ids=[passenger.id], spell_level=4, cast_id='boss-probe')
    await db_session.commit()
    return passenger


@pytest.mark.parametrize('defense', ['none', 'shield', 'concentration'])
async def test_paid_boss_return_replays_all_choices(client, db_session, boss_battle, combat_server_dice, defense):
    session, hero, combat, headers, kind, intent = boss_battle
    passenger = await setup(db_session, boss_battle)
    if defense == 'shield':
        hero.known_spells, hero.spell_slots = ['Shield'], {'1st': 2}
    if defense == 'concentration':
        hero.level = 13
        hero.class_resources = {**hero.class_resources, 'indomitable_remaining': 2}
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    first, duplicate = await asyncio.gather(*(client.post(boss_url(boss_battle), headers=headers, json=intent) for _ in range(2)))
    assert first.status_code == duplicate.status_code == 200 and first.json() == duplicate.json(), (first.text, duplicate.text)
    url = f'/game/combat/{session.id}'
    current, answers = first, []
    for _ in range(4):
        prompt = current.json().get('reaction_prompt')
        if not prompt: break
        actor = passenger if prompt['reactor_character_id'] == passenger.id else hero
        answers.append(choice(actor, combat, prompt, 'decline'))
        snap = await client.get(url, headers=headers)
        assert '_boss_return_resolution' not in snap.text and '_banishment_return_command' not in snap.text
        current, duplicate = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=answers[-1]) for _ in range(2)))
        assert current.status_code == duplicate.status_code == 200 and current.json() == duplicate.json(), (current.text, duplicate.text)
    assert len(answers) == (1 if defense == 'none' else 2), first.text
    assert not current.json().get('reaction_prompt'), current.text
    for obj in (hero, passenger, combat, session): await db_session.refresh(obj)
    assert hero.hp_current == 17 and passenger.hp_current == 57
    record = combat.grid_data[LEDGER_KEY]['casts']['boss-probe']['targets'][passenger.id]
    assert record['return_event']['status'] == 'complete'
    assert combat.entity_positions[passenger.id] == {'x': 10, 'y': 5}
    assert passenger.class_resources['indomitable_remaining'] == 2
    if kind == 'legendary':
        assert session.game_state['enemies'][0]['legendary_action_uses_remaining'] == 2
    else:
        assert session.game_state['lair_action_used_round'] == combat.round_number
    final = await client.post(boss_url(boss_battle), headers=headers, json=intent)
    assert final.status_code == 200 and not final.json()['reaction_prompt'], final.text
    assert final.json()['damage'] == 3 and final.json()['target_new_hp'] == 17
    assert not final.json()[kind+'_action']['awaiting_reaction']
    assert len(final.json()['banishment_return']['hazards']) == 1
    for answer in answers:
        replay = await client.post(url+'/reaction', headers=headers, json=answer)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        assert not replay.json()[kind+'_action']['awaiting_reaction']


@pytest.mark.parametrize('release', [False, True])
async def test_boss_return_hazard_then_ready_updates_every_receipt(client, db_session, boss_battle, combat_server_dice, release):
    from services.combat_ready_action_service import build_ready_attack_payload
    session, hero, combat, headers, kind, intent = boss_battle
    passenger = await setup(db_session, boss_battle)
    combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 9, 'y': 5}, 'boss': {'x': 8, 'y': 5}}
    combat.turn_states = {**combat.turn_states, hero.id: {**combat.turn_states.get(hero.id, {}),
        'reaction_used': False, 'ready_action': build_ready_attack_payload(actor_id=hero.id, actor_name=hero.name,
            target_id=passenger.id, target_name=passenger.name)}}
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1, 15], damage=[3])
    first = await client.post(boss_url(boss_battle), headers=headers, json=intent)
    assert first.status_code == 200 and first.json()['reaction_prompt']['reactor_character_id'] == passenger.id, first.text
    url = f'/game/combat/{session.id}'
    hazard = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    second = await client.post(url+'/reaction', headers=headers, json=hazard)
    assert second.status_code == 200 and second.json()['reaction_prompt']['reactor_character_id'] == hero.id, second.text
    ready = choice(hero, combat, second.json()['reaction_prompt'], 'ready_attack' if release else 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=ready)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    await db_session.refresh(passenger)
    await db_session.refresh(combat)
    hp = passenger.hp_current
    assert hp < 57 if release else hp == 57
    assert bool(combat.turn_states[hero.id].get('reaction_used')) is release
    root = await client.post(boss_url(boss_battle), headers=headers, json=intent)
    assert root.status_code == 200 and not root.json()['reaction_prompt'], root.text
    assert len(root.json()['banishment_return']['hazards']) == 1
    assert len(root.json()['banishment_return']['ready_action_results']) == 1
    for answer in (hazard, ready):
        replay = await client.post(url+'/reaction', headers=headers, json=answer)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        assert not replay.json()[kind+'_action']['awaiting_reaction']
    await db_session.refresh(passenger)
    assert passenger.hp_current == hp


@pytest.mark.parametrize('stage', ['parent', 'hazard', 'defense'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_boss_return_commit_fault_retries_original_intent(client, db_session, boss_battle,
        combat_server_dice, monkeypatch, stage, after_commit):
    from api.combat import legendary_actions, lair_actions
    from services import state_revision_service, combat_banishment_return_boss_service
    session, hero, combat, headers, kind, intent = boss_battle
    passenger = await setup(db_session, boss_battle)
    if stage == 'defense':
        hero.known_spells, hero.spell_slots = ['Shield'], {'1st': 2}
        await db_session.commit()
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    url, body = boss_url(boss_battle), intent
    if stage != 'parent':
        first = await client.post(url, headers=headers, json=body)
        assert first.status_code == 200 and first.json()['reaction_prompt'], first.text
        actor = hero if stage == 'defense' else passenger
        body = choice(actor, combat, first.json()['reaction_prompt'], 'decline')
        url = f'/game/combat/{session.id}/reaction'
    module = (legendary_actions if kind == 'legendary' else lair_actions) if stage == 'parent' else (
        state_revision_service if stage == 'hazard' else combat_banishment_return_boss_service)
    original = module.commit_revisioned
    async def fault(db, session, **options):
        if after_commit: await original(db, session, **options)
        raise RuntimeError('boss return commit fault')
    monkeypatch.setattr(module, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='boss return commit fault'):
        await client.post(url, headers=headers, json=body)
    await db_session.refresh(passenger)
    assert passenger.hp_current == (57 if stage == 'hazard' and after_commit else 60)
    monkeypatch.setattr(module, 'commit_revisioned', original)
    if stage != 'hazard' and not after_commit:
        combat_server_dice(d20=[15, 1, 1] if stage == 'parent' else [1, 1], damage=[3])
    retry = await client.post(url, headers=headers, json=body)
    assert retry.status_code == 200, retry.text
    if retry.json()['reaction_prompt']:
        done = await client.post(f'/game/combat/{session.id}/reaction', headers=headers,
            json=choice(passenger, combat, retry.json()['reaction_prompt'], 'decline'))
        assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    await db_session.refresh(hero)
    await db_session.refresh(passenger)
    assert hero.hp_current == 17 and passenger.hp_current == 57
    final = await client.post(boss_url(boss_battle), headers=headers, json=intent)
    assert final.status_code == 200 and not final.json()['reaction_prompt'], final.text
    assert not final.json()[kind+'_action']['awaiting_reaction']


async def test_return_hazard_current_controller_http_and_ws(client, db_session, boss_battle, combat_server_dice, monkeypatch):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.ws_manager import ws_manager
    session, hero, combat, headers, kind, intent = boss_battle
    passenger = await setup(db_session, boss_battle)
    guest = User(id=str(uuid4()), username='boss-arrival-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    passenger.user_id, passenger.is_player = guest.id, True
    set_character_control(session, passenger, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=passenger.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    first = await client.post(boss_url(boss_battle), headers=headers, json=intent)
    assert first.status_code == 200 and not first.json()['reaction_prompt'], first.text
    assert first.json()['awaiting_reaction']
    url = f'/game/combat/{session.id}'
    mine = await client.get(url, headers=guest_headers)
    host = await client.get(url, headers=headers)
    prompt = mine.json()['turn_states'][passenger.id]['pending_indomitable']
    assert not host.json()['turn_states'][passenger.id].get('pending_indomitable')
    packets = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert any(user == guest.id and packet.get('reaction_prompt') for user, packet in packets)
    assert all(packet.get('awaiting_reaction') for _, packet in packets)
    assert all(packet[kind+'_action']['awaiting_reaction'] for _, packet in packets)
    assert all(not packet.get('reaction_prompt') for user, packet in packets if user == hero.user_id)
    answer = choice(passenger, combat, prompt, 'decline')
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).status_code == 403
    await db_session.refresh(session)
    await db_session.refresh(passenger)
    set_character_control(session, passenger, user_id=hero.user_id)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=guest_headers, json=answer)).status_code == 403
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    assert not done.json()[kind+'_action']['awaiting_reaction']
    final_packets = [call.args[2] for call in sent.await_args_list[-2:]]
    assert all(not packet.get('awaiting_reaction') and not packet[kind+'_action']['awaiting_reaction'] for packet in final_packets)
    root = await client.post(boss_url(boss_battle), headers=headers, json=intent)
    assert not root.json()['reaction_prompt'] and root.json()['target_new_hp'] == 17
    for value in [first.json(), mine.json(), host.json(), done.json(), root.json(),
            *[call.args[2] for call in sent.await_args_list]]:
        for private in ('_boss_return_resolution', '_banishment_return_command', 'return_event_id', 'pending_legendary_resolution'):
            assert private not in str(value)


@pytest.mark.parametrize('boss_battle', ['legendary'], indirect=True)
@pytest.mark.parametrize('kind', ['decline', 'protection'])
async def test_protection_before_actual_return_keeps_original_window(client, db_session, boss_battle, combat_server_dice, kind):
    session, hero, combat, headers, boss_kind, intent = boss_battle
    passenger = await setup(db_session, boss_battle)
    guard = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id,
        name='Return guard', race='Human', char_class='Fighter', level=3, hp_current=30,
        ability_scores=deepcopy(hero.ability_scores), derived={'hp_max': 30, 'ac': 16, 'speed': 30},
        fighting_style='Protection', equipment={'shield': {'name': 'Shield', 'equipped': True}}, class_resources={})
    db_session.add(guard)
    await db_session.flush()
    session.game_state = {**session.game_state, 'companion_ids': [passenger.id, guard.id]}
    set_character_control(session, guard, user_id=hero.user_id)
    combat.entity_positions = {**combat.entity_positions, guard.id: {'x': 5, 'y': 6}}
    combat.turn_order = [*combat.turn_order, {'character_id': guard.id, 'name': guard.name}]
    await db_session.commit()
    combat_server_dice(d20=[15, 15, 1, 1] if kind == 'protection' else [15, 1, 1], damage=[3])
    first = await client.post(boss_url(boss_battle), headers=headers, json=intent)
    assert first.status_code == 200 and first.json()['reaction_prompt']['reactor_character_id'] == guard.id, first.text
    url = f'/game/combat/{session.id}/reaction'
    protect = choice(guard, combat, first.json()['reaction_prompt'], kind)
    second = await client.post(url, headers=headers, json=protect)
    assert second.status_code == 200 and second.json()['reaction_prompt']['reactor_character_id'] == passenger.id, second.text
    done = await client.post(url, headers=headers, json=choice(passenger, combat, second.json()['reaction_prompt'], 'decline'))
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    for path, body in [(boss_url(boss_battle), intent), (url, protect)]:
        replay = await client.post(path, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        assert not replay.json()['legendary_action']['awaiting_reaction']
    await db_session.refresh(hero)
    await db_session.refresh(passenger)
    assert hero.hp_current == 17 and passenger.hp_current == 57


@pytest.mark.parametrize('kill', [False, True])
async def test_boss_return_after_rebuke_keeps_paid_action_and_cleanup(client, db_session, boss_battle, combat_server_dice, kill):
    session, hero, combat, headers, kind, intent = boss_battle
    passenger = await setup(db_session, boss_battle)
    hero.level = 13
    hero.class_resources = {**hero.class_resources, 'indomitable_remaining': 2}
    hero.known_spells, hero.spell_slots = ['Hellish Rebuke'], {'1st': 2}
    if kill:
        session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0], 'hp_current': 5}]}
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1, 1], damage=[3])
    current = await client.post(boss_url(boss_battle), headers=headers, json=intent)
    url = f'/game/combat/{session.id}/reaction'
    answers = []
    for actor, action in [(hero, 'decline'), (hero, 'hellish_rebuke'), (passenger, 'decline')]:
        assert current.status_code == 200 and current.json()['reaction_prompt']['reactor_character_id'] == actor.id, current.text
        answer = choice(actor, combat, current.json()['reaction_prompt'], action)
        answers.append(answer)
        current = await client.post(url, headers=headers, json=answer)
    assert current.status_code == 200 and not current.json()['reaction_prompt'], current.text
    assert current.json()['combat_over'] is kill
    for path, body in [(boss_url(boss_battle), intent), *[(url, answer) for answer in answers]]:
        replay = await client.post(path, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        assert not replay.json()[kind+'_action']['awaiting_reaction'] and replay.json()['combat_over'] is kill
    for obj in (hero, passenger, session): await db_session.refresh(obj)
    assert hero.hp_current == 17 and hero.spell_slots == {'1st': 1}
    assert passenger.hp_current == 57
    assert session.combat_active is not kill


async def test_save_action_damage_returns_without_an_attack_roll(client, db_session, boss_battle, combat_server_dice):
    session, hero, combat, headers, kind, intent = boss_battle
    passenger = await setup(db_session, boss_battle)
    state = deepcopy(session.game_state)
    action = {'id': 'tail', 'name': 'Tail blast', 'cost': 1, 'save_dc': 20, 'save_ability': 'dex',
        'damage_dice': '1d6', 'damage_type': 'fire', 'half_on_save': True}
    state['enemies'][0][kind+'_actions'][0] = action
    session.game_state = state
    await db_session.commit()
    combat_server_dice(d20=[1, 1, 1], damage=[3])
    first = await client.post(boss_url(boss_battle), headers=headers, json=intent)
    assert first.status_code == 200 and first.json()['reaction_prompt']['reactor_character_id'] == passenger.id, first.text
    assert first.json()['resolution'] == 'save'
    done = await client.post(f'/game/combat/{session.id}/reaction', headers=headers,
        json=choice(passenger, combat, first.json()['reaction_prompt'], 'decline'))
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    for obj in (hero, passenger): await db_session.refresh(obj)
    assert hero.hp_current == 17 and passenger.hp_current == 57
    replay = await client.post(boss_url(boss_battle), headers=headers, json=intent)
    assert replay.status_code == 200 and replay.json()['resolution'] == 'save' and not replay.json()['reaction_prompt']


@pytest.mark.parametrize('binding', ['combat', 'turn', 'child'])
async def test_boss_effect_wait_rejects_foreign_binding(client, db_session, boss_battle, combat_server_dice, binding):
    session, hero, combat, headers, _, intent = boss_battle
    passenger = await setup(db_session, boss_battle)
    hero.known_spells, hero.spell_slots = ['Shield'], {'1st': 2}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    first = await client.post(boss_url(boss_battle), headers=headers, json=intent)
    assert first.status_code == 200 and first.json()['reaction_prompt'], first.text
    answer = choice(hero, combat, first.json()['reaction_prompt'], 'decline')
    if binding == 'combat': answer['combat_id'] = 'old-combat'
    if binding == 'child': answer['pending_reaction_id'] = 'another-choice'
    if binding == 'turn':
        await db_session.refresh(combat)
        combat.round_number += 1
        await db_session.commit()
    rejected = await client.post(f'/game/combat/{session.id}/reaction', headers=headers, json=answer)
    assert rejected.status_code == 409, rejected.text
    for obj in (hero, passenger): await db_session.refresh(obj)
    assert hero.hp_current == 20 and passenger.hp_current == 60
    assert hero.spell_slots == {'1st': 2}
