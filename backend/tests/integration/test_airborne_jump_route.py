"""Real move/reaction HTTP calls for interrupted level-ground long jumps."""
from copy import deepcopy

import pytest
from tests.ready_trigger_helpers import post_with_ready_release

from services.combat_move_continuation_service import PENDING_MOVE
from services.combat_ready_action_service import build_ready_attack_payload
from services.dnd_rules import calc_derived
from tests.integration.test_movement_incoming_reactions import incoming_battle, prepare, choice  # noqa: F401
from tests.integration.test_cross_character_ready import cross_ready  # noqa: F401

pytestmark = pytest.mark.integration


async def air_battle(db, fixture, *, phase='opportunity', sentinel=False, evasive=False):
    session, hero, combat, auth, _ = fixture
    body = await prepare(db, fixture, sentinel=sentinel, evasive=evasive)
    hero.ability_scores = {**hero.ability_scores, 'str': 20}
    hero.derived = {**calc_derived('Fighter', 10, hero.ability_scores, 'Battle Master'), 'hp_max': 30, 'ac': 14}
    combat.entity_positions = {hero.id: {'x': 1, 'y': 5}, 'enemy': {'x': 5, 'y': 6}}
    combat.grid_data = {'4_5': 'hazard', '5_5': 'hazard', '6_5': 'hazard', '7_5': 'difficult'}
    if phase == 'ready':
        ready = build_ready_attack_payload(actor_id='enemy', actor_name='Ready foe', target_id=hero.id,
            target_name=hero.name, trigger_match='enters_reach')
        combat.turn_states = {**combat.turn_states, 'enemy': {'ready_action': ready}}
    body.update(to_x=7, to_y=5, jump_mode='running')
    await db.commit()
    return body


@pytest.mark.parametrize('phase', ['opportunity', 'ready'])
async def test_midair_reaction_waits_at_projected_square_and_lands_only_at_end(client, db_session, incoming_battle, combat_server_dice, phase):
    session, hero, combat, auth, _ = incoming_battle
    body = await air_battle(db_session, incoming_battle, phase=phase, evasive=True)
    combat_server_dice(d20=[19], damage=[2, 4])
    url = f'/game/combat/{session.id}'
    initial = await client.post(url + '/move', headers=auth, json=body)
    assert initial.status_code == 200, initial.text
    pending = initial.json()
    point = 6 if phase == 'opportunity' else 4
    distance = 15 if phase == 'opportunity' else 5
    assert pending['pending_movement'] and pending['x'] == point
    jump = pending['movement']['jump']
    assert jump['in_flight'] and not jump['landed'] and jump['distance_travelled_feet'] == distance
    assert 'landing_check' not in jump and not pending['hazard_results']
    assert pending['movement_used'] == point - 1
    snapshot = (await client.get(url, headers=auth)).json()
    assert snapshot['turn_states'][hero.id]['jump_in_flight']['distance_feet'] == distance
    assert PENDING_MOVE not in str(snapshot)
    await db_session.refresh(hero)
    assert hero.hp_current == 30 and hero.class_resources['superiority_dice_remaining'] == 3
    assert (await client.post(url + '/move', headers=auth, json=body)).json() == pending
    combat_server_dice(d20=[1], damage=[3])
    decision = choice(hero, combat, pending['reaction_prompt'])
    reply = await client.post(url + '/reaction', headers=auth, json=decision)
    assert reply.status_code == 200, reply.text
    final = reply.json()['movement_result']
    jump = final['movement']['jump']
    assert final['x'] == 7 and final['movement_used'] == final['movement_cost'] == 6
    assert jump['landed'] and not jump['in_flight'] and jump['distance_travelled_feet'] == 20
    assert jump['landing_check']['d20'] == 1 and 'prone' in final['conditions']
    assert not final['hazard_results'] and 'jump_in_flight' not in final['turn_state']
    assert 'jump_in_flight' not in final['combat']['turn_states'][hero.id]
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert (await client.post(url + '/reaction', headers=auth, json=decision)).json() == reply.json()
    assert (await client.post(url + '/move', headers=auth, json=body)).json() == final


@pytest.mark.parametrize('landing', ['hazard', 'difficult'])
async def test_midair_sentinel_lands_at_interception_and_spends_only_travelled_distance(client, db_session, incoming_battle, combat_server_dice, landing):
    session, hero, combat, auth, _ = incoming_battle
    body = await air_battle(db_session, incoming_battle, sentinel=True)
    combat.grid_data = {'6_5': landing}
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[4])
    url = f'/game/combat/{session.id}'
    pending = (await client.post(url + '/move', headers=auth, json=body)).json()
    assert pending['x'] == 6 and pending['movement']['jump']['in_flight']
    combat_server_dice(d20=[1], damage=[2])
    decision = choice(hero, combat, pending['reaction_prompt'], 'decline')
    response = await client.post(url + '/reaction', headers=auth, json=decision)
    assert response.status_code == 200, response.text
    final = response.json()['movement_result']
    jump = final['movement']['jump']
    assert final['x'] == 6 and final['movement_used'] == final['movement_cost'] == 5
    assert final['movement_max'] == 0 and len(final['movement_path']) == 5
    assert jump['interrupted'] and jump['landed'] and not jump['in_flight']
    assert jump['actual_landing'] == {'x': 6, 'y': 5} and jump['landing'] == {'x': 7, 'y': 5}
    assert jump['distance_travelled_feet'] == 15 and '实际前进15尺' in final['narration']
    assert 'jump_in_flight' not in str(final['turn_state'])
    if landing == 'hazard':
        assert len(final['hazard_results']) == 1 and final['hazard_result']['cell'] == '6_5'
        assert final['hazard_result']['damage'] == 2
    else:
        assert not final['hazard_results'] and jump['landing_check']['d20'] == 1
        assert 'prone' in final['combat']['entities'][hero.id]['conditions']
    await db_session.refresh(hero)
    assert hero.hp_current == 30 - final['opportunity_attacks'][0]['damage'] - (2 if landing == 'hazard' else 0)
    assert (await client.post(url + '/reaction', headers=auth, json=decision)).json() == response.json()
    assert (await client.post(url + '/move', headers=auth, json=body)).json() == final


async def test_downed_by_midair_readied_hit_lands_once_without_rolling_to_stand(client, db_session, incoming_battle, combat_server_dice):
    session, hero, combat, auth, _ = incoming_battle
    body = await air_battle(db_session, incoming_battle, phase='ready')
    hero.hp_current = 1
    combat.grid_data = {'4_5': 'difficult', '7_5': 'hazard'}
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[4])
    url = f'/game/combat/{session.id}'
    pending = (await client.post(url + '/move', headers=auth, json=body)).json()
    response = await client.post(url + '/reaction', headers=auth, json=choice(hero, combat, pending['reaction_prompt'], 'decline'))
    assert response.status_code == 200, response.text
    final = response.json()['movement_result']
    assert final['x'] == 4 and final['movement_cost'] == 3 and not final['hazard_results']
    jump = final['movement']['jump']
    assert jump['interrupted'] and jump['distance_travelled_feet'] == 5 and 'landing_check' not in jump
    assert 'prone' in final['conditions'] and 'unconscious' in final['conditions']
    await db_session.refresh(hero)
    assert hero.hp_current == 0 and 'jump_in_flight' not in final['turn_state']


@pytest.mark.parametrize('change', ['strength', 'movement'])
async def test_launch_distance_is_frozen_but_loss_of_remaining_movement_stops_flight(client, db_session, incoming_battle, combat_server_dice, change):
    session, hero, combat, auth, _ = incoming_battle
    body = await air_battle(db_session, incoming_battle)
    combat.grid_data = {}
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[4])
    url = f'/game/combat/{session.id}'
    pending = (await client.post(url + '/move', headers=auth, json=body)).json()
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    if change == 'strength':
        hero.ability_scores = {**hero.ability_scores, 'str': 3}
    else:
        state = deepcopy(combat.turn_states)
        state[hero.id]['movement_max'] = state[hero.id]['movement_used']
        combat.turn_states = state
    await db_session.commit()
    combat_server_dice(damage=[3])
    response = await client.post(url + '/reaction', headers=auth, json=choice(hero, combat, pending['reaction_prompt']))
    assert response.status_code == 200, response.text
    final = response.json()['movement_result']
    assert final['x'] == (7 if change == 'strength' else 6)
    assert final['movement_cost'] == (6 if change == 'strength' else 5)
    assert bool(final['movement']['jump'].get('interrupted')) == (change == 'movement')


async def test_displaced_midair_does_not_take_contact_hazard_until_actual_landing(client, db_session, incoming_battle, combat_server_dice, monkeypatch):
    from api.combat import movement
    from services.combat_pushing_service import _hazard_damage
    session, hero, combat, auth, _ = incoming_battle
    body = await air_battle(db_session, incoming_battle)
    combat.entity_positions = {hero.id: {'x': 1, 'y': 5}, 'enemy': {'x': 19, 'y': 11}}
    combat.grid_data = {'4_4': 'hazard'}
    await db_session.commit()
    original = movement.resolve_ready_actions_for_movement
    calls = []
    async def displace(**kwargs):
        result = await original(**kwargs)
        if kwargs['new_pos'] == {'x': 4, 'y': 5}:
            current = kwargs['combat']
            current.entity_positions = {**current.entity_positions, hero.id: {'x': 4, 'y': 4}}
            hazard = await _hazard_damage(kwargs['db'], kwargs['session'], current,
                list(kwargs['session'].game_state['enemies']), hero.id, {'x': 4, 'y': 4})
            calls.append(hazard)
        return result
    monkeypatch.setattr(movement, 'resolve_ready_actions_for_movement', displace)
    combat_server_dice(damage=[2])
    result = await client.post(f'/game/combat/{session.id}/move', headers=auth, json=body)
    assert result.status_code == 200, result.text
    data = result.json()
    assert calls == [None] and data['x'] == data['y'] == 4
    assert data['movement_stop']['reason'] == 'displaced' and data['movement_cost'] == 3
    assert data['movement']['jump']['actual_landing'] == {'x': 4, 'y': 4}
    assert len(data['hazard_results']) == 1 and data['hazard_result']['damage'] == 2
    await db_session.refresh(hero)
    assert hero.hp_current == 28


@pytest.mark.parametrize('stage', ['before_commit', 'after_commit'])
@pytest.mark.parametrize('phase', ['move', 'reaction'])
async def test_airborne_pause_and_interrupted_landing_share_atomic_receipts(client, db_session, incoming_battle, combat_server_dice, monkeypatch, stage, phase):
    from api.combat import movement
    from services import state_revision_service
    session, hero, combat, auth, _ = incoming_battle
    body = await air_battle(db_session, incoming_battle, sentinel=True, evasive=True)
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[19], damage=[2, 4])
    command = body
    if phase == 'reaction':
        pending = (await client.post(url + '/move', headers=auth, json=body)).json()
        assert pending['movement']['jump']['in_flight']
        command = choice(hero, combat, pending['reaction_prompt'])
        combat_server_dice(damage=[3, 2])
    owner = movement if phase == 'move' else state_revision_service
    original = owner.commit_revisioned
    async def fail(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await original(db, session, **kwargs)
        if stage == 'after_commit':
            await original(db, session, **kwargs)
        raise RuntimeError('airborne commit interrupted')
    monkeypatch.setattr(owner, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='airborne commit interrupted'):
        await client.post(url + '/' + phase, headers=auth, json=command)
    monkeypatch.setattr(owner, 'commit_revisioned', original)
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    committed_move = phase == 'reaction' or stage == 'after_commit'
    assert combat.entity_positions[hero.id]['x'] == (6 if committed_move else 1)
    assert bool(combat.turn_states[hero.id].get('jump_in_flight')) == (committed_move and not (phase == 'reaction' and stage == 'after_commit'))
    combat_server_dice(d20=[19], damage=[2, 4] if phase == 'move' else [3, 2])
    retried = await client.post(url + '/' + phase, headers=auth, json=command)
    assert retried.status_code == 200, retried.text
    result = retried.json() if phase == 'move' else retried.json()['movement_result']
    assert result['movement_cost'] == 5
    assert len(result['hazard_results']) == (0 if phase == 'move' else 1)
    assert (await client.post(url + '/' + phase, headers=auth, json=command)).json() == retried.json()
    assert (await client.post(url + '/move', headers=auth, json=body)).json() == result
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == (3 if phase == 'move' else 2)


async def test_guest_retaliation_save_resumes_hosts_midair_route_and_clears_public_flight_state(client, db_session, cross_ready, combat_server_dice):
    session, hero, guest_actor, combat, body, host, guest = cross_ready
    hero.ability_scores = {**hero.ability_scores, 'str': 20}
    combat.entity_positions = {hero.id: {'x': 1, 'y': 5}, guest_actor.id: {'x': 5, 'y': 6}, 'enemy': {'x': 19, 'y': 11}}
    body.update(to_x=7, to_y=5, jump_mode='running')
    await db_session.commit()
    combat_server_dice(d20=[19, 1], damage=[3])
    url = f'/game/combat/{session.id}'
    first = (await post_with_ready_release(client, url, '/move', headers=host, ready_headers=guest, json=body)).json()
    assert first['x'] == 4 and first['movement']['jump']['in_flight']
    combat_server_dice(d20=[1], damage=[10])
    defended = await client.post(url + '/reaction', headers=host, json=choice(hero, combat, first['reaction_prompt']))
    assert defended.status_code == 200, defended.text
    for viewer in [host, guest]:
        snapshot = (await client.get(url, headers=viewer)).json()
        assert snapshot['turn_states'][hero.id]['jump_in_flight']['distance_feet'] == 5
        assert PENDING_MOVE not in str(snapshot)
    prompt = (await client.get(url, headers=guest)).json()['turn_states'][guest_actor.id]['pending_indomitable']
    answer = choice(guest_actor, combat, prompt, 'indomitable')
    assert (await client.post(url + '/reaction', headers=host, json=answer)).status_code == 403
    combat_server_dice(d20=[20])
    done = await client.post(url + '/reaction', headers=guest, json=answer)
    assert done.status_code == 200, done.text
    final = done.json()['movement_result']
    assert final['x'] == 7 and final['movement_used'] == 6 and final['movement']['jump']['landed']
    assert 'jump_in_flight' not in final['combat']['turn_states'][hero.id]
    assert (await client.post(url + '/move', headers=guest, json=body)).status_code == 403
    assert (await client.post(url + '/move', headers=host, json=body)).json()['x'] == 7


async def test_saved_coarse_air_leg_from_k19b_keeps_original_resume_semantics(client, db_session, incoming_battle, combat_server_dice, monkeypatch):
    from services import combat_move_route_service as routes
    from services.combat_movement_cost_service import build_movement_cost_breakdown
    session, hero, combat, auth, _ = incoming_battle
    body = await air_battle(db_session, incoming_battle)
    # The old air leg notices this threat from takeoff to landing as one step.
    combat.entity_positions = {hero.id: {'x': 1, 'y': 5}, 'enemy': {'x': 3, 'y': 6}}
    await db_session.commit()
    original = routes._plan
    async def old_plan(*args):
        route = await original(*args)
        jump = route['jump']
        route['legs'] = [*route['legs'][:2], {'to': jump['landing'], 'jump_breakdown': {
            **build_movement_cost_breakdown({}, jump['takeoff'], jump['landing']), 'jump': deepcopy(jump)}}]
        return route
    monkeypatch.setattr(routes, '_plan', old_plan)
    combat_server_dice(d20=[19], damage=[4])
    url = f'/game/combat/{session.id}'
    first = (await client.post(url + '/move', headers=auth, json=body)).json()
    assert first['x'] == 3 and first['pending_movement'] and not first['movement']['jump']['in_flight']
    monkeypatch.setattr(routes, '_plan', original)
    combat_server_dice(d20=[20], damage=[3])
    resumed = await client.post(url + '/reaction', headers=auth, json=choice(hero, combat, first['reaction_prompt']))
    assert resumed.status_code == 200, resumed.text
    final = resumed.json()['movement_result']
    assert final['x'] == 7 and final['movement_cost'] == 6 and final['movement']['jump']['landed']
    assert not final['hazard_results']


async def test_two_midair_threats_preserve_first_hit_and_one_evasive_die_across_both_pauses(client, db_session, incoming_battle, combat_server_dice):
    session, hero, combat, auth, _ = incoming_battle
    body = await air_battle(db_session, incoming_battle, evasive=True)
    other = {**deepcopy(session.game_state['enemies'][0]), 'id': 'second', 'name': 'Second threat'}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], other]}
    combat.entity_positions = {hero.id: {'x': 1, 'y': 5}, 'enemy': {'x': 4, 'y': 6}, 'second': {'x': 5, 'y': 6}}
    combat.grid_data = {'7_5': 'difficult'}
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[2, 4])
    url = f'/game/combat/{session.id}'
    first = (await client.post(url + '/move', headers=auth, json=body)).json()
    assert first['x'] == 5 and first['movement']['jump']['distance_travelled_feet'] == 10
    combat_server_dice(d20=[18], damage=[4])
    second = await client.post(url + '/reaction', headers=auth, json=choice(hero, combat, first['reaction_prompt'], 'decline'))
    assert second.status_code == 200, second.text
    second = second.json()
    assert second['pending_movement'] and second['reaction_prompt']['attacker_id'] == 'second'
    mid = second['movement_result']
    assert mid['x'] == 6 and len(mid['opportunity_attacks']) == 2
    assert mid['turn_state']['jump_in_flight']['distance_feet'] == 15
    await db_session.refresh(hero)
    assert hero.hp_current == 30 - mid['opportunity_attacks'][0]['damage']
    combat_server_dice(d20=[20], damage=[3])
    last = await client.post(url + '/reaction', headers=auth, json=choice(hero, combat, second['reaction_prompt']))
    assert last.status_code == 200, last.text
    final = last.json()['movement_result']
    attacks = final['opportunity_attacks']
    assert [attack['attack_result']['d20'] for attack in attacks] == [19, 18]
    assert attacks[0]['attack_result']['target_ac'] == attacks[1]['attack_result']['target_ac']
    assert final['x'] == 7 and final['movement_cost'] == 6
    await db_session.refresh(hero)
    assert hero.hp_current == 30 - sum(attack['damage'] for attack in attacks)
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert (await client.post(url + '/move', headers=auth, json=body)).json() == final


async def test_normal_landing_hazard_cannot_leave_unconscious_character_standing(client, db_session, incoming_battle, combat_server_dice):
    session, hero, combat, auth, _ = incoming_battle
    body = await air_battle(db_session, incoming_battle)
    hero.hp_current = 1
    combat.entity_positions = {hero.id: {'x': 1, 'y': 5}, 'enemy': {'x': 19, 'y': 11}}
    combat.grid_data = {'7_5': 'hazard'}
    await db_session.commit()
    combat_server_dice(damage=[2])
    response = await client.post(f'/game/combat/{session.id}/move', headers=auth, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['x'] == 7 and result['movement']['jump']['landed']
    assert {'prone', 'unconscious'} <= set(result['conditions'])
    assert {'prone', 'unconscious'} <= set(result['hazard_result']['conditions'])
