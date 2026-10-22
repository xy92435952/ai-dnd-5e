"""A failed terrain save pauses the paid route before HP or later cells change."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest
import pytest_asyncio

from api.auth import create_token
from models import CombatState
from services.dnd_rules import calc_derived

pytestmark = pytest.mark.integration


@pytest_asyncio.fixture
async def hazard_battle(db_session, sample_session, sample_character, sample_user):
    session, hero = sample_session, sample_character
    hero.level, hero.hp_current = 13, 60
    hero.derived = calc_derived('Fighter', 13, hero.ability_scores)
    hero.conditions, hero.condition_durations = [], {}
    hero.class_resources = {'indomitable_remaining': 2}
    session.combat_active = True
    session.game_state = {**session.game_state, 'enemies': [{'id': 'enemy', 'name': 'Watcher',
        'hp_current': 100, 'derived': {'hp_max': 100, 'ac': 10}}]}
    hazard = {'type': 'hazard', 'label': 'Fire jet', 'damage_dice': '1d6', 'damage_type': 'fire',
        'save_dc': 12, 'save_ability': 'dex', 'half_on_save': True}
    combat = CombatState(session_id=session.id, round_number=1, current_turn_index=0,
        turn_order=[{'character_id': hero.id, 'name': hero.name, 'is_player': True},
            {'character_id': 'enemy', 'name': 'Watcher', 'is_enemy': True}],
        entity_positions={hero.id: {'x': 1, 'y': 1}, 'enemy': {'x': 15, 'y': 10}},
        grid_data={'2_1': hazard}, turn_states={})
    db_session.add(combat)
    await db_session.commit()
    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    body = {'entity_id': hero.id, 'to_x': 3, 'to_y': 1, 'request_id': str(uuid4()),
        'combat_id': combat.id, 'expected_turn_token': f'1:0:{hero.id}'}
    return session, hero, combat, headers, body


def choice(hero, combat, prompt, kind='indomitable', **options):
    return {'character_id': hero.id, 'combat_id': combat.id, 'pending_reaction_id': prompt['pending_reaction_id'],
        'reaction_type': kind, **options}


@pytest.mark.parametrize('kind,reroll,damage,remaining', [
    ('indomitable', 18, 2, 1), ('indomitable', 1, 5, 1), ('decline', 18, 5, 2),
])
async def test_hazard_choice_retains_roll_and_paid_movement(client, db_session, hazard_battle,
        combat_server_dice, kind, reroll, damage, remaining):
    session, hero, combat, headers, body = hazard_battle
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[1], damage=[5])
    waiting = await client.post(url + '/move', headers=headers, json=body)
    assert waiting.status_code == 200, waiting.text
    pending = waiting.json()
    assert pending['pending_movement'] and pending['pending_save']
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == 60 and hero.class_resources['indomitable_remaining'] == 2
    assert combat.entity_positions[hero.id] == {'x': 2, 'y': 1}
    assert combat.turn_states[hero.id]['movement_used'] == 1
    assert (await client.post(url + '/move', headers=headers, json=body)).json() == pending
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][hero.id]['pending_indomitable']
    assert 'continuation' not in prompt
    assert (await client.post(url + '/move', headers=headers, json={**body, 'request_id': str(uuid4())})).status_code == 409
    combat_server_dice(d20=[reroll], damage=[1])
    request = choice(hero, combat, prompt, kind)
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=request) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    result = a.json()
    assert not result['pending_movement'] and not result['pending_save']
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == 60 - damage
    assert hero.class_resources['indomitable_remaining'] == remaining
    assert combat.turn_states[hero.id]['movement_used'] == 2
    assert not combat.turn_states[hero.id]['reaction_used']
    assert combat.entity_positions[hero.id] == {'x': 3, 'y': 1}
    hazard = result['movement_result']['hazard_results'][0]
    assert hazard['rolled_damage'] == 5 and hazard['final_damage'] == damage
    assert (await client.post(url + '/move', headers=headers, json=body)).json() == result['movement_result']
    assert (await client.post(url + '/reaction', headers=headers, json={**request, 'reaction_type': 'decline' if kind == 'indomitable' else 'indomitable'})).status_code == 409


async def test_two_hazards_keep_completed_damage_and_refresh_prior_receipt(client, db_session,
        hazard_battle, combat_server_dice):
    session, hero, combat, headers, body = hazard_battle
    combat.grid_data = {**combat.grid_data, '3_1': {**combat.grid_data['2_1'], 'label': 'Second jet'}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[1], damage=[5])
    first = (await client.post(url + '/move', headers=headers, json=body)).json()
    first_request = choice(hero, combat, first['reaction_prompt'])
    combat_server_dice(d20=[18, 1], damage=[3])
    second = await client.post(url + '/reaction', headers=headers, json=first_request)
    assert second.status_code == 200, second.text
    assert second.json()['pending_movement'] and second.json()['pending_save']
    await db_session.refresh(hero)
    assert hero.hp_current == 58 and hero.class_resources['indomitable_remaining'] == 1
    combat_server_dice(d20=[18], damage=[1])
    last = await client.post(url + '/reaction', headers=headers,
        json=choice(hero, combat, second.json()['reaction_prompt']))
    assert last.status_code == 200, last.text
    assert not last.json()['pending_movement']
    await db_session.refresh(hero)
    assert hero.hp_current == 57 and hero.class_resources['indomitable_remaining'] == 0
    assert [h['rolled_damage'] for h in last.json()['movement_result']['hazard_results']] == [5, 3]
    replay = (await client.post(url + '/reaction', headers=headers, json=first_request)).json()
    assert not replay['pending_movement'] and replay['actor_state']['hp_current'] == 57


@pytest.mark.parametrize('mode', ['success', 'no_resource', 'no_save'])
async def test_hazard_without_eligible_choice_finishes_immediately(client, db_session, hazard_battle,
        combat_server_dice, mode):
    session, hero, combat, headers, body = hazard_battle
    if mode == 'no_resource':
        hero.class_resources = {'indomitable_remaining': 0}
    if mode == 'no_save':
        combat.grid_data = {'2_1': {'type': 'hazard', 'damage_dice': '1d6'}}
    await db_session.commit()
    combat_server_dice(d20=[18 if mode == 'success' else 1], damage=[5])
    result = await client.post(f'/game/combat/{session.id}/move', headers=headers, json=body)
    assert result.status_code == 200, result.text
    assert not result.json().get('pending_movement')
    await db_session.refresh(hero)
    assert hero.hp_current == (58 if mode == 'success' else 55)


async def add_passenger(db, battle):
    from models import Character
    from services.character_control_service import set_character_control
    session, hero, combat, _, _ = battle
    passenger = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id,
        is_player=False, name='Passenger', race='Human', char_class='Fighter', level=13,
        ability_scores=deepcopy(hero.ability_scores), derived=deepcopy(hero.derived), hp_current=60,
        class_resources={'indomitable_remaining': 2}, conditions=['grappled'],
        condition_durations={'grappled': {'source_id': hero.id}})
    db.add(passenger)
    session.game_state = {**session.game_state, 'companion_ids': [passenger.id]}
    set_character_control(session, passenger, user_id=hero.user_id)
    combat.entity_positions = {**combat.entity_positions, passenger.id: {'x': 1, 'y': 2}}
    combat.grid_data = {**combat.grid_data, '2_2': deepcopy(combat.grid_data['2_1'])}
    await db.commit()
    return passenger


async def test_carrier_then_passenger_saves_do_not_repeat_paid_cell(client, db_session,
        hazard_battle, combat_server_dice):
    session, hero, combat, headers, body = hazard_battle
    passenger = await add_passenger(db_session, hazard_battle)
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[1], damage=[5])
    first = (await client.post(url + '/move', headers=headers, json=body)).json()
    response = await client.post(url + '/reaction', headers=headers,
        json=choice(hero, combat, first['reaction_prompt'], 'decline'))
    assert response.status_code == 200, response.text
    assert response.json()['reaction_prompt']['reactor_character_id'] == passenger.id
    await db_session.refresh(hero)
    await db_session.refresh(passenger)
    await db_session.refresh(combat)
    assert hero.hp_current == 55 and passenger.hp_current == 60
    assert combat.turn_states[hero.id]['movement_used'] == 2
    combat_server_dice(d20=[18], damage=[1])
    result = await client.post(url + '/reaction', headers=headers,
        json=choice(passenger, combat, response.json()['reaction_prompt']))
    assert result.status_code == 200, result.text
    assert not result.json()['pending_movement']
    await db_session.refresh(hero)
    await db_session.refresh(passenger)
    await db_session.refresh(combat)
    assert hero.hp_current == 55 and passenger.hp_current == 58
    assert combat.turn_states[hero.id]['movement_used'] == 4
    assert passenger.class_resources['indomitable_remaining'] == 1
    assert combat.entity_positions[passenger.id] == {'x': 3, 'y': 2}
    assert result.json()['movement_result']['grapple_drag']['targets'][0]['hazard_result']['rolled_damage'] == 5


@pytest.mark.parametrize('after_commit', [False, True])
async def test_hazard_save_commit_failure_recovers_once(client, db_session, hazard_battle,
        combat_server_dice, monkeypatch, after_commit):
    from services import state_revision_service
    session, hero, combat, headers, body = hazard_battle
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[1], damage=[5])
    waiting = (await client.post(url + '/move', headers=headers, json=body)).json()
    request = choice(hero, combat, waiting['reaction_prompt'])
    original = state_revision_service.commit_revisioned
    async def fail(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await original(db, session, **kwargs)
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('hazard commit fault')
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fail)
    combat_server_dice(d20=[18], damage=[1])
    with pytest.raises(RuntimeError, match='hazard commit fault'):
        await client.post(url + '/reaction', headers=headers, json=request)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', original)
    done = await client.post(url + '/reaction', headers=headers, json=request)
    assert done.status_code == 200, done.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == 58 and hero.class_resources['indomitable_remaining'] == 1
    assert combat.turn_states[hero.id]['movement_used'] == 2
    assert not done.json()['pending_movement']


async def test_displaced_waiting_target_rejects_without_resource_or_damage(client, db_session,
        hazard_battle, combat_server_dice):
    session, hero, combat, headers, body = hazard_battle
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[1], damage=[5])
    waiting = (await client.post(url + '/move', headers=headers, json=body)).json()
    await db_session.refresh(combat)
    combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 4, 'y': 1}}
    await db_session.commit()
    result = await client.post(url + '/reaction', headers=headers, json=choice(hero, combat, waiting['reaction_prompt']))
    assert result.status_code == 409, result.text
    await db_session.refresh(hero)
    assert hero.hp_current == 60 and hero.class_resources['indomitable_remaining'] == 2


async def test_guest_hazard_prompt_and_handoff(client, db_session, hazard_battle, combat_server_dice, monkeypatch):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, hero, combat, headers, body = hazard_battle
    passenger = await add_passenger(db_session, hazard_battle)
    guest = User(id=str(uuid4()), username='hazard-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    passenger.user_id, passenger.is_player = guest.id, True
    set_character_control(session, passenger, user_id=guest.id)
    combat.grid_data = {'2_2': combat.grid_data['2_2']}
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=passenger.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    combat_server_dice(d20=[1], damage=[5])
    url = f'/game/combat/{session.id}'
    waiting = await client.post(url + '/move', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json().get('reaction_prompt') is None, waiting.text
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all('pending_indomitable' not in str(data) for uid, data in events if uid == hero.user_id)
    assert all('ordinary_move' not in str(data) for _, data in events)
    prompt = (await client.get(url, headers=guest_headers)).json()['turn_states'][passenger.id]['pending_indomitable']
    assert 'continuation' not in prompt
    request = choice(passenger, combat, prompt)
    assert (await client.post(url + '/reaction', headers=headers, json=request)).status_code == 403
    await db_session.refresh(session)
    set_character_control(session, passenger, user_id=hero.user_id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=guest_headers, json=request)).status_code == 403
    combat_server_dice(d20=[18], damage=[1])
    result = await client.post(url + '/reaction', headers=headers, json=request)
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    await db_session.refresh(passenger)
    assert passenger.hp_current == 58 and passenger.class_resources['indomitable_remaining'] == 1


@pytest.mark.parametrize('actor_kind', ['companion', 'enemy'])
async def test_ai_movement_automatically_rerolls_hazard_once(client, db_session, hazard_battle,
        combat_server_dice, monkeypatch, actor_kind):
    from unittest.mock import AsyncMock
    from services import ai_combat_agent
    from services.character_control_service import set_character_control
    session, hero, combat, headers, _ = hazard_battle
    if actor_kind == 'companion':
        actor = await add_passenger(db_session, hazard_battle)
        actor.conditions, actor.condition_durations = [], {}
        set_character_control(session, actor, user_id=None)
        identity = actor.id
        entry = {'character_id': identity, 'name': actor.name, 'is_player': False, 'is_enemy': False}
    else:
        identity = 'enemy'
        enemy = {**session.game_state['enemies'][0], 'char_class': 'Fighter', 'level': 13,
            'class_resources': {'indomitable_remaining': 2}, 'ability_scores': deepcopy(hero.ability_scores),
            'derived': deepcopy(hero.derived), 'speed': 30}
        session.game_state = {**session.game_state, 'enemies': [enemy]}
        entry = {'character_id': identity, 'name': enemy['name'], 'is_enemy': True}
    combat.turn_order = [entry, {'character_id': hero.id, 'name': hero.name, 'is_player': True}]
    target_id = 'enemy' if actor_kind == 'companion' else hero.id
    combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 12, 'y': 1},
        identity: {'x': 1, 'y': 1}, target_id: {'x': 4, 'y': 1}}
    combat.grid_data = {**{f'{x}_{y}': 'wall' for x in range(20) for y in range(12) if y != 1},
        '2_1': combat.grid_data['2_1']}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'disengage', 'target_id': target_id,
        'reason': 'fixed', '_planned': True, '_destination': {'x': 3, 'y': 1}})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(d20=[1, 18], damage=[5])
    result = await client.post(f'/game/combat/{session.id}/ai-turn', headers=headers,
        json={'expected_turn_token': f'1:0:{identity}'})
    assert result.status_code == 200, result.text
    assert not result.json().get('pending_movement')
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert combat.entity_positions[identity] == {'x': 3, 'y': 1}
    if actor_kind == 'companion':
        await db_session.refresh(actor)
        assert actor.hp_current == 58 and actor.class_resources['indomitable_remaining'] == 1
    else:
        enemy = session.game_state['enemies'][0]
        assert enemy['hp_current'] == 98 and enemy['class_resources']['indomitable_remaining'] == 1
    assert decision.await_count == 1


@pytest.mark.parametrize('conditions', [['grappled', 'restrained'], ['grappled', 'paralyzed']])
async def test_passenger_disadvantage_or_automatic_failure(client, db_session, hazard_battle,
        combat_server_dice, conditions):
    session, hero, combat, headers, body = hazard_battle
    passenger = await add_passenger(db_session, hazard_battle)
    passenger.conditions = conditions
    combat.grid_data = {'2_2': combat.grid_data['2_2']}
    await db_session.commit()
    combat_server_dice(d20=[1, 18], damage=[5])
    url = f'/game/combat/{session.id}'
    result = await client.post(url + '/move', headers=headers, json=body)
    assert result.status_code == 200, result.text
    if 'paralyzed' in conditions:
        assert not result.json().get('pending_movement')
        await db_session.refresh(passenger)
        assert passenger.hp_current == 55 and passenger.class_resources['indomitable_remaining'] == 2
    else:
        prompt = result.json()['reaction_prompt']
        assert prompt['save_result']['disadvantage'] and prompt['save_result']['other_roll'] == 18
        assert len(prompt['options']) == 2
        combat_server_dice(d20=[18], damage=[1])
        result = await client.post(url + '/reaction', headers=headers,
            json=choice(passenger, combat, prompt, indomitable_die='used'))
        assert result.status_code == 200, result.text
        assert result.json()['dice_roll']['rolls'] == [18]
        await db_session.refresh(passenger)
        assert passenger.hp_current == 58 and passenger.class_resources['indomitable_remaining'] == 1


async def test_hazard_downs_mover_after_decline_and_stops_remaining_route(client, db_session,
        hazard_battle, combat_server_dice):
    session, hero, combat, headers, body = hazard_battle
    hero.hp_current = 3
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    url = f'/game/combat/{session.id}'
    result = (await client.post(url + '/move', headers=headers, json=body)).json()
    done = await client.post(url + '/reaction', headers=headers,
        json=choice(hero, combat, result['reaction_prompt'], 'decline'))
    assert done.status_code == 200, done.text
    assert not done.json()['pending_movement']
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == 0 and combat.entity_positions[hero.id] == {'x': 2, 'y': 1}
    assert combat.turn_states[hero.id]['movement_used'] == 1
    assert done.json()['movement_result']['movement_stop']['reason'] == 'incapacitated'


async def test_jump_landing_hazard_resumes_without_paying_or_landing_twice(client, db_session,
        hazard_battle, combat_server_dice):
    session, hero, combat, headers, body = hazard_battle
    hero.ability_scores = {**hero.ability_scores, 'str': 20}
    hero.derived = calc_derived('Fighter', 13, hero.ability_scores)
    combat.grid_data = {'3_1': combat.grid_data['2_1']}
    body = {**body, 'jump_mode': 'standing'}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[1], damage=[5])
    waiting = await client.post(url + '/move', headers=headers, json=body)
    assert waiting.status_code == 200, waiting.text
    assert waiting.json()['pending_movement']
    await db_session.refresh(combat)
    assert combat.turn_states[hero.id]['movement_used'] == 2
    assert 'jump_in_flight' not in combat.turn_states[hero.id]
    combat_server_dice(d20=[18], damage=[1])
    done = await client.post(url + '/reaction', headers=headers,
        json=choice(hero, combat, waiting.json()['reaction_prompt']))
    assert done.status_code == 200, done.text
    assert not done.json()['pending_movement']
    assert done.json()['movement_result']['movement']['jump']['landed']
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == 58 and combat.turn_states[hero.id]['movement_used'] == 2


async def test_opportunity_shield_then_hazard_updates_both_child_receipts(client, db_session,
        hazard_battle, combat_server_dice):
    session, hero, combat, headers, body = hazard_battle
    hero.subclass = 'Eldritch Knight'
    hero.known_spells, hero.spell_slots = ['Shield'], {'1st': 1}
    hero.derived = {**hero.derived, 'ac': 15}
    enemy = {**session.game_state['enemies'][0], 'actions': [{'name': 'Club', 'type': 'melee_attack',
        'attack_bonus': 8, 'damage_dice': '1d6', 'damage_type': 'bludgeoning'}]}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.entity_positions = {**combat.entity_positions, 'enemy': {'x': 0, 'y': 1}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[10], damage=[3])
    waiting = await client.post(url + '/move', headers=headers, json=body)
    assert waiting.status_code == 200, waiting.text
    shield = choice(hero, combat, waiting.json()['reaction_prompt'], 'shield')
    combat_server_dice(d20=[1], damage=[5])
    hazard = await client.post(url + '/reaction', headers=headers, json=shield)
    assert hazard.status_code == 200 and hazard.json()['pending_save'], hazard.text
    assert hazard.json()['reaction_prompt']['trigger'] == 'failed_saving_throw'
    combat_server_dice(d20=[18], damage=[1])
    done = await client.post(url + '/reaction', headers=headers,
        json=choice(hero, combat, hazard.json()['reaction_prompt']))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    await db_session.refresh(hero)
    assert hero.hp_current == 58 and hero.spell_slots == {'1st': 0}
    replay = (await client.post(url + '/reaction', headers=headers, json=shield)).json()
    assert not replay['pending_movement'] and replay['actor_state']['hp_current'] == 58
    assert len(replay['movement_result']['opportunity_attacks']) == 1
