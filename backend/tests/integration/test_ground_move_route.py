"""Ground routes use real crossed squares and retain one root move receipt."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_move_continuation_service import PENDING_MOVE
from tests.integration.test_movement_incoming_reactions import incoming_battle, prepare, choice  # noqa: F401
from tests.integration.test_ready_incoming_reactions import prepare_ready
from tests.integration.test_combat_jump import battle, setup_jump  # noqa: F401
from tests.integration.test_cross_character_ready import cross_ready  # noqa: F401

pytestmark = pytest.mark.integration


async def test_crossing_middle_reach_pauses_at_actual_edge_and_resumes_original_route(client, db_session, incoming_battle, combat_server_dice):
    session, hero, combat, auth, _ = incoming_battle
    body = await prepare(db_session, incoming_battle, evasive=True)
    enemy_id = session.game_state['enemies'][0]['id']
    combat.entity_positions = {hero.id: {'x': 1, 'y': 5}, enemy_id: {'x': 4, 'y': 6}}
    combat.grid_data = {'2_5': {'terrain': 'hazard', 'damage_dice': '1d4'}}
    body['to_x'] = 7
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[2, 1, 5])
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/move', headers=auth, json=body)
    assert first.status_code == 200, first.text
    pending = first.json()
    assert pending['pending_movement'] and pending['x'] == 5 and pending['movement_used'] == 4
    assert pending['movement_cost'] == 4 and len(pending['movement_path']) == 4
    assert pending['movement']['from'] == {'x': 1, 'y': 5}
    assert pending['movement']['attempted_to'] == {'x': 7, 'y': 5}
    assert [h['cell'] for h in pending['hazard_results']] == ['2_5']
    await db_session.refresh(hero)
    hp_after_hazard = hero.hp_current
    await db_session.refresh(combat)
    frame = combat.turn_states[hero.id][PENDING_MOVE]
    assert frame['request'] == {**body, 'jump_mode': None}
    assert frame['segment_request']['to_x'] == 6
    assert frame['route']['cursor'] == 4
    assert (await client.post(url + '/move', headers=auth, json=body)).json() == pending
    assert (await client.get(url, headers=auth)).json()['entity_positions'][hero.id]['x'] == 5
    combat_server_dice(d20=[1], damage=[3])
    decision = choice(hero, combat, pending['reaction_prompt'])
    resumed = await client.post(url + '/reaction', headers=auth, json=decision)
    assert resumed.status_code == 200, resumed.text
    final = resumed.json()['movement_result']
    assert final['x'] == 7 and final['movement_used'] == final['movement_cost'] == 6
    assert len(final['movement_path']) == 6 and len(final['opportunity_attacks']) == 1
    assert len(final['hazard_results']) == 1
    assert final['movement']['evasive_footwork']['ac_bonus'] == 2
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert hero.hp_current == hp_after_hazard - final['opportunity_attacks'][0]['damage']
    assert (await client.post(url + '/reaction', headers=auth, json=decision)).json() == resumed.json()
    assert (await client.post(url + '/move', headers=auth, json=body)).json() == final


async def test_intermediate_ready_pause_preserves_paid_square_and_completes_remaining_route(client, db_session, incoming_battle, combat_server_dice):
    session, hero, combat, auth, _ = incoming_battle
    body = await prepare_ready(db_session, incoming_battle)
    enemy_id = session.game_state['enemies'][0]['id']
    combat.entity_positions = {hero.id: {'x': 7, 'y': 5}, enemy_id: {'x': 5, 'y': 6}}
    body['to_x'] = 3
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[4])
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/move', headers=auth, json=body)
    assert first.status_code == 200, first.text
    pending = first.json()
    assert pending['pending_movement'] and pending['x'] == 6 and pending['movement_cost'] == 1
    combat_server_dice(d20=[1], damage=[3])
    response = await client.post(url + '/reaction', headers=auth, json=choice(hero, combat, pending['reaction_prompt']))
    assert response.status_code == 200, response.text
    final = response.json()['movement_result']
    assert final['x'] == 3 and final['movement_used'] == final['movement_cost'] == 4
    assert len(final['ready_action_results']) == 1 and not final['opportunity_attacks']


async def test_sentinel_during_running_approach_cancels_air_leg_without_spending_it(client, db_session, incoming_battle, combat_server_dice):
    session, hero, combat, auth, _ = incoming_battle
    body = await prepare(db_session, incoming_battle, sentinel=True)
    enemy_id = session.game_state['enemies'][0]['id']
    combat.entity_positions = {hero.id: {'x': 1, 'y': 5}, enemy_id: {'x': 1, 'y': 6}}
    body.update(to_x=5, jump_mode='running')
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[4])
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/move', headers=auth, json=body)
    assert first.status_code == 200, first.text
    pending = first.json()
    assert pending['x'] == 2 and pending['pending_movement'] and pending['movement_used'] == 1
    assert not pending['movement']['jump']['landed']
    response = await client.post(url + '/reaction', headers=auth, json=choice(hero, combat, pending['reaction_prompt'], 'decline'))
    assert response.status_code == 200, response.text
    final = response.json()['movement_result']
    assert final['x'] == 2 and final['movement_cost'] == final['movement_used'] == 1
    assert final['movement_max'] == 0 and final['movement']['movement_remaining'] == 0
    assert len(final['movement_path']) == 1 and not final['movement']['jump']['landed']
    assert (await client.post(url + '/move', headers=auth, json={**body, 'request_id': str(uuid4()), 'to_x': 3, 'jump_mode': None})).status_code == 400


@pytest.mark.parametrize('downed', [False, True])
async def test_approach_hazards_apply_before_takeoff_and_stop_downed_mover(client, db_session, battle, sample_character, combat_server_dice, downed):
    session, combat, auth, body = await setup_jump(db_session, battle, sample_character)
    sample_character.hp_current = 1 if downed else 30
    combat.grid_data = {'2_1': 'hazard', '3_1': 'hazard', '4_1': 'hazard'}
    await db_session.commit()
    combat_server_dice(damage=[1, 2, 3])
    url = f'/game/combat/{session.id}/move'
    result = await client.post(url, headers=auth, json=body)
    assert result.status_code == 200, result.text
    data = result.json()
    assert data['x'] == (2 if downed else 7)
    assert data['movement_used'] == data['movement_cost'] == (1 if downed else 6)
    assert [h['cell'] for h in data['hazard_results']] == (['2_1'] if downed else ['2_1', '3_1'])
    assert data['movement']['jump']['landed'] is not downed
    await db_session.refresh(sample_character)
    assert sample_character.hp_current == (0 if downed else 27)
    assert ('unconscious' in data['conditions']) is downed
    assert (await client.post(url, headers=auth, json=body)).json() == data


async def test_full_route_cost_is_validated_before_first_hazard_or_evasive_payment(client, db_session, incoming_battle, combat_server_dice):
    session, hero, combat, auth, _ = incoming_battle
    body = await prepare(db_session, incoming_battle, evasive=True)
    enemy_id = session.game_state['enemies'][0]['id']
    combat.entity_positions = {hero.id: {'x': 1, 'y': 5}, enemy_id: {'x': 19, 'y': 11}}
    combat.grid_data = {'2_5': 'hazard', '7_5': 'difficult'}
    body['to_x'] = 7
    await db_session.commit()
    before = deepcopy(combat.turn_states)
    response = await client.post(f'/game/combat/{session.id}/move', headers=auth, json=body)
    assert response.status_code == 400, response.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == 30 and hero.class_resources['superiority_dice_remaining'] == 4
    assert combat.turn_states == before and combat.entity_positions[hero.id]['x'] == 1


@pytest.mark.parametrize('stage', ['before_commit', 'after_commit'])
@pytest.mark.parametrize('phase', ['move', 'reaction'])
async def test_midroute_commit_fault_retains_one_hazard_and_root_receipt(client, db_session, incoming_battle, combat_server_dice, monkeypatch, stage, phase):
    from api.combat import movement
    from services import state_revision_service
    session, hero, combat, auth, _ = incoming_battle
    body = await prepare(db_session, incoming_battle, evasive=True)
    enemy_id = session.game_state['enemies'][0]['id']
    combat.entity_positions = {hero.id: {'x': 1, 'y': 5}, enemy_id: {'x': 4, 'y': 6}}
    combat.grid_data = {'2_5': 'hazard'}
    body['to_x'] = 7
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[19], damage=[2, 1, 5])
    command = body
    if phase == 'reaction':
        first = (await client.post(url + '/move', headers=auth, json=body)).json()
        command = choice(hero, combat, first['reaction_prompt'])
        combat_server_dice(d20=[20], damage=[3])
    owner = movement if phase == 'move' else state_revision_service
    original = owner.commit_revisioned
    async def fail(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await original(db, session, **kwargs)
        if stage == 'after_commit':
            await original(db, session, **kwargs)
        raise RuntimeError('route commit interrupted')
    monkeypatch.setattr(owner, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='route commit interrupted'):
        await client.post(url + '/' + phase, headers=auth, json=command)
    monkeypatch.setattr(owner, 'commit_revisioned', original)
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    expected_x = (1 if stage == 'before_commit' else 5) if phase == 'move' else (5 if stage == 'before_commit' else 7)
    assert combat.entity_positions[hero.id]['x'] == expected_x
    if phase == 'move':
        assert hero.hp_current == (30 if stage == 'before_commit' else 29)
        combat_server_dice(d20=[19], damage=[2, 1, 5])
    else:
        combat_server_dice(d20=[20], damage=[3])
    retried = await client.post(url + '/' + phase, headers=auth, json=command)
    assert retried.status_code == 200, retried.text
    assert (await client.post(url + '/' + phase, headers=auth, json=command)).json() == retried.json()
    result = retried.json() if phase == 'move' else retried.json()['movement_result']
    assert len(result['hazard_results']) == 1
    assert result['movement_cost'] == (4 if phase == 'move' else 6)
    assert (await client.post(url + '/move', headers=auth, json=body)).json() == result
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == (3 if phase == 'move' else 2)


async def test_other_players_save_resumes_remaining_ground_legs_without_control_transfer(client, db_session, cross_ready, combat_server_dice):
    from tests.ready_trigger_helpers import post_with_ready_release
    session, hero, attacker, combat, body, host, guest = cross_ready
    combat.entity_positions = {hero.id: {'x': 7, 'y': 6}, attacker.id: {'x': 5, 'y': 7}, 'enemy': {'x': 19, 'y': 11}}
    body.update(to_x=3, to_y=6)
    await db_session.commit()
    combat_server_dice(d20=[19, 1], damage=[3])
    url = f'/game/combat/{session.id}'
    first = (await post_with_ready_release(client, url, '/move', headers=host, json=body, ready_headers=guest)).json()
    assert first['x'] == 6 and first['movement_used'] == 1
    combat_server_dice(d20=[1], damage=[10])
    defended = await client.post(url + '/reaction', headers=host, json=choice(hero, combat, first['reaction_prompt']))
    assert defended.status_code == 200, defended.text
    prompt = (await client.get(url, headers=guest)).json()['turn_states'][attacker.id]['pending_indomitable']
    combat_server_dice(d20=[20])
    response = await client.post(url + '/reaction', headers=guest, json=choice(attacker, combat, prompt, 'indomitable'))
    assert response.status_code == 200, response.text
    result = response.json()['movement_result']
    assert result['x'] == 3 and result['movement_used'] == 4
    assert (await client.post(url + '/move', headers=guest, json=body)).status_code == 403
    assert (await client.post(url + '/move', headers=host, json=body)).json()['x'] == 3


@pytest.mark.parametrize('difficult', [False, True])
async def test_crossing_friendly_space_costs_one_extra_square_without_stopping_there(client, db_session, cross_ready, difficult):
    session, hero, friend, combat, body, host, _ = cross_ready
    combat.entity_positions = {hero.id: {'x': 7, 'y': 6}, friend.id: {'x': 6, 'y': 6}, 'enemy': {'x': 19, 'y': 11}}
    combat.turn_states = {hero.id: {'movement_used': 0, 'movement_max': 6, 'base_movement_max': 6}}
    combat.grid_data = {'6_6': 'difficult'} if difficult else {}
    body.update(to_x=4, to_y=6)
    await db_session.commit()
    response = await client.post(f'/game/combat/{session.id}/move', headers=host, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['x'] == 4 and result['movement_cost'] == 4
    assert result['difficult_terrain_extra'] == 1 and len(result['movement_path']) == 3
    assert result['entity_positions'][friend.id] == {'x': 6, 'y': 6}


async def test_existing_unsegmented_pending_frame_keeps_its_saved_destination(client, db_session, incoming_battle, combat_server_dice):
    from services.combat_movement_cost_service import build_movement_cost_breakdown
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    session, hero, combat, auth, _ = incoming_battle
    body = await prepare(db_session, incoming_battle)
    combat_server_dice(d20=[19], damage=[4])
    url = f'/game/combat/{session.id}'
    first = (await client.post(url + '/move', headers=auth, json=body)).json()
    await db_session.refresh(combat)
    state = deepcopy(get_turn_state(combat, hero.id))
    frame = state[PENDING_MOVE]
    frame.pop('route')
    frame.pop('segment_request')
    frame['movement_cost'] = 2
    frame['movement_cost_breakdown'] = build_movement_cost_breakdown({}, {'x': 6, 'y': 5}, {'x': 8, 'y': 5})
    save_turn_state(combat, hero.id, state)
    await db_session.commit()
    combat_server_dice(damage=[3])
    done = await client.post(url + '/reaction', headers=auth, json=choice(hero, combat, first['reaction_prompt']))
    assert done.status_code == 200, done.text
    final = done.json()['movement_result']
    assert final['x'] == 8 and final['movement_cost'] == final['movement_used'] == 2
    assert (await client.post(url + '/move', headers=auth, json=body)).json() == final
