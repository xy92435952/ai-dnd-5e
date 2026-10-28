"""Ordinary routes retain paid squares and hits while arrivals interrupt them."""
from copy import deepcopy
from uuid import uuid4
import asyncio
import importlib

import pytest

from services.combat_death_save_service import turn_token
from services.combat_ready_action_service import build_ready_attack_payload
from services.combat_turn_state_service import DEFAULT_TURN_STATE
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_banishment_return_enemy_ai import setup as setup_return
from tests.integration.test_indomitable_hazards import choice

pytestmark = pytest.mark.integration


async def setup(db, battle, *, mode='opportunity', defense=False, concentration=False, position=None):
    session, hero, combat, headers, _ = battle
    combat.current_turn_index = 1
    url, _, passenger = await setup_return(db, battle, defense=defense, concentration=concentration, position=position)
    hero.known_spells = ['Shield'] if defense else []
    combat.turn_states = {hero.id: {**DEFAULT_TURN_STATE}, 'enemy': {**DEFAULT_TURN_STATE, 'reaction_used': mode == 'hazard'}}
    if mode == 'ready':
        combat.entity_positions = {**combat.entity_positions, 'enemy': {'x': 7, 'y': 6}}
        combat.turn_states = {**combat.turn_states, 'enemy': {'ready_action': build_ready_attack_payload(
            actor_id='enemy', actor_name='Ready foe', target_id=hero.id, target_name=hero.name, is_ranged=False)}}
    if mode == 'hazard':
        combat.grid_data = {**combat.grid_data, '7_5': {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'}}
    await db.commit()
    return url, {'request_id': str(uuid4()), 'combat_id': str(combat.id), 'expected_turn_token': turn_token(combat),
        'entity_id': hero.id, 'to_x': 8, 'to_y': 5}, passenger


@pytest.mark.parametrize('mode,defense,concentration', [('opportunity', False, False),
    ('opportunity', True, False), ('opportunity', False, True), ('opportunity', True, True),
    ('ready', False, False), ('hazard', False, False)])
async def test_route_stops_for_actual_returns_before_remaining_squares(client, db_session, incoming_battle,
        combat_server_dice, mode, defense, concentration):
    session, hero, combat, headers, decision = incoming_battle
    url, body, passenger = await setup(db_session, incoming_battle, mode=mode, defense=defense, concentration=concentration)
    combat_server_dice(d20=[1, 1] if mode == 'hazard' else [15, 1, 1], damage=[6, 5])
    first = await client.post(url+'/move', headers=headers, json=body)
    assert first.status_code == 200, first.text
    current = first.json()
    earlier = []
    for enabled in (defense, concentration):
        if not enabled:
            continue
        command = choice(hero, combat, current['reaction_prompt'], 'decline')
        if current['reaction_prompt'].get('trigger') != 'failed_saving_throw':
            command['target_id'] = 'enemy'
        earlier.append(command)
        response = await client.post(url+'/reaction', headers=headers, json=command)
        assert response.status_code == 200, response.text
        current = response.json()
    assert current['reaction_prompt']['reactor_character_id'] == passenger.id, current
    assert current['pending_movement'] and current['return_movement']
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    assert combat.entity_positions[hero.id] == {'x': 6 if mode == 'opportunity' else 7, 'y': 5}
    assert combat.turn_states[hero.id]['movement_used'] == (0 if mode == 'opportunity' else 1)
    assert hero.hp_current == 24 and hero.concentration is None
    root = await client.post(url+'/move', headers=headers, json=body)
    assert root.status_code == 200 and root.json()['pending_movement'], root.text
    hazard = choice(passenger, combat, current['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=hazard)
    assert done.status_code == 200, done.text
    assert not done.json()['pending_movement'] and not done.json()['reaction_prompt'], done.text
    result = done.json()['movement_result']
    assert (result['x'], result['y'], result['movement_used']) == (8, 5, 2)
    final = await client.post(url+'/move', headers=headers, json=body)
    assert final.status_code == 200 and final.json() == result, final.text
    for entity in (hero, passenger):
        await db_session.refresh(entity)
    assert (hero.hp_current, passenger.hp_current) == (24, 55) and decision.await_count == 0
    for command in [*earlier, hazard]:
        replay = await client.post(url+'/reaction', headers=headers, json=command)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
        assert replay.json()['movement_result']['movement_used'] == 2


@pytest.mark.parametrize('phase', ['move', 'defense', 'concentration', 'return', 'rebuke'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_movement_return_recovers_commit_faults_and_duplicates(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, phase, after_commit):
    session, hero, combat, headers, decision = incoming_battle
    url, body, passenger = await setup(db_session, incoming_battle, defense=True, concentration=True)
    hero.known_spells = ['Shield', 'Hellish Rebuke']
    await db_session.commit()

    async def request(stage, endpoint, payload, *, d20=(), damage=()):
        module = importlib.import_module('api.combat.movement' if stage == 'move' else
            'services.state_revision_service' if stage == 'return' else
            'services.combat_concentration_decision_service' if stage == 'concentration' else 'api.combat.reactions')
        commit = module.commit_revisioned
        async def fault(db, session, **kwargs):
            if after_commit:
                await commit(db, session, **kwargs)
            raise RuntimeError('movement return transaction fault')
        combat_server_dice(d20=list(d20), damage=list(damage))
        if stage == phase:
            monkeypatch.setattr(module, 'commit_revisioned', fault)
            with pytest.raises(RuntimeError, match='movement return transaction fault'):
                await client.post(url+endpoint, headers=headers, json=payload)
            monkeypatch.setattr(module, 'commit_revisioned', commit)
            if not after_commit:
                combat_server_dice(d20=list(d20), damage=list(damage))
        replies = await asyncio.gather(*(client.post(url+endpoint, headers=headers, json=payload) for _ in range(2)))
        assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
        assert replies[0].json() == replies[1].json()
        return replies[0].json()

    start = await request('move', '/move', body, d20=[15], damage=[6])
    defense = {**choice(hero, combat, start['reaction_prompt'], 'decline'), 'target_id': 'enemy'}
    current = await request('defense', '/reaction', defense, d20=[1])
    concentration = choice(hero, combat, current['reaction_prompt'], 'decline')
    current = await request('concentration', '/reaction', concentration, d20=[1], damage=[5])
    hazard = choice(passenger, combat, current['reaction_prompt'], 'decline')
    current = await request('return', '/reaction', hazard)
    assert current['reaction_prompt']['reactor_character_id'] == hero.id and current['pending_movement']
    rebuke = {**choice(hero, combat, current['reaction_prompt'], 'hellish_rebuke'), 'target_id': 'enemy'}
    final = await request('rebuke', '/reaction', rebuke, d20=[1], damage=[2])
    assert not final['pending_movement'] and not final['reaction_prompt'], final
    root = (await client.post(url+'/move', headers=headers, json=body)).json()
    assert root['movement_used'] == 2 and root['x'] == 8 and not root['reaction_prompt'], root
    for command in (defense, concentration, hazard, rebuke):
        replay = await client.post(url+'/reaction', headers=headers, json=command)
        assert replay.status_code == 200 and replay.json()['movement_result'] == root, replay.text
    for entity in (hero, passenger, session):
        await db_session.refresh(entity)
    assert hero.hp_current == 24 and passenger.hp_current == 55 and hero.spell_slots['1st'] == 2
    assert session.game_state['enemies'][0]['hp_current'] == 96 and decision.await_count == 0


async def test_ready_movement_after_arrival_stops_original_route_without_extra_cost(client, db_session,
        incoming_battle, combat_server_dice):
    from services.combat_ready_action_service import build_ready_move_payload
    session, hero, combat, headers, _ = incoming_battle
    url, body, passenger = await setup(db_session, incoming_battle)
    combat.turn_states = {**combat.turn_states, hero.id: {**DEFAULT_TURN_STATE, 'ready_action': build_ready_move_payload(
        actor_id=hero.id, actor_name=hero.name, target_id=passenger.id, target_name=passenger.name,
        move_from={'x': 6, 'y': 5}, move_to={'x': 6, 'y': 4}, move_distance=1)}}
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1], damage=[6, 5])
    first = await client.post(url+'/move', headers=headers, json=body)
    assert first.status_code == 200, first.text
    hazard = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    ready = await client.post(url+'/reaction', headers=headers, json=hazard)
    assert ready.status_code == 200, ready.text
    release = choice(hero, combat, ready.json()['reaction_prompt'], 'ready_move')
    done = await client.post(url+'/reaction', headers=headers, json=release)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    result = done.json()['movement_result']
    assert (result['x'], result['y'], result['movement_used']) == (6, 4, 0)
    assert result['movement_stop']['reason'] == 'displaced'
    assert result['movement_cost'] == 0
    assert (await client.post(url+'/move', headers=headers, json=body)).json() == result


@pytest.mark.parametrize('objective', [False, True])
async def test_route_end_returns_before_outcome_and_rewards(client, db_session, incoming_battle,
        combat_server_dice, objective):
    session, hero, combat, headers, _ = incoming_battle
    url, body, passenger = await setup(db_session, incoming_battle)
    combat.turn_states = {**combat.turn_states, 'enemy': {**DEFAULT_TURN_STATE, 'reaction_used': True}}
    if objective:
        combat.round_number = 2
        body['expected_turn_token'] = turn_token(combat)
        combat.grid_data = {**combat.grid_data, '_authored_objective': {'scene_id': 'move-return',
            'participant_ids': [hero.id], 'reward_content': {'key_rewards': ['20 gp']},
            'definition': {'id': 'hold', 'title': '守住出口', 'kind': 'hold_rounds', 'rounds': 1,
                'resolution': 'automatic', 'reward_ids': ['loot_gold_0']}}}
    else:
        session.game_state = {**session.game_state, 'enemies': [{**e, 'hp_current': 0} for e in session.game_state['enemies']]}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    first = await client.post(url+'/move', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    assert first.json()['reaction_prompt']['reactor_character_id'] == passenger.id
    await db_session.refresh(session)
    assert session.combat_active and not session.game_state.get('last_encounter_result')
    hazard = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=hazard)
    assert done.status_code == 200 and done.json()['combat_over'], done.text
    assert done.json()['outcome'] == ('objective_success' if objective else 'victory')
    result = done.json()['movement_result']
    assert result['movement_used'] == 2 and result['x'] == 8
    assert (await client.post(url+'/move', headers=headers, json=body)).json() == result
    await db_session.refresh(session)
    if objective:
        assert session.game_state['last_encounter_result']['reward_ids'] == ['loot_gold_0']
    saved = deepcopy(session.game_state)
    assert (await client.post(url+'/reaction', headers=headers, json=hazard)).json() == done.json()
    await db_session.refresh(session)
    assert session.game_state == saved


async def test_ready_attack_on_return_uses_own_frame_then_resumes_route(client, db_session, incoming_battle,
        combat_server_dice):
    session, hero, combat, headers, _ = incoming_battle
    url, body, passenger = await setup(db_session, incoming_battle, position={'x': 6, 'y': 4})
    hero.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    passenger.known_spells, passenger.spell_slots = ['Shield'], {'1st': 1}
    combat.turn_states = {**combat.turn_states, hero.id: {**DEFAULT_TURN_STATE, 'ready_action': build_ready_attack_payload(
        actor_id=hero.id, actor_name=hero.name, target_id=passenger.id, target_name=passenger.name, is_ranged=False)}}
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1], damage=[6, 5])
    first = await client.post(url+'/move', headers=headers, json=body)
    assert first.status_code == 200, first.text
    hazard = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    ready = await client.post(url+'/reaction', headers=headers, json=hazard)
    assert ready.status_code == 200, ready.text
    release = {**choice(hero, combat, ready.json()['reaction_prompt'], 'ready_attack'), 'target_id': passenger.id}
    combat_server_dice(d20=[12], damage=[4])
    hit = await client.post(url+'/reaction', headers=headers, json=release)
    assert hit.status_code == 200 and hit.json()['pending_movement'], hit.text
    shield = {**choice(passenger, combat, hit.json()['reaction_prompt'], 'shield'), 'target_id': hero.id}
    done = await client.post(url+'/reaction', headers=headers, json=shield)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    result = done.json()['movement_result']
    assert result['movement_used'] == 2 and result['x'] == 8
    for entity in (hero, passenger):
        await db_session.refresh(entity)
    assert hero.hp_current == 24 and passenger.hp_current == 55 and passenger.spell_slots['1st'] == 0
    assert (await client.post(url+'/move', headers=headers, json=body)).json() == result
    for command in (hazard, release, shield):
        replay = await client.post(url+'/reaction', headers=headers, json=command)
        assert replay.status_code == 200 and replay.json()['movement_result'] == result, replay.text


async def test_return_handoff_only_exposes_current_operator_choices(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import SessionMember, User
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, hero, combat, headers, _ = incoming_battle
    url, body, passenger = await setup(db_session, incoming_battle)
    guest = User(id=str(uuid4()), username=f'move-return-{uuid4()}', password_hash='unused')
    db_session.add(guest)
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    now = datetime.utcnow()
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id,
        character_id=hero.id, role='host', last_seen_at=now), SessionMember(session_id=session.id,
        user_id=guest.id, role='player', last_seen_at=now)])
    passenger.is_player = False
    set_character_control(session, passenger, user_id=hero.user_id)
    await db_session.commit()
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    combat_server_dice(d20=[15, 1, 1], damage=[6, 5])
    first = await client.post(url+'/move', headers=headers, json=body)
    assert first.status_code == 200, first.text
    hazard = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    assert (await client.post(url+'/reaction', headers=guest_headers, json=hazard)).status_code == 403
    await db_session.refresh(session)
    set_character_control(session, passenger, user_id=guest.id)
    await db_session.commit()
    hidden = await client.post(url+'/move', headers=headers, json=body)
    assert hidden.status_code == 200 and hidden.json()['reaction_prompt'] is None, hidden.text
    assert hidden.json()['pending_movement']
    assert (await client.post(url+'/reaction', headers=headers, json=hazard)).status_code == 403
    done = await client.post(url+'/reaction', headers=guest_headers, json=hazard)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    root = await client.post(url+'/move', headers=headers, json=body)
    assert root.status_code == 200 and root.json()['movement_used'] == 2, root.text
    packets = [call.args[2] for call in sent.await_args_list]
    assert packets and any(packet.get('banishment_return') for packet in packets)
    for packet in [first.json(), hidden.json(), done.json(), root.json(), *packets]:
        assert all(key not in str(packet) for key in ('_movement_return_after', '_banishment_return_command',
            'return_checkpoint', 'segment_request', 'protection_receipts'))


async def test_ai_dash_retains_paid_action_and_plan_across_return(client, db_session, incoming_battle,
        combat_server_dice):
    from services.character_control_service import set_character_control
    session, hero, combat, headers, decision = incoming_battle
    url, _, passenger = await setup(db_session, incoming_battle)
    set_character_control(session, hero, user_id=None)
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'],
        {'id': 'far', 'name': 'Distant enemy', 'hp_current': 100, 'derived': {'ac': 10}}]}
    combat.entity_positions = {**combat.entity_positions, 'far': {'x': 9, 'y': 5}}
    decision.return_value = {'action_type': 'dash', 'target_id': 'far', 'reason': 'fixed',
        '_planned': True, '_destination': {'x': 8, 'y': 5}}
    await db_session.commit()
    body = {'combat_id': str(combat.id), 'expected_turn_token': turn_token(combat)}
    combat_server_dice(d20=[15, 1, 1], damage=[6, 5])
    first = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    hazard = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=hazard)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    await db_session.refresh(combat)
    saved = combat.turn_states[hero.id]
    assert saved['action_used'] and saved['movement_used'] == 2 and saved['movement_max'] == 12
    assert saved['ai_attack_continuation']['movement']['completed']
    final = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert final.status_code == 200 and not final.json().get('pending_movement'), final.text
    assert decision.await_count == 1
    await db_session.refresh(combat)
    assert 'ai_attack_continuation' not in combat.turn_states[hero.id]


async def test_deferred_rebuke_can_cause_second_return_in_same_move(client, db_session, incoming_battle,
        combat_server_dice):
    from models import Character
    from services.combat_banishment_service import begin_banishment
    session, hero, combat, headers, _ = incoming_battle
    url, body, passenger = await setup(db_session, incoming_battle)
    hero.known_spells = ['Hellish Rebuke']
    second = Character(id=str(uuid4()), user_id=hero.user_id, session_id=session.id, name='Second return',
        char_class='Fighter', race='Human', level=13, hp_current=60, is_player=True,
        ability_scores=deepcopy(passenger.ability_scores), derived=deepcopy(passenger.derived),
        class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'})
    db_session.add(second)
    session.game_state = {**session.game_state, 'companion_ids': [passenger.id, second.id],
        'enemies': [{**enemy, 'concentration': 'Banishment'} for enemy in session.game_state['enemies']]}
    combat.turn_order = [*combat.turn_order, {'character_id': second.id, 'is_player': True}]
    combat.entity_positions = {**combat.entity_positions, second.id: {'x': 11, 'y': 8}}
    combat.grid_data = {**combat.grid_data, '11_8': deepcopy(combat.grid_data['10_8'])}
    await db_session.flush()
    await begin_banishment(db_session, session=session, combat=combat, caster_id='enemy',
        target_ids=[second.id], spell_level=4, cast_id='move-rebuke-return')
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1], damage=[6, 5])
    first = await client.post(url+'/move', headers=headers, json=body)
    assert first.status_code == 200, first.text
    hazard1 = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    after = await client.post(url+'/reaction', headers=headers, json=hazard1)
    assert after.status_code == 200, after.text
    rebuke = {**choice(hero, combat, after.json()['reaction_prompt'], 'hellish_rebuke'), 'target_id': 'enemy'}
    combat_server_dice(d20=[1, 1, 1], damage=[2, 2, 5])
    waiting = await client.post(url+'/reaction', headers=headers, json=rebuke)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    assert waiting.json()['reaction_prompt']['reactor_character_id'] == second.id
    hazard2 = choice(second, combat, waiting.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=hazard2)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    root = (await client.post(url+'/move', headers=headers, json=body)).json()
    assert root['x'] == 8 and root['movement_used'] == 2
    assert len(root['banishment_return']['hazards']) == 2
    for command in (hazard1, rebuke, hazard2):
        replay = await client.post(url+'/reaction', headers=headers, json=command)
        assert replay.status_code == 200 and replay.json()['movement_result'] == root, replay.text


async def test_return_preserves_paid_standing_and_evasive_die(client, db_session, incoming_battle,
        combat_server_dice):
    from services.combat_evasive_service import evasive_ac_bonus
    session, hero, combat, headers, _ = incoming_battle
    url, body, passenger = await setup(db_session, incoming_battle)
    hero.subclass = 'Battle Master'
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['evasive'], 'superiority_dice_remaining': 3}
    hero.conditions = ['prone']
    body['evasive_footwork'] = True
    await db_session.commit()
    combat_server_dice(d20=[19, 1, 1], damage=[3, 6, 5])
    first = await client.post(url+'/move', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.class_resources['superiority_dice_remaining'] == 2 and 'prone' not in hero.conditions
    assert combat.turn_states[hero.id]['movement_used'] == 3 and evasive_ac_bonus(hero) == 0
    hazard = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=hazard)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    result = done.json()['movement_result']
    assert result['movement_used'] == 5 and result['stand_up_cost'] == 3 and result['movement_cost'] == 2
    assert result['movement']['evasive_footwork']['total'] == 3 and result['movement']['evasive_footwork']['ended']
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == 2 and hero.hp_current == 24 and evasive_ac_bonus(hero) == 0
    assert (await client.post(url+'/move', headers=headers, json=body)).json() == result
