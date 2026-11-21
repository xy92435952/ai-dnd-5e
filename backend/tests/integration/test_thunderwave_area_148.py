"""Native Thunderwave forced-movement parents, hazards and saved resources."""
from copy import deepcopy
from unittest.mock import AsyncMock, Mock

import pytest

from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_burning_hands_area_147 import burning_battle  # noqa: F401
from services.combat_turn_state_service import DEFAULT_TURN_STATE

pytestmark = pytest.mark.integration

HAZARD = {'type': 'hazard', 'label': 'Thunderwave fire jet', 'damage_dice': '1d6',
    'damage_type': 'fire', 'save_dc': 15, 'save_ability': 'dex', 'half_on_save': True}


@pytest.fixture
async def push_battle(db_session, burning_battle, monkeypatch):
    session, caster, combat, headers, body, ward = burning_battle
    caster.known_spells = caster.prepared_spells = ['雷鸣波']
    caster.hp_current = 100
    ward.level = 13
    ward.proficient_saves = ['int', 'wis']
    ward.derived = {**ward.derived, 'ability_modifiers': {'con': 0, 'dex': 0}}
    ward.class_resources = {'indomitable_remaining': 2}
    combat.entity_positions = {caster.id: {'x': 2, 'y': 5}, ward.id: {'x': 3, 'y': 5},
        'target': {'x': 3, 'y': 6}}
    combat.turn_states = {**combat.turn_states, ward.id: {**DEFAULT_TURN_STATE,
        'movement_used': 3, 'bonus_action_used': True}}
    combat.grid_data = {'4_5': deepcopy(HAZARD)}
    body.update(spell_name='雷鸣波', spell_level=1, target_ids=[], aoe_center='3_5',
        area_include_origin=False, area_face_offset_ft=0)
    monkeypatch.setattr('api.combat._shared._resolve_opportunity_attacks',
        AsyncMock(side_effect=AssertionError('forced movement does not provoke OA')))
    await db_session.commit()
    return session, caster, combat, headers, body, ward


async def response_choice(client, battle, kind='decline'):
    session, _, combat, headers, _, ward = battle
    url = f'/game/combat/{session.id}'
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][ward.id]['pending_indomitable']
    payload = {'character_id': ward.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': kind}
    if prompt.get('pending_spell_id'):
        payload['pending_spell_id'] = prompt['pending_spell_id']
    response = await client.post(url+'/reaction', headers=headers, json=payload)
    assert response.status_code == 200, response.text
    return response.json(), payload


async def test_all_spell_hp_then_saved_hazard_then_concentration_before_next_push_step(
        client, db_session, push_battle, combat_server_dice, monkeypatch):
    from services import dnd_dice
    session, caster, combat, headers, body, ward = push_battle
    ward.concentration = 'Bless'
    await db_session.commit()
    combat_server_dice(d20=[1, 1, 20, 1, 1, 20], damage=[4, 4, 3])
    rolls = Mock(wraps=dnd_dice.random.randint)
    monkeypatch.setattr(dnd_dice.random, 'randint', rolls)
    url = f'/game/combat/{session.id}'
    first = await client.post(url+'/spell', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    entered, initial = await response_choice(client, push_battle)
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert ward.hp_current == 92
    assert session.game_state['enemies'][0]['hp_current'] == 92
    assert combat.entity_positions[ward.id] == {'x': 4, 'y': 5}
    assert combat.entity_positions['target'] == {'x': 3, 'y': 6}
    frame = combat.turn_states[ward.id]['pending_movement_continuation']
    assert frame['kind'] == 'area_push' and frame['phase'] == 'hazard'
    assert frame['pending']['area_sequence']['phase'] == 'displacements'
    before = deepcopy((combat.turn_states, combat.entity_positions, session.game_state,
        session.combat_revision, caster.spell_slots, ward.hp_current))
    count = rolls.call_count
    assert (await client.post(url+'/reaction', headers=headers, json=initial)).json() == entered
    assert rolls.call_count == count
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert before == (combat.turn_states, combat.entity_positions, session.game_state,
        session.combat_revision, caster.spell_slots, ward.hp_current)
    con, hazard = await response_choice(client, push_battle)
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == 89 and ward.concentration == 'Bless'
    assert combat.entity_positions[ward.id] == {'x': 4, 'y': 5}
    done, concentration = await response_choice(client, push_battle, 'indomitable')
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 5}
    assert combat.entity_positions['target'] == {'x': 5, 'y': 8}
    assert ward.hp_current == 89 and ward.concentration == 'Bless'
    assert ward.class_resources['indomitable_remaining'] == 1
    state = combat.turn_states[ward.id]
    assert state['movement_used'] == 3 and state['bonus_action_used'] and not state['reaction_used']
    assert 'pending_movement_continuation' not in state
    assert caster.spell_slots['1st'] == 2
    rows = {row['target_id']: row for row in done['target_results']}
    effect = rows[ward.id]['forced_movement']
    assert effect['distance_ft'] == 10 and len(effect['hazards']) == 1
    assert effect['hazards'][0]['rolled_damage'] == 3
    assert rows[ward.id]['hp_current'] == 89
    assert [call.args for call in rolls.call_args_list].count((1, 8)) == 2
    assert [call.args for call in rolls.call_args_list].count((1, 6)) == 1
    assert [call.args for call in rolls.call_args_list].count((1, 20)) == 6
    for payload in (initial, hazard, concentration):
        replay = await client.post(url+'/reaction', headers=headers, json=payload)
        assert replay.status_code == 200, replay.text
        assert not replay.json().get('pending_movement') and not replay.json().get('pending_save')


async def enter_hazard(client, fixture, dice):
    session, _, _, headers, body, _ = fixture
    dice(d20=[1, 1, 1], damage=[4, 4, 3])
    first = await client.post(f'/game/combat/{session.id}/spell', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    await response_choice(client, fixture)
    snapshot = (await client.get(f'/game/combat/{session.id}', headers=headers)).json()
    prompt = snapshot['turn_states'][fixture[-1].id]['pending_indomitable']
    return {'character_id': fixture[-1].id, 'combat_id': fixture[2].id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'indomitable'}


@pytest.mark.parametrize('changed', ['center', 'dc', 'targets', 'raw', 'route', 'cursor'])
async def test_same_event_cannot_replace_original_area_or_route_facts(
        client, db_session, push_battle, combat_server_dice, monkeypatch, changed):
    from services import dnd_dice
    session, caster, combat, headers, _, ward = push_battle
    payload = await enter_hazard(client, push_battle, combat_server_dice)
    await db_session.refresh(combat)
    states = deepcopy(combat.turn_states)
    original = states[caster.id]['pending_spell']
    if changed == 'center':
        original['area_plan']['center']['x'] += 1
    elif changed == 'dc':
        original['area_cast_snapshot']['spell_context']['spell_save_dc'] = 99
    elif changed == 'targets':
        original['target_ids'].reverse()
    elif changed == 'raw':
        original['area_sequence']['shared_damage']['raw'] += 1
    elif changed == 'route':
        original['area_sequence']['push_state']['progress'][ward.id]['route']['path'][-1]['x'] += 1
    else:
        original['area_sequence']['push_state']['progress'][ward.id]['cursor'] += 1
    combat.turn_states = states
    await db_session.commit()
    await db_session.refresh(session)
    await db_session.refresh(ward)
    before = deepcopy((combat.turn_states, combat.entity_positions, session.game_state,
        session.combat_revision, ward.hp_current, ward.class_resources))
    monkeypatch.setattr(dnd_dice.random, 'randint', Mock(side_effect=AssertionError('corrupt parent cannot roll')))
    rejected = await client.post(f'/game/combat/{session.id}/reaction', headers=headers, json=payload)
    assert rejected.status_code == 409, rejected.text
    for obj in (combat, session, ward):
        await db_session.refresh(obj)
    assert before == (combat.turn_states, combat.entity_positions, session.game_state,
        session.combat_revision, ward.hp_current, ward.class_resources)


async def test_hazard_child_failure_rolls_back_hp_resource_path_and_receipts(
        client, db_session, push_battle, combat_server_dice, monkeypatch):
    from services import combat_ray_concentration_service as continuation
    session, caster, combat, headers, _, ward = push_battle
    payload = await enter_hazard(client, push_battle, combat_server_dice)
    for obj in (combat, session, ward, caster):
        await db_session.refresh(obj)
    before = deepcopy((combat.turn_states, combat.entity_positions, session.game_state,
        session.combat_revision, ward.hp_current, ward.class_resources, caster.spell_slots))
    real_resume = continuation.continue_ray_frame
    monkeypatch.setattr(continuation, 'continue_ray_frame', AsyncMock(side_effect=RuntimeError('area push child fault')))
    combat_server_dice(d20=[20], damage=[1])
    with pytest.raises(RuntimeError, match='area push child fault'):
        await client.post(f'/game/combat/{session.id}/reaction', headers=headers, json=payload)
    monkeypatch.setattr(continuation, 'continue_ray_frame', real_resume)
    for obj in (combat, session, ward, caster):
        await db_session.refresh(obj)
    assert before == (combat.turn_states, combat.entity_positions, session.game_state,
        session.combat_revision, ward.hp_current, ward.class_resources, caster.spell_slots)
    combat_server_dice(d20=[20], damage=[1])
    final = await client.post(f'/game/combat/{session.id}/reaction', headers=headers, json=payload)
    assert final.status_code == 200 and not final.json()['pending_save'], final.text
    for obj in (combat, ward, caster):
        await db_session.refresh(obj)
    assert ward.hp_current == 91 and ward.class_resources['indomitable_remaining'] == 1
    assert caster.spell_slots['1st'] == 2
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 5}
    assert (await client.post(f'/game/combat/{session.id}/reaction', headers=headers, json=payload)).json() == final.json()


async def test_nested_ready_move_hazard_returns_to_original_forced_move_without_oa(
        client, db_session, push_battle, combat_server_dice, monkeypatch):
    from uuid import uuid4
    from models import Character
    from services.combat_ready_action_service import build_ready_move_payload
    from services.character_control_service import set_character_control
    session, caster, combat, headers, body, ward = push_battle
    ward.class_resources = {'indomitable_remaining': 0}
    mover = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id,
        name='Separate Ready mover', race='Human', char_class='Fighter', level=9,
        hp_current=100, ability_scores=dict(str=10, dex=10, con=10, int=10, wis=10, cha=10),
        derived={'hp_max': 100, 'ac': 10, 'base_speed': 30}, proficient_saves=['int', 'wis'],
        class_resources={'indomitable_remaining': 1}, is_player=False, equipment={}, conditions=[])
    db_session.add(mover)
    session.game_state = {**session.game_state, 'companion_ids': [ward.id, mover.id]}
    set_character_control(session, mover, user_id=caster.user_id)
    combat.entity_positions = {**combat.entity_positions, mover.id: {'x': 9, 'y': 5}}
    combat.turn_order = [*combat.turn_order, {'character_id': mover.id, 'is_player': False}]
    ready = build_ready_move_payload(actor_id=mover.id, actor_name=mover.name, target_id=ward.id,
        target_name=ward.name, move_from={'x': 9, 'y': 5}, move_to={'x': 8, 'y': 5}, move_distance=1)
    combat.turn_states = {**combat.turn_states, mover.id: {**DEFAULT_TURN_STATE, 'action_used': True, 'ready_action': ready}}
    combat.grid_data = {'8_5': deepcopy(HAZARD)}
    oa = AsyncMock(return_value=[])
    monkeypatch.setattr('api.combat._shared._resolve_opportunity_attacks', oa)
    await db_session.commit()
    combat_server_dice(d20=[1, 1, 1, 20], damage=[4, 4, 3])
    url = f'/game/combat/{session.id}'
    first = await client.post(url+'/spell', headers=headers, json=body)
    assert first.status_code == 200, first.text
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][mover.id]['pending_ready_trigger']
    release = {'character_id': mover.id, 'combat_id': combat.id, 'target_id': ward.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'ready_move'}
    entered = await client.post(url+'/reaction', headers=headers, json=release)
    assert entered.status_code == 200, entered.text
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    assert ward.hp_current == 92 and combat.entity_positions[ward.id] == {'x': 4, 'y': 5}
    assert combat.entity_positions[mover.id] == {'x': 8, 'y': 5}
    assert combat.turn_states[mover.id]['pending_movement_continuation']['depth'] == 1
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][mover.id]['pending_indomitable']
    choice = {'character_id': mover.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'indomitable'}
    done = await client.post(url+'/reaction', headers=headers, json=choice)
    assert done.status_code == 200, done.text
    for obj in (combat, ward, mover):
        await db_session.refresh(obj)
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 5}
    assert combat.entity_positions['target'] == {'x': 5, 'y': 8}
    assert mover.hp_current == 99 and mover.class_resources['indomitable_remaining'] == 0
    assert combat.turn_states[mover.id]['reaction_used']
    assert combat.turn_states[ward.id]['movement_used'] == 3
    assert all(not state.get('pending_movement_continuation') for state in combat.turn_states.values())
    assert all(call.kwargs['moving_id'] == mover.id for call in oa.await_args_list)
    for command in (release, choice):
        replay = await client.post(url+'/reaction', headers=headers, json=command)
        assert replay.status_code == 200 and not replay.json().get('pending_movement'), replay.text


async def test_ready_wave_hazard_returns_to_original_voluntary_move_once(
        client, db_session, push_battle, combat_server_dice, combat_turn_intent):
    from uuid import uuid4
    from services.combat_death_save_service import turn_token
    session, caster, combat, headers, _, ward = push_battle
    combat.grid_data = {'4_3': deepcopy(HAZARD)}
    combat.turn_states = {**combat.turn_states, ward.id: deepcopy(DEFAULT_TURN_STATE),
        'target': {**deepcopy(DEFAULT_TURN_STATE), 'reaction_used': True}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    declaration = {'entity_id': caster.id, 'combat_id': combat.id, 'action_type': 'spell',
        'target_id': ward.id, 'trigger': 'target_moves', 'trigger_match': 'any_movement',
        'spell_name': '雷鸣波', 'spell_level': 1, 'aoe_direction': '1_0',
        'area_include_origin': False, 'area_face_offset_ft': 0,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    assert (await client.post(url+'/ready-action', headers=headers, json=declaration)).status_code == 200
    assert (await client.post(url+'/end-turn', headers=headers,
        json=await combat_turn_intent(session.id))).status_code == 200
    movement = {'entity_id': ward.id, 'to_x': 3, 'to_y': 4, **await combat_turn_intent(session.id)}
    moved = await client.post(url+'/move', headers=headers, json=movement)
    assert moved.status_code == 200 and moved.json()['pending_movement'], moved.text
    snap = (await client.get(url, headers=headers)).json()
    prompt = snap['turn_states'][caster.id]['pending_ready_trigger']
    release = {'character_id': caster.id, 'combat_id': combat.id, 'target_id': ward.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'ready_spell'}
    combat_server_dice(d20=[1, 1, 1, 20], damage=[4, 4, 3])
    released = await client.post(url+'/reaction', headers=headers, json=release)
    assert released.status_code == 200, released.text
    entered, initial = await response_choice(client, push_battle)
    await db_session.refresh(combat)
    assert combat.entity_positions[ward.id] == {'x': 4, 'y': 3}
    assert combat.turn_states[ward.id]['pending_movement_continuation']['depth'] == 1
    done, choice = await response_choice(client, push_battle, 'indomitable')
    for item in (combat, caster, ward):
        await db_session.refresh(item)
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 2}
    assert not any(s.get('pending_movement_continuation') or s.get('pending_ready_spell_hit')
        for s in combat.turn_states.values())
    assert ward.hp_current == 91 and caster.spell_slots['1st'] == 2
    assert combat.turn_states[ward.id]['movement_used'] == 1
    assert combat.turn_states[caster.id]['reaction_used'] and caster.concentration is None
    for route, payload in [('/move', movement), *[('/reaction', p) for p in (release, initial, choice)]]:
        replay = await client.post(url+route, headers=headers, json=payload)
        assert replay.status_code == 200 and not replay.json().get('pending_movement'), replay.text


async def test_ai_wave_saved_hazard_finishes_original_ai_turn_without_second_cast(
        client, db_session, push_battle, combat_server_dice, monkeypatch):
    from services import ai_combat_agent, dnd_dice
    from services.combat_death_save_service import turn_token
    session, caster, combat, headers, _, ward = push_battle
    enemy = {**session.game_state['enemies'][0], 'level': 5, 'known_spells': ['雷鸣波'],
        'spell_slots': {'1st': 2}, 'equipment': {}, 'conditions': [],
        'derived': {'hp_max': 100, 'ac': 10, 'spell_save_dc': 15}}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.turn_order = [{'character_id': 'target', 'is_enemy': True},
        {'character_id': caster.id, 'is_player': True}, {'character_id': ward.id, 'is_player': True}]
    combat.current_turn_index = 0
    combat.entity_positions = {'target': {'x': 2, 'y': 5}, ward.id: {'x': 3, 'y': 5}, caster.id: {'x': 12, 'y': 10}}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '雷鸣波',
        'target_id': ward.id, 'spell_level': 1, 'aoe_center': '3_5',
        'area_include_origin': False, 'area_face_offset_ft': 0, '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(d20=[1, 1, 20], damage=[4, 4, 3])
    rolls = Mock(wraps=dnd_dice.random.randint)
    monkeypatch.setattr(dnd_dice.random, 'randint', rolls)
    url = f'/game/combat/{session.id}'
    command = {'expected_turn_token': turn_token(combat)}
    first = await client.post(url+'/ai-turn', headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    entered, initial = await response_choice(client, push_battle)
    await db_session.refresh(combat)
    assert combat.entity_positions[ward.id] == {'x': 4, 'y': 5}
    assert combat.turn_states[ward.id]['pending_movement_continuation']['source']['family'] == 'area_ai'
    done, hazard = await response_choice(client, push_battle, 'indomitable')
    for row in (session, combat, ward):
        await db_session.refresh(row)
    assert ward.hp_current == 91 and ward.class_resources['indomitable_remaining'] == 1
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 5} and combat.current_turn_index == 1
    assert session.game_state['enemies'][0]['spell_slots']['1st'] == 1
    assert not any(s.get('pending_movement_continuation') or s.get('ai_spell_continuation') for s in combat.turn_states.values())
    assert decision.await_count == 1
    assert [c.args for c in rolls.call_args_list].count((1, 8)) == 2
    assert [c.args for c in rolls.call_args_list].count((1, 20)) == 3
    count = rolls.call_count
    for request in (initial, hazard):
        replay = await client.post(url+'/reaction', headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json().get('pending_save'), replay.text
    assert rolls.call_count == count


async def test_push_hazard_banishment_return_precedes_next_square(
        client, db_session, push_battle, combat_server_dice):
    from uuid import uuid4
    from models import Character
    from services.character_control_service import set_character_control
    from services.combat_banishment_service import begin_banishment
    session, caster, combat, headers, body, ward = push_battle
    passenger = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id,
        name='Area return passenger', race='Human', char_class='Fighter', level=13,
        hp_current=60, ability_scores=dict(str=10, dex=10, con=10, int=10, wis=10, cha=10),
        derived={'hp_max': 60, 'ac': 10}, proficient_saves=['int', 'wis'], is_player=False,
        class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'})
    db_session.add(passenger)
    session.game_state = {**session.game_state, 'companion_ids': [ward.id, passenger.id]}
    set_character_control(session, passenger, user_id=caster.user_id)
    combat.turn_order = [*combat.turn_order, {'character_id': passenger.id, 'is_enemy': False}]
    combat.entity_positions = {**combat.entity_positions, passenger.id: {'x': 11, 'y': 8}}
    combat.grid_data = {**combat.grid_data, '11_8': deepcopy(HAZARD)}
    ward.class_resources = {'indomitable_remaining': 0}
    ward.concentration = 'Banishment'
    await begin_banishment(db_session, session=session, combat=combat, caster_id=ward.id,
        target_ids=[passenger.id], spell_level=4, cast_id='area-push-return')
    await db_session.commit()
    combat_server_dice(d20=[1, 1, 20, 1, 1, 1, 20], damage=[4, 4, 3, 3])
    url = f'/game/combat/{session.id}'
    response = await client.post(url+'/spell', headers=headers, json=body)
    assert response.status_code == 200, response.text
    await db_session.refresh(combat)
    assert combat.entity_positions[ward.id] == {'x': 4, 'y': 5}
    assert combat.entity_positions['target'] == {'x': 3, 'y': 6}
    snap = (await client.get(url, headers=headers)).json()
    row = next(row for row in response.json()['target_results'] if row['target_id'] == ward.id)
    assert row['hp_current'] == 89 and row['position'] == {'x': 4, 'y': 5}
    assert row['forced_movement']['pending_movement'] and row['forced_movement']['distance_ft'] == 5
    prompt = snap['turn_states'][passenger.id]['pending_indomitable']
    choice = {'character_id': passenger.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'indomitable'}
    final = await client.post(url+'/reaction', headers=headers, json=choice)
    assert final.status_code == 200, final.text
    for item in (combat, ward, passenger, caster):
        await db_session.refresh(item)
    assert ward.hp_current == 89 and passenger.hp_current == 59
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 5}
    assert combat.entity_positions['target'] == {'x': 5, 'y': 8}
    assert caster.spell_slots['1st'] == 2 and ward.concentration is None
    assert not any(s.get('pending_movement_continuation') for s in combat.turn_states.values())
    replay = await client.post(url+'/spell', headers=headers, json=body)
    assert replay.status_code == 200 and not replay.json().get('pending_save'), replay.text
    assert (await client.post(url+'/reaction', headers=headers, json=choice)).json() == final.json()


async def test_formed_pushes_survive_caster_and_target_falling_to_zero_hp(
        client, db_session, push_battle, combat_server_dice):
    session, caster, combat, headers, body, ward = push_battle
    caster.hp_current = ward.hp_current = 4
    ward.class_resources = {'indomitable_remaining': 0}
    combat.grid_data = {}
    body['area_include_origin'] = True
    await db_session.commit()
    combat_server_dice(d20=[1, 1, 1], damage=[4, 4])
    response = await client.post(f'/game/combat/{session.id}/spell', headers=headers, json=body)
    assert response.status_code == 200, response.text
    for item in (combat, ward, caster):
        await db_session.refresh(item)
    assert caster.hp_current == ward.hp_current == 0
    rows = {row['target_id']: row for row in response.json()['target_results']}
    assert rows[caster.id]['forced_movement']['blocked_by'] == 'no_direction'
    assert rows[caster.id]['forced_movement']['distance_ft'] == 0
    assert rows[ward.id]['forced_movement']['to'] == {'x': 5, 'y': 5}
    assert rows[ward.id]['forced_movement']['distance_ft'] == 10
    assert rows['target']['forced_movement']['to'] == {'x': 5, 'y': 8}
    assert caster.spell_slots['1st'] == 2


async def test_pushed_target_ready_rays_wait_for_return_before_second_ray_or_step(
        client, db_session, push_battle, combat_server_dice, monkeypatch):
    from uuid import uuid4
    from models import Character
    from services.character_control_service import set_character_control
    from services.combat_banishment_service import begin_banishment
    from services.combat_ready_action_service import build_ready_spell_payload
    session, caster, combat, headers, body, ward = push_battle
    ready = build_ready_spell_payload(actor_id='ray-mage', actor_name='Readied rays',
        target_id=ward.id, target_name=ward.name, spell_name='灼热射线', spell_level=2,
        slot_already_consumed=True, slot_key='2nd', slots_remaining=1, trigger_match='any_movement')
    enemy = {'id': 'ray-mage', 'name': 'Readied rays', 'hp_current': 100, 'level': 18,
        'known_spells': ['灼热射线'], 'spell_slots': {'2nd': 1}, 'conditions': [],
        'derived': {'hp_max': 100, 'ac': 10, 'spell_attack_bonus': 6, 'spell_save_dc': 14},
        'concentration': ready['concentration_spell_name']}
    passenger = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id,
        is_player=False, name='Ready ray return traveler', race='Human', char_class='Fighter',
        level=13, hp_current=60, ability_scores=deepcopy(ward.ability_scores),
        derived={'hp_max': 60, 'ac': 15}, conditions=[], condition_durations={},
        class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'})
    db_session.add(passenger)
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], enemy],
        'companion_ids': [ward.id, passenger.id]}
    set_character_control(session, passenger, user_id=caster.user_id)
    combat.entity_positions = {**combat.entity_positions, 'ray-mage': {'x': 10, 'y': 5},
        passenger.id: {'x': 11, 'y': 8}}
    combat.turn_order = [*combat.turn_order, {'character_id': 'ray-mage', 'is_enemy': True},
        {'character_id': passenger.id, 'is_player': False}]
    combat.turn_states = {**combat.turn_states, 'ray-mage': {**DEFAULT_TURN_STATE,
        'action_used': True, 'ready_action': ready}}
    combat.grid_data = {'11_8': deepcopy(HAZARD)}
    ward.concentration = 'Banishment'
    ward.class_resources = {'indomitable_remaining': 0}
    await begin_banishment(db_session, session=session, combat=combat, caster_id=ward.id,
        target_ids=[passenger.id], spell_level=4, cast_id='area-child-ready-ray-return')
    await db_session.commit()
    combat_server_dice(d20=[1, 1, 20, 15, 1, 1], damage=[4, 4, 3, 3, 3])
    from services import dnd_dice
    rolls = Mock(wraps=dnd_dice.random.randint)
    monkeypatch.setattr(dnd_dice.random, 'randint', rolls)
    url = f'/game/combat/{session.id}'
    first = await client.post(url+'/spell', headers=headers, json=body)
    assert first.status_code == 200, first.text
    for item in (ward, passenger, combat):
        await db_session.refresh(item)
    assert ward.hp_current == 86 and passenger.hp_current == 60
    assert combat.entity_positions[ward.id] == {'x': 4, 'y': 5}
    assert combat.entity_positions['target'] == {'x': 3, 'y': 6}
    saved = combat.turn_states['ray-mage']['pending_ready_spell_hit']
    assert saved['return_wait'] and saved['context']['ray_sequence']['index'] == 0
    assert saved['context']['ray_sequence']['results'] == []
    assert [call.args for call in rolls.call_args_list].count((1, 20)) == 6
    assert [call.args for call in rolls.call_args_list].count((1, 8)) == 2
    assert [call.args for call in rolls.call_args_list].count((1, 6)) == 3
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][passenger.id]['pending_indomitable']
    answer = {'character_id': passenger.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'decline'}
    combat_server_dice(d20=[15], damage=[3])
    resumed_rolls = Mock(wraps=dnd_dice.random.randint)
    monkeypatch.setattr(dnd_dice.random, 'randint', resumed_rolls)
    final = await client.post(url+'/reaction', headers=headers, json=answer)
    assert final.status_code == 200, final.text
    for item in (ward, passenger, caster, combat, session):
        await db_session.refresh(item)
    assert ward.hp_current == 74 and passenger.hp_current == 57
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 5}
    assert combat.entity_positions['target'] == {'x': 5, 'y': 8}
    assert not any(s.get('pending_movement_continuation') or s.get('pending_ready_spell_hit')
        for s in combat.turn_states.values())
    assert caster.spell_slots['1st'] == 2
    assert session.game_state['enemies'][1]['spell_slots']['2nd'] == 1
    assert combat.turn_states['ray-mage']['reaction_used']
    assert [call.args for call in resumed_rolls.call_args_list].count((1, 20)) == 2
    assert [call.args for call in resumed_rolls.call_args_list].count((1, 6)) == 4
    count = resumed_rolls.call_count
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == final.json()
    replay = await client.post(url+'/spell', headers=headers, json=body)
    assert replay.status_code == 200 and not replay.json().get('pending_save'), replay.text
    assert resumed_rolls.call_count == count
