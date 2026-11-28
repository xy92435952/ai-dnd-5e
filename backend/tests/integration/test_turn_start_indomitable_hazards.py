"""A start-of-turn save is bound to one advance, with resumable effects and windows."""
import asyncio
from copy import deepcopy
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from services.combat_death_save_service import turn_token
from tests.integration.test_indomitable_hazards import hazard_battle, add_passenger, choice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest_asyncio.fixture
async def turn_hazard_battle(db_session, hazard_battle):
    session, hero, combat, headers, _ = hazard_battle
    ward = await add_passenger(db_session, hazard_battle)
    ward.conditions, ward.condition_durations = [], {}
    combat.grid_data = {'1_2': deepcopy(combat.grid_data['2_2'])}
    combat.turn_order = [combat.turn_order[0], {'character_id': ward.id, 'name': ward.name, 'is_player': True},
        combat.turn_order[1]]
    await db_session.commit()
    return session, hero, ward, combat, headers, f'/game/combat/{session.id}'


def turn_request(combat):
    return {'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}


@pytest.mark.parametrize('endpoint', ['end-turn', 'delay-turn'])
@pytest.mark.parametrize('kind,reroll,damage,remaining', [
    ('indomitable', 18, 2, 1), ('indomitable', 1, 5, 1), ('decline', 18, 5, 2),
])
async def test_turn_start_save_resumes_same_turn_and_refreshes_original_receipt(client, db_session,
        turn_hazard_battle, combat_server_dice, endpoint, kind, reroll, damage, remaining):
    _, _, ward, combat, headers, url = turn_hazard_battle
    command = turn_request(combat)
    combat_server_dice(d20=[1], damage=[5])
    response = await client.post(url + '/' + endpoint, headers=headers, json=command)
    assert response.status_code == 200, response.text
    first = response.json()
    assert first['pending_save'] and first['reaction_prompt']['reactor_character_id'] == ward.id
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == 60 and ward.class_resources['indomitable_remaining'] == 2
    token = turn_token(combat)
    assert combat.turn_order[combat.current_turn_index]['character_id'] == ward.id
    assert (await client.post(url + '/' + endpoint, headers=headers, json=command)).json() == first
    assert (await client.post(url + '/end-turn', headers=headers, json=turn_request(combat))).status_code == 409
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_indomitable']
    assert 'continuation' not in prompt
    answer = choice(ward, combat, prompt, kind)
    combat_server_dice(d20=[reroll], damage=[1])
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    final = a.json()
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert turn_token(combat) == token
    assert ward.hp_current == 60 - damage and ward.class_resources['indomitable_remaining'] == remaining
    assert not combat.turn_states[ward.id]['reaction_used']
    assert final['turn_start_hazard']['rolled_damage'] == 5
    replay = (await client.post(url + '/' + endpoint, headers=headers, json=command)).json()
    assert not replay['pending_save'] and replay['reaction_prompt'] is None
    assert replay['turn_start_hazard']['hp_after'] == 60 - damage
    assert not final['pending_save'] and not final['combat_over']


@pytest.mark.parametrize('window', ['lair', 'legendary'])
async def test_legendary_precedes_next_turn_hazard_and_lair_keeps_its_priority(client, db_session, turn_hazard_battle,
        combat_server_dice, window):
    session, _, ward, combat, headers, url = turn_hazard_battle
    enemy = {**session.game_state['enemies'][0], 'legendary_action_uses': 3,
        'legendary_action_uses_remaining': 3, 'legendary_actions': [{'id': 'detect', 'name': 'Detect', 'cost': 1}]}
    if window == 'lair':
        enemy['lair_actions'] = [{'id': 'pulse', 'name': 'Pulse', 'save': 'dex', 'save_dc': 12,
            'damage_dice': '1d4', 'damage_type': 'force', 'half_on_save': True}]
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.turn_order = [{**entry, 'initiative': initiative}
        for entry, initiative in zip(combat.turn_order, [25, 15, 10])]
    await db_session.commit()
    command = turn_request(combat)
    combat_server_dice(d20=[1], damage=[5])
    start = await client.post(url + '/end-turn', headers=headers, json=command)
    assert start.status_code == 200, start.text
    if window == 'legendary':
        previous = start.json()
        assert not previous['pending_save'] and previous['next_turn_index'] == 0
        prompt = previous['legendary_action_prompt']
        assert prompt and not previous.get('lair_action_prompt')
        start = await client.post(url + '/legendary-action/skip', headers=headers,
            json={key: prompt[key] for key in ('combat_id', 'window_id')})
        assert start.status_code == 200 and start.json()['next_turn_index'] == 1, start.text
    assert start.json()['pending_save'], start.text
    assert not start.json().get('lair_action_prompt') and not start.json().get('legendary_action_prompt')
    await db_session.refresh(session)
    assert not session.game_state.get('active_lair_action_prompt')
    assert not session.game_state.get('active_legendary_action_prompt')
    combat_server_dice(d20=[18], damage=[1])
    final = await client.post(url + '/reaction', headers=headers,
        json=choice(ward, combat, start.json()['reaction_prompt']))
    assert final.status_code == 200, final.text
    assert not final.json()['legendary_action_prompt']
    assert bool(final.json()['lair_action_prompt']) is (window == 'lair')
    await db_session.refresh(ward)
    assert ward.hp_current == 58
    replay = (await client.post(url + '/end-turn', headers=headers, json=command)).json()
    assert replay[f'{window}_action_prompt'] == final.json()[f'{window}_action_prompt']
    assert replay['turn_start_hazard']['hp_after'] == 58


async def test_champion_recovery_and_ready_expiry_are_not_repeated(client, db_session,
        turn_hazard_battle, combat_server_dice):
    from services.dnd_rules import calc_derived
    from services.combat_ready_action_service import build_ready_spell_payload
    _, _, ward, combat, headers, url = turn_hazard_battle
    ward.level, ward.subclass, ward.hp_current = 18, 'Champion', 20
    ward.derived = calc_derived('Fighter', 18, ward.ability_scores, 'Champion')
    healing = ward.derived['subclass_effects']['survivor_healing']
    ward.concentration = '准备法术: 魔法飞弹'
    combat.turn_states = {ward.id: {'ready_action': build_ready_spell_payload(actor_id=ward.id,
        actor_name=ward.name, target_id='enemy', target_name='Watcher', spell_name='魔法飞弹',
        spell_level=1, slot_already_consumed=True, slot_key='1st', slots_remaining=0,
        concentration_spell_name=ward.concentration)}}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    command = turn_request(combat)
    start = await client.post(url + '/end-turn', headers=headers, json=command)
    assert start.status_code == 200 and start.json()['pending_save'], start.text
    await db_session.refresh(ward)
    assert ward.hp_current == 20 + healing and ward.concentration is None
    await client.post(url + '/end-turn', headers=headers, json=command)
    combat_server_dice(d20=[18], damage=[1])
    result = await client.post(url + '/reaction', headers=headers,
        json=choice(ward, combat, start.json()['reaction_prompt']))
    assert result.status_code == 200, result.text
    await db_session.refresh(ward)
    assert ward.hp_current == 18 + healing and ward.concentration is None
    assert result.json()['turn_start_hazard']['hp_before'] == 20 + healing


async def test_end_save_then_start_save_refreshes_both_parent_receipts(client, db_session,
        turn_hazard_battle, combat_server_dice):
    _, hero, ward, combat, headers, url = turn_hazard_battle
    hero.conditions = ['blinded']
    hero.condition_durations = {'blinded': {'duration': 10, 'save_dc': 15, 'save_ability': 'wis'}}
    await db_session.commit()
    command = turn_request(combat)
    combat_server_dice(d20=[1], damage=[5])
    start = await client.post(url + '/end-turn', headers=headers, json=command)
    assert start.status_code == 200, start.text
    assert start.json()['reaction_prompt']['reactor_character_id'] == hero.id
    first_choice = choice(hero, combat, start.json()['reaction_prompt'])
    combat_server_dice(d20=[18, 1], damage=[5])
    second = await client.post(url + '/reaction', headers=headers, json=first_choice)
    assert second.status_code == 200, second.text
    assert second.json()['reaction_prompt']['reactor_character_id'] == ward.id
    await db_session.refresh(hero)
    assert 'blinded' not in hero.conditions and hero.class_resources['indomitable_remaining'] == 1
    combat_server_dice(d20=[18], damage=[1])
    done = await client.post(url + '/reaction', headers=headers,
        json=choice(ward, combat, second.json()['reaction_prompt']))
    assert done.status_code == 200, done.text
    for endpoint, body in [('end-turn', command), ('reaction', first_choice)]:
        replay = await client.post(url + '/' + endpoint, headers=headers, json=body)
        assert replay.status_code == 200, replay.text
        assert not replay.json()['pending_save'] and replay.json()['reaction_prompt'] is None
        assert replay.json()['turn_start_hazard']['hp_after'] == 58
    await db_session.refresh(combat)
    assert combat.current_turn_index == 1 and combat.round_number == 1


@pytest.mark.parametrize('action', ['dodge', 'attack', 'spell', 'special'])
async def test_ai_action_forwards_next_human_hazard_choice(client, db_session, turn_hazard_battle,
        combat_server_dice, monkeypatch, action):
    from services import ai_combat_agent
    session, hero, ward, combat, headers, url = turn_hazard_battle
    enemy = {**session.game_state['enemies'][0], 'known_spells': ['火焰射线'],
        'derived': {'hp_max': 100, 'ac': 10, 'spell_save_dc': 14, 'spell_attack_bonus': 6},
        'actions': [{'name': 'Club', 'type': 'melee', 'attack_bonus': 4, 'damage': '1d4',
            'damage_type': 'bludgeoning', 'reach': 5}],
        'recharge_abilities': [{'id': 'breath', 'name': 'Fire Breath', 'threshold': 5, 'available': True,
            'damage_dice': '1d4', 'damage_type': 'fire', 'save': 'dex', 'save_dc': 12, 'half_on_save': True}]}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.turn_order = [combat.turn_order[-1], combat.turn_order[1], combat.turn_order[0]]
    combat.entity_positions = {**combat.entity_positions, 'enemy': {'x': 1, 'y': 0}}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': action, 'target_id': hero.id, '_planned': True,
        'action_name': {'spell': '火焰射线', 'special': 'Fire Breath', 'attack': 'Club'}.get(action)})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(d20=[1], damage=[4])
    command = {'expected_turn_token': turn_token(combat)}
    first = await client.post(url + '/ai-turn', headers=headers, json=command)
    assert first.status_code == 200, first.text
    assert first.json()['pending_save'] and first.json()['turn_start_hazard']['pending_save']
    assert first.json()['reaction_prompt']['reactor_character_id'] == ward.id
    assert (await client.post(url + '/ai-turn', headers=headers, json=command)).status_code == 409
    await db_session.refresh(hero)
    original_hp = hero.hp_current
    combat_server_dice(d20=[18], damage=[1])
    done = await client.post(url + '/reaction', headers=headers,
        json=choice(ward, combat, first.json()['reaction_prompt']))
    assert done.status_code == 200, done.text
    await db_session.refresh(hero)
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert hero.hp_current == original_hp and ward.hp_current == 58
    assert combat.current_turn_index == 1 and combat.round_number == 1
    assert decision.await_count == 1


@pytest.mark.parametrize('after_commit', [False, True])
async def test_turn_hazard_commit_failure_recovers_once(client, db_session, turn_hazard_battle,
        combat_server_dice, monkeypatch, after_commit):
    from services import state_revision_service
    _, _, ward, combat, headers, url = turn_hazard_battle
    command = turn_request(combat)
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url + '/end-turn', headers=headers, json=command)
    assert first.status_code == 200, first.text
    request = choice(ward, combat, first.json()['reaction_prompt'])
    original = state_revision_service.commit_revisioned
    async def fail(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await original(db, session, **kwargs)
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('turn hazard commit fault')
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fail)
    combat_server_dice(d20=[18], damage=[1])
    with pytest.raises(RuntimeError, match='turn hazard commit fault'):
        await client.post(url + '/reaction', headers=headers, json=request)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', original)
    done = await client.post(url + '/reaction', headers=headers, json=request)
    assert done.status_code == 200, done.text
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == done.json()
    replay = await client.post(url + '/end-turn', headers=headers, json=command)
    assert not replay.json()['pending_save'] and replay.json()['turn_start_hazard']['hp_after'] == 58
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == 58 and ward.class_resources['indomitable_remaining'] == 1
    assert combat.current_turn_index == 1 and combat.round_number == 1


@pytest.mark.parametrize('handoff', [False, True])
async def test_turn_hazard_guest_prompt_and_handoff(client, db_session, turn_hazard_battle,
        combat_server_dice, monkeypatch, handoff):
    from datetime import datetime
    from models import User, SessionMember
    from api.auth import create_token
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, hero, ward, combat, headers, url = turn_hazard_battle
    guest = User(id=str(uuid4()), username='turn-hazard-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0],
        'legendary_action_uses': 3, 'legendary_action_uses_remaining': 3,
        'legendary_actions': [{'id': 'detect', 'name': 'Detect', 'cost': 1}]}]}
    ward.user_id, ward.is_player = guest.id, True
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    combat_server_dice(d20=[1], damage=[5])
    command = turn_request(combat)
    waiting = await client.post(url + '/end-turn', headers=headers, json=command)
    assert waiting.status_code == 200 and waiting.json().get('reaction_prompt') is None, waiting.text
    boss = waiting.json()['legendary_action_prompt']
    assert boss and waiting.json()['next_turn_index'] == 0
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert any(data.get('legendary_action_prompt') for uid, data in events if uid == hero.user_id)
    assert all(not data.get('legendary_action_prompt') for uid, data in events if uid == guest.id)
    guest_before = (await client.get(url, headers=guest_headers)).json()
    assert not guest_before.get('legendary_action_prompt')
    assert not guest_before['turn_states'].get(ward.id, {}).get('pending_indomitable')
    sent.reset_mock()
    skipped = await client.post(url + '/legendary-action/skip', headers=headers,
        json={key: boss[key] for key in ('combat_id', 'window_id')})
    assert skipped.status_code == 200 and skipped.json().get('reaction_prompt') is None, skipped.text
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all('pending_indomitable' not in str(data) for uid, data in events if uid == hero.user_id)
    assert any(data.get('reaction_prompt', {}).get('reactor_character_id') == ward.id
        for uid, data in events if uid == guest.id and data.get('reaction_prompt'))
    assert all('continuation' not in str(data) for _, data in events)
    prompt = (await client.get(url, headers=guest_headers)).json()['turn_states'][ward.id]['pending_indomitable']
    assert 'continuation' not in prompt
    request = choice(ward, combat, prompt)
    assert (await client.post(url + '/reaction', headers=headers, json=request)).status_code == 403
    if handoff:
        await db_session.refresh(session)
        set_character_control(session, ward, user_id=hero.user_id)
        await db_session.commit()
        assert (await client.post(url + '/reaction', headers=guest_headers, json=request)).status_code == 403
    combat_server_dice(d20=[18], damage=[1])
    sent.reset_mock()
    done = await client.post(url + '/reaction', headers=headers if handoff else guest_headers, json=request)
    assert done.status_code == 200, done.text
    assert not done.json()['legendary_action_prompt']
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all(not data.get('legendary_action_prompt') for _, data in events)
    await db_session.refresh(ward)
    assert ward.hp_current == 58 and ward.class_resources['indomitable_remaining'] == 1
    replay = (await client.post(url + '/end-turn', headers=headers, json=command)).json()
    assert not replay['pending_save'] and replay['reaction_prompt'] is None
    assert not replay['legendary_action_prompt'] and replay['turn_start_hazard']['hp_after'] == 58


@pytest.mark.parametrize('same_character', [False, True])
async def test_counterspell_then_next_turn_hazard(client, db_session, turn_hazard_battle,
        combat_server_dice, monkeypatch, same_character):
    from services import ai_combat_agent
    from services.dnd_rules import calc_derived
    session, hero, ward, combat, headers, url = turn_hazard_battle
    caster = ward if same_character else hero
    caster.level, caster.subclass = 19, 'Eldritch Knight'
    caster.derived = calc_derived('Fighter', 19, caster.ability_scores, 'Eldritch Knight')
    caster.known_spells, caster.spell_slots = ['反制法术'], {'3rd': 3}
    enemy = {**session.game_state['enemies'][0], 'known_spells': ['火球术'], 'spell_slots': {'3rd': 1},
        'equipment': {'gear': ['Component Pouch']},
        'derived': {'hp_max': 100, 'ac': 10, 'spell_save_dc': 14, 'spell_attack_bonus': 6}}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.turn_order = [combat.turn_order[-1], combat.turn_order[1], combat.turn_order[0]]
    # A planned Fireball must not include its caster in the blast, and this
    # position still permits the player's 60-foot Counterspell reaction.
    combat.entity_positions = {**combat.entity_positions, 'enemy': {'x': 9, 'y': 1}}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '火球术',
        'target_id': caster.id, '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr('api.combat.reactions.narrate_action', AsyncMock(return_value=None))
    first = await client.post(url + '/ai-turn', headers=headers,
        json={'expected_turn_token': turn_token(combat)})
    assert first.status_code == 200, first.text
    prompt = first.json()['reaction_prompt']
    assert prompt and prompt['reactor_character_id'] == caster.id and prompt['trigger'] == 'spell_cast', first.text
    counter = {**choice(caster, combat, prompt, 'counterspell'), 'target_id': 'enemy'}
    combat_server_dice(d20=[1], damage=[5])
    second = await client.post(url + '/reaction', headers=headers, json=counter)
    assert second.status_code == 200, second.text
    assert second.json()['pending_save'] and second.json()['turn_start_hazard']['pending_save']
    assert second.json()['reaction_prompt']['reactor_character_id'] == ward.id
    combat_server_dice(d20=[18], damage=[1])
    done = await client.post(url + '/reaction', headers=headers,
        json=choice(ward, combat, second.json()['reaction_prompt']))
    assert done.status_code == 200, done.text
    replay = await client.post(url + '/reaction', headers=headers, json=counter)
    assert replay.status_code == 200, replay.text
    assert not replay.json()['pending_save'] and replay.json()['reaction_prompt'] is None
    assert replay.json()['turn_start_hazard']['hp_after'] == 58
    assert not replay.json().get('turn_state', {}).get('pending_indomitable')
    if same_character:
        assert not replay.json()['turn_state']['reaction_used']
    await db_session.refresh(caster)
    assert caster.spell_slots == {'3rd': 2} and decision.await_count == 1


async def test_changed_turn_hazard_position_rejects_without_spending(client, db_session,
        turn_hazard_battle, combat_server_dice):
    _, _, ward, combat, headers, url = turn_hazard_battle
    combat_server_dice(d20=[1], damage=[5])
    waiting = await client.post(url + '/end-turn', headers=headers, json=turn_request(combat))
    assert waiting.status_code == 200, waiting.text
    await db_session.refresh(combat)
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 4, 'y': 2}}
    await db_session.commit()
    result = await client.post(url + '/reaction', headers=headers,
        json=choice(ward, combat, waiting.json()['reaction_prompt']))
    assert result.status_code == 409, result.text
    await db_session.refresh(ward)
    assert ward.hp_current == 60 and ward.class_resources['indomitable_remaining'] == 2


@pytest.mark.parametrize('mode', ['success', 'empty', 'ai'])
async def test_turn_hazard_without_human_choice_keeps_immediate_result(client, db_session,
        turn_hazard_battle, combat_server_dice, mode):
    from services.character_control_service import set_character_control
    session, _, ward, combat, headers, url = turn_hazard_battle
    if mode == 'empty': ward.class_resources = {'indomitable_remaining': 0}
    if mode == 'ai':
        set_character_control(session, ward, user_id=None)
        combat.turn_order = [{**entry, 'is_player': False} if entry['character_id'] == ward.id else entry
            for entry in combat.turn_order]
    await db_session.commit()
    combat_server_dice(d20=[18] if mode == 'success' else [1, 18], damage=[5])
    result = await client.post(url + '/end-turn', headers=headers, json=turn_request(combat))
    assert result.status_code == 200, result.text
    assert not result.json().get('pending_save') and not result.json().get('reaction_prompt')
    assert result.json()['turn_start_hazard']['trigger'] == 'turn_start'
    await db_session.refresh(ward)
    assert ward.hp_current == (55 if mode == 'empty' else 58)
    assert ward.class_resources['indomitable_remaining'] == {'success': 2, 'empty': 0, 'ai': 1}[mode]


async def test_ai_shield_choice_then_turn_hazard_updates_child_receipt(client, db_session,
        turn_hazard_battle, combat_server_dice, monkeypatch):
    from services import ai_combat_agent
    from services.dnd_rules import calc_derived
    session, hero, ward, combat, headers, url = turn_hazard_battle
    hero.subclass = 'Eldritch Knight'
    hero.derived = calc_derived('Fighter', 13, hero.ability_scores, hero.subclass)
    hero.known_spells, hero.spell_slots = ['护盾术'], {'1st': 4}
    session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0],
        'known_spells': ['魔法飞弹'], 'spell_slots': {'1st': 2},
        'derived': {'hp_max': 100, 'ac': 10, 'spell_save_dc': 14, 'spell_attack_bonus': 6}}]}
    combat.turn_order = [combat.turn_order[-1], combat.turn_order[1], combat.turn_order[0]]
    combat.entity_positions = {**combat.entity_positions, 'enemy': {'x': 1, 'y': 0}}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '魔法飞弹',
        'target_id': hero.id, '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    first = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': turn_token(combat)})
    assert first.status_code == 200, first.text
    shield = choice(hero, combat, first.json()['reaction_prompt'], 'shield')
    combat_server_dice(d20=[1], damage=[5])
    second = await client.post(url + '/reaction', headers=headers, json=shield)
    assert second.status_code == 200 and second.json()['pending_save'], second.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_indomitable']
    combat_server_dice(d20=[18], damage=[1])
    done = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, prompt))
    assert done.status_code == 200, done.text
    replay = await client.post(url + '/reaction', headers=headers, json=shield)
    assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
    assert replay.json()['turn_start_hazard']['hp_after'] == 58
    await db_session.refresh(hero)
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert hero.hp_current == 60 and hero.spell_slots == {'1st': 3}
    assert ward.hp_current == 58 and ward.class_resources['indomitable_remaining'] == 1
    assert combat.current_turn_index == 1 and decision.await_count == 1


@pytest.mark.parametrize('victory', [False, True])
async def test_start_hazard_defers_cleanup_and_preserves_dying_turn(client, db_session,
        turn_hazard_battle, combat_server_dice, victory):
    session, hero, _, combat, headers, url = turn_hazard_battle
    hero.hp_current = 4
    session.game_state = {**session.game_state, 'companion_ids': []}
    if victory:
        session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0], 'hp_current': 0}]}
    combat.turn_order = [combat.turn_order[0]]
    combat.current_turn_index = 0
    combat.grid_data = {'1_1': deepcopy(combat.grid_data['1_2'])}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    command = turn_request(combat)
    start = await client.post(url + '/end-turn', headers=headers, json=command)
    assert start.status_code == 200 and start.json()['pending_save'], start.text
    request = choice(hero, combat, start.json()['reaction_prompt'], 'decline')
    done = await client.post(url + '/reaction', headers=headers, json=request)
    assert done.status_code == 200, done.text
    assert done.json()['combat_over'] == victory
    assert done.json()['outcome'] == ('victory' if victory else None)
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == done.json()
    replay = await client.post(url + '/end-turn', headers=headers, json=command)
    assert replay.status_code == 200 and replay.json()['combat_over'] == victory, replay.text
    assert not replay.json()['pending_save']
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.hp_current == 0 and session.combat_active == (not victory)
    if not victory:
        fresh = (await client.get(url, headers=headers)).json()
        assert not fresh['turn_states'][hero.id].get('pending_indomitable')
        assert fresh['entities'][hero.id]['life_state'] == 'dying'
