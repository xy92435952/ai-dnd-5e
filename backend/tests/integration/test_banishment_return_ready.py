"""Real arrival commands reuse Ready decisions without inventing movement."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.combat_ready_action_service import build_ready_attack_payload, build_ready_move_payload, build_ready_spell_payload
from services.combat_death_save_service import turn_token
from tests.integration.test_banishment_return_hazards import (
    stage, refresh, event, turn_hazard_battle, turn_request, hazard_battle, add_passenger, choice,  # noqa: F401
)

pytestmark = pytest.mark.integration


async def prepare(db, battle, *, action='attack', hazard=False, match='any_movement'):
    session, hero, ward, combat, _, _ = battle
    url, headers, command = await stage(db, battle)
    if not hazard:
        combat.grid_data = {key: value for key, value in combat.grid_data.items() if key != '1_2'}
    common = dict(actor_id=hero.id, actor_name=hero.name, target_id=ward.id, target_name=ward.name,
        trigger_match=match)
    if action == 'move':
        ready = build_ready_move_payload(**common, move_from={'x': 1, 'y': 1}, move_to={'x': 2, 'y': 1}, move_distance=1)
    elif action == 'spell':
        ready = build_ready_spell_payload(**common, spell_name='魔法飞弹', spell_level=1,
            slot_already_consumed=True, slot_key='1st', slots_remaining=2)
        hero.char_class = 'Wizard'
        hero.spell_slots = {'1st': 2}
        hero.known_spells = ['Magic Missile', 'Shield']
        hero.concentration = ready['concentration_spell_name']
    else:
        ready = build_ready_attack_payload(**common, is_ranged=False)
    combat.turn_states = {**combat.turn_states, hero.id: {'ready_action': ready, 'movement_used': 2}}
    await db.commit()
    return url, headers, command


@pytest.mark.parametrize('action', ['attack', 'spell', 'move'])
@pytest.mark.parametrize('accept', [False, True])
async def test_arrival_ready_release_or_ignore_replays_without_movement(
        client, db_session, turn_hazard_battle, combat_server_dice, action, accept):
    session, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, command = await prepare(db_session, turn_hazard_battle, action=action)
    combat_server_dice(d20=[18], damage=[3])
    first = await client.post(url+'/end-turn', headers=headers, json=command)
    assert first.status_code == 200, first.text
    prompt = first.json()['reaction_prompt']
    assert prompt and prompt['trigger'] == f'readied_{action}', first.text
    assert '返场' in prompt['context'] and not first.json()['pending_save']
    await refresh(db_session, turn_hazard_battle)
    token = turn_token(combat)
    initial = deepcopy(event(combat, ward))
    assert ward.hp_current == 60 and not combat.turn_states[hero.id].get('reaction_used')
    assert initial['ready_wait'] == prompt['pending_reaction_id']
    get = await client.get(url, headers=headers)
    assert get.status_code == 200 and initial['id'] not in get.text and 'return_event_id' not in get.text
    assert (await client.post(url+'/end-turn', headers=headers, json=turn_request(combat))).status_code == 409
    request = choice(hero, combat, prompt, f'ready_{action}' if accept else 'decline')
    a, b = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=request) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json() and not a.json()['reaction_prompt'], a.text
    await refresh(db_session, turn_hazard_battle)
    assert event(combat, ward)['status'] == 'complete' and event(combat, ward)['ready_index'] == 1
    assert turn_token(combat) == token
    assert combat.entity_positions[ward.id] == {'x': 1, 'y': 2}
    assert bool(combat.turn_states[hero.id].get('reaction_used')) is accept
    assert combat.turn_states[hero.id]['movement_used'] == 2
    assert combat.turn_states[ward.id]['movement_used'] == 0
    assert bool(combat.turn_states[hero.id].get('ready_action')) is not accept
    if action == 'move':
        assert combat.entity_positions[hero.id] == {'x': 2 if accept else 1, 'y': 1}
    else:
        assert (ward.hp_current < 60) is accept
    if action == 'spell':
        assert hero.spell_slots['1st'] == 2
        assert bool(hero.concentration) is not accept
    replay = await client.post(url+'/end-turn', headers=headers, json=command)
    assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
    assert len(replay.json()['turn_start_hazard']['ready_action_results']) == 1
    assert initial['id'] not in replay.text and 'pending_movement_continuation' not in replay.text



@pytest.mark.parametrize('displaced', ['reactor', 'target'])
async def test_displaced_arrival_can_be_declined_without_spending_or_stranding(
        client, db_session, turn_hazard_battle, displaced):
    _, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, command = await prepare(db_session, turn_hazard_battle)
    first = await client.post(url+'/end-turn', headers=headers, json=command)
    assert first.status_code == 200, first.text
    await refresh(db_session, turn_hazard_battle)
    actor = hero if displaced == 'reactor' else ward
    combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 10, 'y': 2}}
    await db_session.commit()
    prompt = first.json()['reaction_prompt']
    assert (await client.post(url+'/reaction', headers=headers,
        json=choice(hero, combat, prompt, 'ready_attack'))).status_code == 409
    done = await client.post(url+'/reaction', headers=headers, json=choice(hero, combat, prompt, 'decline'))
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    await refresh(db_session, turn_hazard_battle)
    assert hero.hp_current == ward.hp_current == 60
    assert not combat.turn_states[hero.id].get('reaction_used')
    assert combat.turn_states[hero.id]['ready_action']
    assert event(combat, ward)['status'] == 'complete'


async def test_contact_then_ready_refreshes_all_receipts(client, db_session, turn_hazard_battle, combat_server_dice):
    _, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, command = await prepare(db_session, turn_hazard_battle, hazard=True)
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+'/end-turn', headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    assert first.json()['reaction_prompt']['reactor_character_id'] == ward.id
    hazard_request = choice(ward, combat, first.json()['reaction_prompt'], 'decline')
    second = await client.post(url+'/reaction', headers=headers, json=hazard_request)
    assert second.status_code == 200 and not second.json()['pending_save'], second.text
    assert second.json()['reaction_prompt']['trigger'] == 'readied_attack'
    await refresh(db_session, turn_hazard_battle)
    assert ward.hp_current == 55 and not combat.turn_states[hero.id].get('reaction_used')
    done = await client.post(url+'/reaction', headers=headers,
        json=choice(hero, combat, second.json()['reaction_prompt'], 'decline'))
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    for endpoint, body in [('end-turn', command), ('reaction', hazard_request)]:
        replay = await client.post(url+'/'+endpoint, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        assert replay.json()['turn_start_hazard']['return_hazards'][0]['hp_after'] == 55
    await refresh(db_session, turn_hazard_battle)
    assert ward.hp_current == 55 and event(combat, ward)['status'] == 'complete'


@pytest.mark.parametrize('action', ['attack', 'spell'])
@pytest.mark.parametrize('enemy', [False, True])
async def test_return_ready_attack_and_spell_defenses_keep_original_effect(
        client, db_session, turn_hazard_battle, combat_server_dice, action, enemy):
    session, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, command = await prepare(db_session, turn_hazard_battle, action=action)
    ward.known_spells, ward.spell_slots = ['Shield'], {'1st': 2}
    ward.derived = {**ward.derived, 'ac': 15}
    if enemy:
        ready = {**combat.turn_states[hero.id]['ready_action'], 'actor_id': 'enemy', 'actor_name': 'Watcher'}
        combat.turn_states = {'enemy': {'ready_action': ready}}
        combat.entity_positions = {**combat.entity_positions, 'enemy': {'x': 2, 'y': 2}}
        session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0],
            'concentration': ready.get('concentration_spell_name'), 'spell_slots': {'1st': 2},
            'known_spells': ['魔法飞弹'], 'level': 5}]}
    await db_session.commit()
    combat_server_dice(d20=[18], damage=[3])
    first = await client.post(url+'/end-turn', headers=headers, json=command)
    assert first.status_code == 200 and first.json()['reaction_prompt'], first.text
    launch = None
    if not enemy:
        launch = choice(hero, combat, first.json()['reaction_prompt'], f'ready_{action}')
        first = await client.post(url+'/reaction', headers=headers, json=launch)
        assert first.status_code == 200 and first.json()['reaction_prompt'], first.text
    prompt = first.json()['reaction_prompt']
    assert prompt['reactor_character_id'] == ward.id and any(o['type'] == 'shield' for o in prompt['options']), first.text
    await refresh(db_session, turn_hazard_battle)
    assert ward.hp_current == 60
    source = 'enemy' if enemy else hero.id
    assert combat.turn_states[source]['reaction_used'] and not combat.turn_states[source].get('ready_action')
    defense = choice(ward, combat, prompt, 'shield')
    done = await client.post(url+'/reaction', headers=headers, json=defense)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    await refresh(db_session, turn_hazard_battle)
    assert ward.spell_slots == {'1st': 1}
    assert ward.hp_current == (60 if action == 'spell' else 59 if enemy else 56)
    saved_hp = ward.hp_current
    for endpoint, body in [('end-turn', command), ('reaction', defense), *([('reaction', launch)] if launch else [])]:
        replay = await client.post(url+'/'+endpoint, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        assert 'return_event_id' not in replay.text and 'pending_movement_continuation' not in replay.text
    await refresh(db_session, turn_hazard_battle)
    assert ward.hp_current == saved_hp and event(combat, ward)['status'] == 'complete'


async def test_return_ready_movement_resumes_after_its_own_hazard(client, db_session,
        turn_hazard_battle, combat_server_dice):
    _, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, command = await prepare(db_session, turn_hazard_battle, action='move')
    combat.grid_data = {**combat.grid_data, '2_1': {'type': 'hazard', 'label': 'Fire jet',
        'damage_dice': '1d6', 'damage_type': 'fire', 'save_dc': 12, 'save_ability': 'dex', 'half_on_save': True}}
    await db_session.commit()
    first = await client.post(url+'/end-turn', headers=headers, json=command)
    assert first.status_code == 200, first.text
    launch = choice(hero, combat, first.json()['reaction_prompt'], 'ready_move')
    combat_server_dice(d20=[1], damage=[5])
    second = await client.post(url+'/reaction', headers=headers, json=launch)
    assert second.status_code == 200 and second.json()['pending_save'], second.text
    await refresh(db_session, turn_hazard_battle)
    assert hero.hp_current == 60 and combat.entity_positions[hero.id] == {'x': 2, 'y': 1}
    done = await client.post(url+'/reaction', headers=headers,
        json=choice(hero, combat, second.json()['reaction_prompt'], 'decline'))
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    await refresh(db_session, turn_hazard_battle)
    assert hero.hp_current == 55 and ward.hp_current == 60
    assert event(combat, ward)['status'] == 'complete' and combat.turn_states[hero.id]['movement_used'] == 2
    assert not any(state.get('pending_movement_continuation') for state in combat.turn_states.values())
    for endpoint, body in [('end-turn', command), ('reaction', launch)]:
        replay = await client.post(url+'/'+endpoint, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text


@pytest.mark.parametrize('after_commit', [False, True])
async def test_return_ready_choice_commit_fault_recovers_once(client, db_session,
        turn_hazard_battle, combat_server_dice, monkeypatch, after_commit):
    from services import combat_reaction_move_continuation_service as endpoint
    _, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, command = await prepare(db_session, turn_hazard_battle, action='spell')
    combat_server_dice(d20=[18], damage=[3])
    first = await client.post(url+'/end-turn', headers=headers, json=command)
    assert first.status_code == 200, first.text
    request = choice(hero, combat, first.json()['reaction_prompt'], 'ready_spell')
    original = endpoint.commit_revisioned
    async def fault(db, session, **kwargs):
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('return ready commit fault')
    monkeypatch.setattr(endpoint, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='return ready commit fault'):
        await client.post(url+'/reaction', headers=headers, json=request)
    await refresh(db_session, turn_hazard_battle)
    assert ward.hp_current == (48 if after_commit else 60)
    monkeypatch.setattr(endpoint, 'commit_revisioned', original)
    done = await client.post(url+'/reaction', headers=headers, json=request)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    await refresh(db_session, turn_hazard_battle)
    assert ward.hp_current == 48 and hero.spell_slots == {'1st': 2}
    assert event(combat, ward)['status'] == 'complete'
    assert (await client.post(url+'/end-turn', headers=headers, json=command)).json()['reaction_prompt'] is None


@pytest.mark.parametrize('ai', [False, True])
@pytest.mark.parametrize('match,triggered', [('enters_reach', True), ('leaves_reach', False)])
async def test_turn_parents_respect_arrival_match_and_delay_confusion(client, db_session,
        turn_hazard_battle, monkeypatch, ai, match, triggered):
    from tests.integration.test_banishment_return_order import confusion
    _, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, command = await prepare(db_session, turn_hazard_battle, match=match)
    ward.conditions, ward.condition_durations = ['confused'], confusion()
    endpoint = '/end-turn'
    decision = None
    if ai:
        combat.turn_order = [combat.turn_order[2], combat.turn_order[1], combat.turn_order[0]]
        decision = AsyncMock(return_value={'action_type': 'dodge', '_planned': True})
        monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decision)
        monkeypatch.setattr('services.ai_combat_agent.calc_difficulty', lambda _: 'normal')
        command = {'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
        endpoint = '/ai-turn'
    await db_session.commit()
    first = await client.post(url+endpoint, headers=headers, json=command)
    assert first.status_code == 200, first.text
    assert bool(first.json()['reaction_prompt']) is triggered
    await refresh(db_session, turn_hazard_battle)
    if triggered:
        assert not combat.turn_states[ward.id].get('confusion_turn')
        done = await client.post(url+'/reaction', headers=headers,
            json=choice(hero, combat, first.json()['reaction_prompt'], 'decline'))
        assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    await refresh(db_session, turn_hazard_battle)
    assert combat.entity_positions[ward.id] == {'x': 7, 'y': 2}
    assert event(combat, ward)['status'] == 'complete'
    if decision:
        assert decision.await_count == 1
    else:
        replay = await client.post(url+endpoint, headers=headers, json=command)
        assert replay.status_code == 200 and replay.json()['confusion_turn'], replay.text


async def test_return_ready_defense_handoff_and_nested_prompt_privacy(client, db_session,
        turn_hazard_battle, combat_server_dice, monkeypatch):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, command = await prepare(db_session, turn_hazard_battle, action='spell')
    guest = User(id=str(uuid4()), username='return-ready-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    ward.user_id, ward.is_player = guest.id, True
    ward.known_spells, ward.spell_slots = ['Shield'], {'1st': 2}
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    first = await client.post(url+'/end-turn', headers=headers, json=command)
    assert first.status_code == 200 and first.json()['reaction_prompt'], first.text
    launch = choice(hero, combat, first.json()['reaction_prompt'], 'ready_spell')
    assert (await client.post(url+'/reaction', headers=guest_headers, json=launch)).status_code == 403
    combat_server_dice(d20=[18], damage=[3])
    second = await client.post(url+'/reaction', headers=headers, json=launch)
    assert second.status_code == 200 and not second.json()['reaction_prompt'], second.text
    readies = second.json()['turn_start_hazard']['ready_action_results']
    assert all(not result.get('reaction_prompt') for result in readies)
    prompt = (await client.get(url, headers=guest_headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    defense = choice(ward, combat, prompt, 'shield')
    assert (await client.post(url+'/reaction', headers=headers, json=defense)).status_code == 403
    await refresh(db_session, turn_hazard_battle)
    set_character_control(session, ward, user_id=hero.user_id)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=guest_headers, json=defense)).status_code == 403
    done = await client.post(url+'/reaction', headers=headers, json=defense)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    await refresh(db_session, turn_hazard_battle)
    assert ward.hp_current == 60 and ward.spell_slots['1st'] == 1 and hero.spell_slots['1st'] == 2
    packets = [call.args[2] for call in sent.await_args_list]
    assert packets and all('return_event_id' not in str(packet) and 'pending_movement_continuation' not in str(packet)
        and 'ready_trigger_decision' not in str(packet) for packet in packets)
    replay = await client.post(url+'/end-turn', headers=headers, json=command)
    assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text


async def test_hazard_then_two_ready_candidates_finish_in_order_with_updated_receipts(
        client, db_session, turn_hazard_battle, combat_server_dice):
    session, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, command = await prepare(db_session, turn_hazard_battle, hazard=True)
    ward.known_spells, ward.spell_slots = ['Shield'], {'1st': 2}
    enemy_ready = build_ready_attack_payload(actor_id='enemy', actor_name='Watcher',
        target_id=ward.id, target_name=ward.name, is_ranged=False)
    combat.turn_states = {**combat.turn_states, 'enemy': {'ready_action': enemy_ready}}
    combat.entity_positions = {**combat.entity_positions, 'enemy': {'x': 2, 'y': 2}}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+'/end-turn', headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    contact = choice(ward, combat, first.json()['reaction_prompt'], 'decline')
    second = await client.post(url+'/reaction', headers=headers, json=contact)
    assert second.status_code == 200 and second.json()['reaction_prompt']['reactor_character_id'] == hero.id, second.text
    combat_server_dice(d20=[18], damage=[3])
    launch = choice(hero, combat, second.json()['reaction_prompt'], 'decline')
    third = await client.post(url+'/reaction', headers=headers, json=launch)
    assert third.status_code == 200 and third.json()['reaction_prompt']['reactor_character_id'] == ward.id, third.text
    defense = choice(ward, combat, third.json()['reaction_prompt'], 'shield')
    done = await client.post(url+'/reaction', headers=headers, json=defense)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    await refresh(db_session, turn_hazard_battle)
    saved = event(combat, ward)
    assert saved['status'] == 'complete' and saved['ready_index'] == 2
    assert len(saved['ready_results']) == 2 and saved['ready_results'][0]['reason'] == 'declined_trigger'
    assert ward.hp_current == 55 and ward.spell_slots['1st'] == 1
    assert not combat.turn_states[hero.id].get('reaction_used') and combat.turn_states[hero.id]['ready_action']
    assert combat.turn_states['enemy']['reaction_used']
    for endpoint, body in [('end-turn', command), ('reaction', contact), ('reaction', launch), ('reaction', defense)]:
        replay = await client.post(url+'/'+endpoint, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        assert len(replay.json()['turn_start_hazard']['ready_action_results']) == 2
