import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_movement_incoming_reactions import incoming_battle, prepare, choice  # noqa: F401
from tests.integration.test_ready_incoming_reactions import prepare_ready

pytestmark = pytest.mark.integration


async def setup_jump(db, battle, hero, *, level=7, strength=18, difficult=False):
    session, combat, headers, attack, _ = battle
    hero.char_class, hero.subclass, hero.level = 'Fighter', 'Champion', level
    hero.ability_scores = dict(str=strength, dex=14, con=14, int=10, wis=10, cha=10)
    hero.derived = calc_derived('Fighter', level, hero.ability_scores, 'Champion')
    hero.conditions, hero.proficient_skills = [], []
    hero.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    combat.entity_positions = {hero.id: {'x': 1, 'y': 1}, 'target': {'x': 19, 'y': 11}}
    combat.grid_data = {'7_1': 'difficult'} if difficult else {}
    combat.turn_states = {hero.id: {'movement_used': 0, 'movement_max': 6, 'base_movement_max': 6}}
    await db.commit()
    return session, combat, headers, {'entity_id': hero.id, 'to_x': 7, 'to_y': 1,
        'request_id': str(uuid4()), 'combat_id': combat.id, 'expected_turn_token': attack['expected_turn_token'], 'jump_mode': 'running'}


@pytest.mark.parametrize('level,allowed', [(6, False), (7, True)])
async def test_champion_jump_moves_and_spends_actual_distance_once(client, db_session, battle, sample_character, level, allowed):
    session, combat, auth, body = await setup_jump(db_session, battle, sample_character, level=level)
    url = f'/game/combat/{session.id}'
    snapshot = (await client.get(url, headers=auth)).json()
    assert snapshot['entities'][sample_character.id]['derived']['jump']['running_long_jump_feet'] == (22 if allowed else 18)
    assert snapshot['entities'][sample_character.id]['derived']['weapon_grip_options'][0]['item_name'] == 'Longsword'
    response = await client.post(url + '/move', headers=auth, json=body)
    assert response.status_code == (200 if allowed else 400), response.text
    await db_session.refresh(combat)
    if not allowed:
        assert combat.entity_positions[sample_character.id] == {'x': 1, 'y': 1}
        assert combat.turn_states[sample_character.id]['movement_used'] == 0
        return
    assert response.json()['movement']['jump']['jump_distance_feet'] == 20
    assert response.json()['movement_used'] == 6
    assert not combat.turn_states[sample_character.id].get('action_used')
    assert (await client.post(url + '/move', headers=auth, json=body)).json() == response.json()
    assert (await client.post(url + '/move', headers=auth, json={**body, 'jump_mode': 'standing'})).status_code == 409


@pytest.mark.parametrize('roll,prone', [(5, True), (6, False)])
async def test_difficult_landing_uses_champion_half_proficiency_and_replays_no_new_roll(client, db_session, battle, sample_character, combat_server_dice, roll, prone):
    session, combat, auth, body = await setup_jump(db_session, battle, sample_character, difficult=True)
    combat_server_dice(d20=[roll])
    url = f'/game/combat/{session.id}/move'
    responses = await asyncio.gather(*(client.post(url, headers=auth, json=body) for _ in range(2)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    data = responses[0].json()
    landing = data['movement']['jump']['landing_check']
    assert landing['modifier'] == 4 and landing['remarkable_athlete_bonus'] == 2
    assert data['movement_used'] == 6
    assert ('prone' in data['conditions']) is prone
    await db_session.refresh(sample_character)
    assert ('prone' in sample_character.conditions) is prone


@pytest.mark.parametrize('block', ['wall', 'speed', 'budget', 'occupied', 'hazard_runup'])
async def test_jump_does_not_bypass_walls_conditions_budget_or_creature_clearance(client, db_session, battle, sample_character, block):
    session, combat, auth, body = await setup_jump(db_session, battle, sample_character)
    if block == 'wall': combat.grid_data = {'4_1': 'wall'}
    if block == 'speed': sample_character.conditions = ['grappled']
    if block == 'budget': combat.turn_states = {sample_character.id: {'movement_used': 2, 'movement_max': 6, 'base_movement_max': 6}}
    if block == 'occupied': combat.entity_positions = {**combat.entity_positions, 'target': {'x': 5, 'y': 1}}
    if block == 'hazard_runup': combat.grid_data = {'2_1': 'hazard'}
    await db_session.commit()
    before = deepcopy(combat.turn_states)
    response = await client.post(f'/game/combat/{session.id}/move', headers=auth, json=body)
    assert response.status_code == 400, response.text
    await db_session.refresh(combat)
    assert combat.entity_positions[sample_character.id] == {'x': 1, 'y': 1}
    assert combat.turn_states == before


async def test_jump_restores_after_opportunity_defense_with_original_mode_and_landing(client, db_session, incoming_battle, combat_server_dice):
    session, hero, combat, auth, _ = incoming_battle
    body = await prepare(db_session, incoming_battle)
    body.update(jump_mode='standing', to_x=7, to_y=5)
    combat.grid_data = {'7_5': 'difficult'}
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[3])
    url = f'/game/combat/{session.id}'
    initial = await client.post(url + '/move', headers=auth, json=body)
    assert initial.status_code == 200, initial.text
    assert initial.json()['pending_movement']
    assert initial.json()['x'] == 6
    combat_server_dice(d20=[1], damage=[3])
    decision = choice(hero, combat, initial.json()['reaction_prompt'], 'parry')
    resumed = await client.post(url + '/reaction', headers=auth, json=decision)
    assert resumed.status_code == 200, resumed.text
    result = resumed.json()['movement_result']
    assert result['x'] == 7 and result['movement']['jump']['mode'] == 'standing'
    assert result['movement']['jump']['landing_check']['d20'] == 1
    assert 'prone' in result['conditions']
    replay = await client.post(url + '/move', headers=auth, json=body)
    assert replay.status_code == 200 and replay.json()['movement'] == result['movement']


async def test_readied_hit_resume_does_not_reroll_already_completed_landing(client, db_session, incoming_battle, combat_server_dice):
    session, hero, combat, auth, _ = incoming_battle
    body = await prepare_ready(db_session, incoming_battle)
    body['jump_mode'] = 'standing'
    combat.grid_data = {'6_5': 'difficult'}
    await db_session.commit()
    combat_server_dice(d20=[1, 19], damage=[3])
    url = f'/game/combat/{session.id}'
    initial = await client.post(url + '/move', headers=auth, json=body)
    assert initial.status_code == 200, initial.text
    assert initial.json()['pending_movement'] and initial.json()['x'] == 6
    assert initial.json()['movement']['jump']['landed']
    assert initial.json()['movement']['jump']['landing_check']['d20'] == 1
    await db_session.refresh(hero)
    assert 'prone' in hero.conditions
    combat_server_dice(d20=[20], damage=[3])
    resumed = await client.post(url + '/reaction', headers=auth, json=choice(hero, combat, initial.json()['reaction_prompt'], 'parry'))
    assert resumed.status_code == 200, resumed.text
    result = resumed.json()['movement_result']
    assert result['movement']['jump']['landing_check']['d20'] == 1
    assert result['movement_used'] == 1 and 'prone' in result['conditions']


async def test_incoming_reaction_revalidates_changed_jump_capacity_before_takeoff(client, db_session, incoming_battle, combat_server_dice):
    session, hero, combat, auth, _ = incoming_battle
    body = await prepare(db_session, incoming_battle)
    body.update(jump_mode='standing', to_x=7, to_y=5)
    combat_server_dice(d20=[19], damage=[3])
    url = f'/game/combat/{session.id}'
    initial = await client.post(url + '/move', headers=auth, json=body)
    assert initial.status_code == 200 and initial.json()['pending_movement']
    await db_session.refresh(hero)
    hero.ability_scores = {**hero.ability_scores, 'str': 3}
    await db_session.commit()
    resumed = await client.post(url + '/reaction', headers=auth, json=choice(hero, combat, initial.json()['reaction_prompt'], 'parry'))
    assert resumed.status_code == 200, resumed.text
    result = resumed.json()['movement_result']
    assert result['x'] == 6 and result['movement_stop']['reason'] == 'jump_capacity_changed'
    assert not result['movement']['jump']['landed']
    assert result['movement_used'] == 0
    assert result['movement_cost'] == 0 and '起跳取消' in result['narration']


async def test_completed_jump_receipt_requires_current_controller(client, db_session, battle, sample_character, sample_user):
    from schemas.gameplay import CharacterController
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    session, _, auth, body = await setup_jump(db_session, battle, sample_character)
    url = f'/game/combat/{session.id}/move'
    original = await client.post(url, headers=auth, json=body)
    assert original.status_code == 200, original.text
    await db_session.refresh(session)
    state = read_gameplay_state(session)
    state.controllers[sample_character.id] = CharacterController(kind='human', user_id='new-controller')
    write_gameplay_state(session, state)
    await db_session.commit()
    assert (await client.post(url, headers=auth, json=body)).status_code == 403
    state.controllers[sample_character.id] = CharacterController(kind='human', user_id=sample_user.id)
    write_gameplay_state(session, state)
    await db_session.commit()
    assert (await client.post(url, headers=auth, json=body)).json() == original.json()


@pytest.mark.parametrize('after_commit', [False, True])
async def test_jump_commit_fault_keeps_single_paid_move_and_landing(client, db_session, battle, sample_character, monkeypatch, combat_server_dice, after_commit):
    from api.combat import movement
    from services.state_revision_service import COMBAT_BATCH_KEY
    session, combat, auth, body = await setup_jump(db_session, battle, sample_character, difficult=True)
    commit = movement.commit_revisioned
    async def faulty(db, current, **kwargs):
        if db.sync_session.info.get(COMBAT_BATCH_KEY):
            return await commit(db, current, **kwargs)
        if after_commit: await commit(db, current, **kwargs)
        raise RuntimeError('jump commit fault')
    monkeypatch.setattr(movement, 'commit_revisioned', faulty)
    combat_server_dice(d20=[6])
    url = f'/game/combat/{session.id}/move'
    with pytest.raises(RuntimeError, match='jump commit fault'):
        await client.post(url, headers=auth, json=body)
    monkeypatch.setattr(movement, 'commit_revisioned', commit)
    await db_session.refresh(combat)
    assert combat.entity_positions[sample_character.id]['x'] == (7 if after_commit else 1)
    response = await client.post(url, headers=auth, json=body)
    assert response.status_code == 200, response.text
    assert response.json()['movement_used'] == 6
    assert response.json()['movement']['jump']['landing_check']['d20'] == 6
