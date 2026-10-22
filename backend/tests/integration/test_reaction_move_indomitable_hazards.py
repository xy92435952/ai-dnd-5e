"""Reaction routes retain their paid step while a participant chooses a terrain save."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.combat_move_continuation_service import PENDING_MOVE
from services.combat_turn_state_service import DEFAULT_TURN_STATE
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_battle_master_trip import trip_battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle, hit_to_movement  # noqa: F401
from tests.integration.test_ready_move_defenses import arm_move
from tests.integration.test_indomitable_hazards import choice
from tests.ready_trigger_helpers import post_with_ready_release

pytestmark = pytest.mark.integration

HAZARD = {'type': 'hazard', 'label': 'Fire jet', 'damage_dice': '1d6', 'damage_type': 'fire',
    'save_dc': 12, 'save_ability': 'dex', 'half_on_save': True}


async def prepare_root(client, db, fixture, root_kind='maneuver'):
    session, combat, hero, actor, headers, _, _ = fixture
    actor.level, actor.hp_current = 13, 60
    actor.derived = calc_derived('Fighter', 13, actor.ability_scores)
    actor.class_resources = {'indomitable_remaining': 2}
    set_character_control(session, actor, user_id=hero.user_id)
    combat.grid_data = {'4_6': deepcopy(HAZARD)}
    combat.turn_states = {**combat.turn_states, hero.id: {**DEFAULT_TURN_STATE, **combat.turn_states[hero.id]}}
    await db.commit()
    if root_kind == 'maneuver':
        url, damage, body, _ = await hit_to_movement(client, fixture)
        for item in (session, combat, hero, actor):
            await db.refresh(item)
        return url, '/reaction', body, damage
    arm_move(combat, actor, hero, {'x': 3, 'y': 6})
    await db.commit()
    body = {'entity_id': hero.id, 'to_x': 5, 'to_y': 4, 'request_id': str(uuid4()),
        'combat_id': combat.id, 'expected_turn_token': f'1:0:{hero.id}'}
    return f'/game/combat/{session.id}', '/move', body, None


@pytest.mark.parametrize('root_kind', ['maneuver', 'ready'])
@pytest.mark.parametrize('kind,reroll,damage,remaining', [
    ('indomitable', 18, 2, 1), ('indomitable', 1, 5, 1), ('decline', 18, 5, 2),
])
async def test_hazard_resumes_paid_reaction_route(client, db_session, maneuver_battle,
        combat_server_dice, root_kind, kind, reroll, damage, remaining):
    _, combat, hero, actor, headers, _, _ = maneuver_battle
    url, endpoint, body, damage_body = await prepare_root(client, db_session, maneuver_battle, root_kind)
    combat_server_dice(d20=[1], damage=[5])
    start = await post_with_ready_release(client, url, endpoint, headers=headers, json=body)
    assert start.status_code == 200, start.text
    waiting = start.json()
    assert waiting['pending_movement'] and waiting['pending_save']
    assert waiting['reaction_prompt']['reactor_character_id'] == actor.id
    assert (await client.post(url + endpoint, headers=headers, json=body)).json() == waiting
    await db_session.refresh(combat)
    await db_session.refresh(actor)
    assert combat.entity_positions[actor.id] == {'x': 4, 'y': 6} and actor.hp_current == 60
    assert combat.turn_states[actor.id]['reaction_used']
    assert combat.turn_states[actor.id]['movement_used'] == 25
    assert combat.turn_states[actor.id][PENDING_MOVE]['result']['cost_ft'] == 5
    snapshot = (await client.get(url, headers=headers)).json()
    assert 'continuation' not in str(snapshot) and 'movement_depth' not in str(snapshot)
    request = choice(actor, combat, waiting['reaction_prompt'], kind)
    combat_server_dice(d20=[reroll], damage=[1])
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=request) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json() and not a.json()['pending_movement']
    await db_session.refresh(combat)
    await db_session.refresh(actor)
    assert actor.hp_current == 60 - damage and actor.class_resources['indomitable_remaining'] == remaining
    assert combat.entity_positions[actor.id] == {'x': 3, 'y': 6}
    assert combat.turn_states[actor.id]['movement_used'] == 25
    assert PENDING_MOVE not in combat.turn_states[actor.id]
    root = (await client.post(url + endpoint, headers=headers, json=body)).json()
    assert not root['pending_movement'] and root['reaction_prompt'] is None
    if root_kind == 'maneuver':
        assert root['reaction_effect']['cost_ft'] == 10
        assert len(root['reaction_effect']['hazards']) == 1
        assert root['reaction_effect']['hazards'][0]['rolled_damage'] == 5
        assert not (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json()['pending_movement']
    else:
        assert combat.entity_positions[hero.id] == {'x': 5, 'y': 4}
        assert combat.turn_states[hero.id]['movement_used'] == 1
        ready = root['ready_action_results'][0]
        assert ready['cost_ft'] == 10 and len(ready['hazards']) == 1
        assert ready['hazards'][0]['rolled_damage'] == 5


@pytest.mark.parametrize('root_kind', ['maneuver', 'ready'])
async def test_two_hazard_cells_refresh_earlier_choices(client, db_session, maneuver_battle,
        combat_server_dice, root_kind):
    _, combat, _, actor, headers, _, _ = maneuver_battle
    url, endpoint, body, _ = await prepare_root(client, db_session, maneuver_battle, root_kind)
    combat.grid_data = {**combat.grid_data, '3_6': deepcopy(HAZARD)}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    first = await post_with_ready_release(client, url, endpoint, headers=headers, json=body)
    assert first.status_code == 200, first.text
    first_choice = choice(actor, combat, first.json()['reaction_prompt'], 'decline')
    second = await client.post(url + '/reaction', headers=headers, json=first_choice)
    assert second.status_code == 200 and second.json()['pending_movement'], second.text
    assert second.json()['reaction_prompt']['pending_reaction_id'] != first_choice['pending_reaction_id']
    await db_session.refresh(actor)
    assert actor.hp_current == 55
    combat_server_dice(d20=[18], damage=[1])
    done = await client.post(url + '/reaction', headers=headers,
        json=choice(actor, combat, second.json()['reaction_prompt']))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    replay = await client.post(url + '/reaction', headers=headers, json=first_choice)
    assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
    assert replay.json()['reaction_prompt'] is None
    await db_session.refresh(actor)
    assert actor.hp_current == 53 and actor.class_resources['indomitable_remaining'] == 1


async def add_passenger(db, fixture):
    session, combat, hero, actor, _, _, _ = fixture
    passenger = Character(id=str(uuid4()), user_id=hero.user_id, session_id=session.id, name='Passenger',
        char_class='Fighter', race='Human', level=13, hp_current=60, is_player=False,
        ability_scores=deepcopy(actor.ability_scores), derived=deepcopy(actor.derived),
        class_resources={'indomitable_remaining': 2}, conditions=['grappled'],
        condition_durations={'grappled': {'source_id': actor.id}})
    db.add(passenger)
    await db.flush()
    actor.derived = {**actor.derived, 'base_speed': 60}
    session.game_state = {**session.game_state, 'companion_ids': [actor.id, passenger.id]}
    set_character_control(session, passenger, user_id=hero.user_id)
    combat.entity_positions = {**combat.entity_positions, passenger.id: {'x': 5, 'y': 7}}
    combat.grid_data = {**combat.grid_data, '4_7': deepcopy(HAZARD)}
    await db.commit()
    return passenger


@pytest.mark.parametrize('root_kind', ['maneuver', 'ready'])
async def test_carrier_and_dragged_passenger_each_choose_once(client, db_session, maneuver_battle,
        combat_server_dice, root_kind):
    _, combat, _, actor, headers, _, _ = maneuver_battle
    url, endpoint, body, _ = await prepare_root(client, db_session, maneuver_battle, root_kind)
    passenger = await add_passenger(db_session, maneuver_battle)
    combat_server_dice(d20=[1], damage=[5])
    first = await post_with_ready_release(client, url, endpoint, headers=headers, json=body)
    assert first.status_code == 200, first.text
    second = await client.post(url + '/reaction', headers=headers,
        json=choice(actor, combat, first.json()['reaction_prompt'], 'decline'))
    assert second.status_code == 200, second.text
    assert second.json()['reaction_prompt']['reactor_character_id'] == passenger.id
    await db_session.refresh(combat)
    await db_session.refresh(passenger)
    assert passenger.hp_current == 60
    assert combat.turn_states[actor.id][PENDING_MOVE]['result']['cost_ft'] == 5
    combat_server_dice(d20=[18], damage=[1])
    done = await client.post(url + '/reaction', headers=headers,
        json=choice(passenger, combat, second.json()['reaction_prompt']))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    await db_session.refresh(actor)
    await db_session.refresh(passenger)
    await db_session.refresh(combat)
    assert actor.hp_current == 55 and passenger.hp_current == 58
    assert combat.entity_positions[actor.id] == {'x': 3, 'y': 6}
    assert combat.entity_positions[passenger.id] == {'x': 3, 'y': 7}
    assert not combat.turn_states[passenger.id]['reaction_used']


async def test_same_actor_nested_ready_hazard_preserves_both_frames(client, db_session, maneuver_battle,
        combat_server_dice):
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, endpoint, body, _ = await prepare_root(client, db_session, maneuver_battle, 'ready')
    hero.level, hero.hp_current = 13, 60
    hero.derived = calc_derived('Fighter', 13, hero.ability_scores, 'Battle Master')
    hero.class_resources = {**hero.class_resources, 'indomitable_remaining': 2}
    arm_move(combat, hero, actor, {'x': 5, 'y': 3})
    combat.grid_data = {'5_3': deepcopy(HAZARD)}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    start = await post_with_ready_release(client, url, endpoint, headers=headers, json=body)
    assert start.status_code == 200 and start.json()['pending_movement'], start.text
    await db_session.refresh(combat)
    frame = combat.turn_states[hero.id][PENDING_MOVE]
    assert frame['depth'] == 2 and len(frame['outer_frames']) == 1
    assert frame['outer_frames'][0].get('depth', 0) == 0
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][hero.id]['pending_indomitable']
    combat_server_dice(d20=[18], damage=[1])
    done = await client.post(url + '/reaction', headers=headers, json=choice(hero, combat, prompt))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == 58 and hero.class_resources['indomitable_remaining'] == 1
    assert combat.entity_positions[hero.id] == {'x': 5, 'y': 3}
    assert combat.entity_positions[actor.id] == {'x': 3, 'y': 6}
    assert combat.turn_states[hero.id]['movement_used'] == 1
    assert all(PENDING_MOVE not in state for state in combat.turn_states.values())
    replay = (await client.post(url + endpoint, headers=headers, json=body)).json()
    assert not replay['pending_movement'] and replay['reaction_prompt'] is None
    nested = replay['ready_action_results'][0]['ready_action_results'][0]
    assert len(nested['hazards']) == 1 and nested['hazards'][0]['rolled_damage'] == 5


@pytest.mark.parametrize('root_kind', ['maneuver', 'ready'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_hazard_choice_commit_failure_does_not_repeat_move(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, root_kind, after_commit):
    from services import state_revision_service, combat_reaction_move_continuation_service
    _, combat, _, actor, headers, _, _ = maneuver_battle
    url, endpoint, body, _ = await prepare_root(client, db_session, maneuver_battle, root_kind)
    combat_server_dice(d20=[1], damage=[5])
    start = await post_with_ready_release(client, url, endpoint, headers=headers, json=body)
    assert start.status_code == 200, start.text
    request = choice(actor, combat, start.json()['reaction_prompt'])
    original = state_revision_service.commit_revisioned
    async def fail(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await original(db, session, **kwargs)
        if after_commit: await original(db, session, **kwargs)
        raise RuntimeError('reaction hazard commit fault')
    monkeypatch.setattr(combat_reaction_move_continuation_service, 'commit_revisioned', fail)
    combat_server_dice(d20=[18], damage=[1])
    with pytest.raises(RuntimeError, match='reaction hazard commit fault'):
        await client.post(url + '/reaction', headers=headers, json=request)
    monkeypatch.setattr(combat_reaction_move_continuation_service, 'commit_revisioned', original)
    done = await client.post(url + '/reaction', headers=headers, json=request)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == done.json()
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.hp_current == 58 and actor.class_resources['indomitable_remaining'] == 1
    assert combat.entity_positions[actor.id] == {'x': 3, 'y': 6}
    assert combat.turn_states[actor.id]['movement_used'] == 25


@pytest.mark.parametrize('root_kind', ['maneuver', 'ready'])
@pytest.mark.parametrize('handoff', [False, True])
async def test_guest_passenger_hazard_privacy_and_current_owner(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, root_kind, handoff):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.ws_manager import ws_manager
    session, combat, hero, actor, host, _, _ = maneuver_battle
    url, endpoint, body, _ = await prepare_root(client, db_session, maneuver_battle, root_kind)
    passenger = await add_passenger(db_session, maneuver_battle)
    guest = User(id=str(uuid4()), username='reaction-hazard-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    passenger.user_id, passenger.is_player = guest.id, True
    set_character_control(session, passenger, user_id=guest.id)
    combat.grid_data = {'4_7': deepcopy(HAZARD)}
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=passenger.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    combat_server_dice(d20=[1], damage=[5])
    start = await post_with_ready_release(client, url, endpoint, headers=host, json=body)
    assert start.status_code == 200 and start.json()['pending_movement'], start.text
    assert start.json().get('reaction_prompt') is None
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all(PENDING_MOVE not in str(data) and 'movement_depth' not in str(data) for _, data in events)
    assert all('pending_indomitable' not in str(data) for uid, data in events if uid == hero.user_id)
    prompt = (await client.get(url, headers=guest_headers)).json()['turn_states'][passenger.id]['pending_indomitable']
    assert 'continuation' not in prompt
    request = choice(passenger, combat, prompt)
    assert (await client.post(url + '/reaction', headers=host, json=request)).status_code == 403
    if handoff:
        await db_session.refresh(session)
        set_character_control(session, passenger, user_id=hero.user_id)
        await db_session.commit()
        assert (await client.post(url + '/reaction', headers=guest_headers, json=request)).status_code == 403
    combat_server_dice(d20=[18], damage=[1])
    done = await client.post(url + '/reaction', headers=host if handoff else guest_headers, json=request)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    await db_session.refresh(passenger)
    assert passenger.hp_current == 58 and passenger.class_resources['indomitable_remaining'] == 1
    assert not (await client.post(url + endpoint, headers=host, json=body)).json()['pending_movement']


@pytest.mark.parametrize('mode', ['down', 'concentration', 'evasive', 'resource_lost', 'displaced', 'ai'])
async def test_hazard_preserves_movement_limits_and_existing_damage_effects(client, db_session,
        maneuver_battle, combat_server_dice, mode):
    session, combat, _, actor, headers, _, _ = maneuver_battle
    url, endpoint, body, _ = await prepare_root(client, db_session, maneuver_battle)
    if mode == 'down': actor.hp_current = 4
    if mode == 'concentration': actor.concentration = 'Bless'
    if mode == 'evasive':
        actor.subclass = 'Battle Master'
        actor.derived = calc_derived('Fighter', 13, actor.ability_scores, actor.subclass)
        actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['evasive'], 'superiority_dice_remaining': 2}
        body['evasive_footwork'] = True
    if mode == 'ai': set_character_control(session, actor, user_id=None)
    await db_session.commit()
    combat_server_dice(d20=[1, 18] if mode == 'ai' else [1], damage=[5])
    start = await post_with_ready_release(client, url, endpoint, headers=headers, json=body)
    assert start.status_code == 200, start.text
    if mode == 'ai':
        assert not start.json()['pending_movement'] and start.json()['reaction_prompt'] is None
        await db_session.refresh(actor)
        assert actor.hp_current == 58 and actor.class_resources['indomitable_remaining'] == 1
        return
    assert start.json()['pending_movement']
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    if mode == 'evasive':
        assert actor.class_resources['superiority_dice_remaining'] == 1
        assert not start.json()['reaction_effect']['evasive_footwork']['ended']
    if mode == 'resource_lost': actor.class_resources = {'indomitable_remaining': 0}
    if mode == 'displaced': combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 8, 'y': 6}}
    await db_session.commit()
    request = choice(actor, combat, start.json()['reaction_prompt'], 'decline' if mode == 'down' else 'indomitable')
    combat_server_dice(d20=[18, 1], damage=[1])
    result = await client.post(url + '/reaction', headers=headers, json=request)
    if mode == 'displaced':
        assert result.status_code == 409, result.text
        await db_session.refresh(actor)
        assert actor.hp_current == 60 and actor.class_resources['indomitable_remaining'] == 2
        return
    if mode == 'resource_lost':
        assert result.status_code == 400, result.text
        await db_session.refresh(actor)
        assert actor.hp_current == 60 and actor.class_resources['indomitable_remaining'] == 0
        result = await client.post(url + '/reaction', headers=headers, json={**request, 'reaction_type': 'decline'})
    if mode == 'concentration':
        assert result.status_code == 200 and result.json()['pending_movement'], result.text
        await db_session.refresh(actor)
        assert actor.hp_current == 58 and actor.concentration == 'Bless'
        prompt = result.json()['reaction_prompt']
        assert prompt['save_result']['ability'] == 'con'
        result = await client.post(url + '/reaction', headers=headers,
            json=choice(actor, combat, prompt, 'decline'))
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    movement = result.json()['reaction_movement_result']
    assert actor.hp_current == (0 if mode == 'down' else 55 if mode == 'resource_lost' else 58)
    assert combat.entity_positions[actor.id] == {'x': 4 if mode == 'down' else 3, 'y': 6}
    assert combat.turn_states[actor.id]['movement_used'] == 25
    if mode == 'down': assert movement['stop_reason'] == 'incapacitated' and movement['cost_ft'] == 5
    if mode == 'concentration':
        assert actor.concentration is None
        assert movement['hazards'][0]['concentration_check']['broke']
    if mode == 'evasive':
        assert actor.class_resources['superiority_dice_remaining'] == 1
        assert movement['evasive_footwork']['total'] == 5 and movement['evasive_footwork']['ended']


async def test_passenger_hazard_then_ready_spell_shield_resumes_original_route(client, db_session,
        maneuver_battle, combat_server_dice):
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
    session, combat, _, actor, headers, _, _ = maneuver_battle
    url, endpoint, body, _ = await prepare_root(client, db_session, maneuver_battle)
    passenger = await add_passenger(db_session, maneuver_battle)
    passenger.subclass = 'Eldritch Knight'
    passenger.derived = calc_derived('Fighter', 13, passenger.ability_scores, passenger.subclass)
    passenger.known_spells, passenger.spell_slots = ['Shield'], {'1st': 4}
    mage_id = 'prepared-mage'
    mage = {'id': mage_id, 'name': 'Prepared mage', 'hp_current': 100, 'level': 5,
        'known_spells': ['魔法飞弹'], 'spell_slots': {'1st': 2}, 'conditions': [],
        'concentration': build_ready_spell_concentration_name('魔法飞弹'),
        'derived': {'hp_max': 100, 'ac': 15, 'spell_attack_bonus': 6, 'spell_save_dc': 14}}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], mage]}
    ready = build_ready_spell_payload(actor_id=mage_id, actor_name=mage['name'], target_id=passenger.id,
        target_name=passenger.name, spell_name='魔法飞弹', spell_level=1, slot_already_consumed=True,
        slot_key='1st', slots_remaining=2)
    ready['character_level'] = 5
    combat.turn_order = [*combat.turn_order, {'character_id': mage_id, 'is_enemy': True}]
    combat.entity_positions = {**combat.entity_positions, mage_id: {'x': 1, 'y': 1}}
    combat.turn_states = {**combat.turn_states, mage_id: {'ready_action': ready, 'action_used': True}}
    combat.grid_data = {'4_7': deepcopy(HAZARD)}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    start = await post_with_ready_release(client, url, endpoint, headers=headers, json=body)
    assert start.status_code == 200 and start.json()['pending_save'], start.text
    hazard_choice = choice(passenger, combat, start.json()['reaction_prompt'])
    combat_server_dice(d20=[18], damage=[1])
    second = await client.post(url + '/reaction', headers=headers, json=hazard_choice)
    assert second.status_code == 200 and second.json()['pending_movement'], second.text
    prompt = second.json()['reaction_prompt']
    assert prompt['options'][0]['type'] == 'shield'
    done = await client.post(url + '/reaction', headers=headers, json=choice(passenger, combat, prompt, 'shield'))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    await db_session.refresh(passenger)
    await db_session.refresh(combat)
    assert passenger.hp_current == 58 and passenger.spell_slots == {'1st': 3}
    assert passenger.class_resources['indomitable_remaining'] == 1
    assert combat.entity_positions[actor.id] == {'x': 3, 'y': 6}
    assert len(done.json()['reaction_movement_result']['hazards']) == 1
    assert not (await client.post(url + '/reaction', headers=headers, json=hazard_choice)).json()['pending_movement']
