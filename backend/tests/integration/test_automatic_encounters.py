"""Objective results share the action transaction and survive combat deletion."""
from copy import deepcopy
from types import SimpleNamespace
import pytest
from pydantic import ValidationError
from sqlalchemy import select, func
from api.auth import create_token
from api.combat._shared import _combat_turn_token, _build_combat_snapshot
from models import CombatState, Character, GameLog
from schemas.encounter_objective import EncounterObjective
from services.encounter_objectives import settle_objective, objective_progress
from services.combat_outcome_service import check_and_cleanup_combat_outcome
from services.combat_service import CombatService
from services.loot_service import claim_loot_item, LootError


@pytest.fixture
async def encounter(db_session, sample_session, sample_character, sample_module, sample_user):
    session, hero = sample_session, sample_character
    sample_module.parsed_content = {**sample_module.parsed_content, 'key_rewards': ['20 gp']}
    session.game_state = {**session.game_state, 'enemies': [
        {'id': 'guard', 'name': '守卫', 'hp_current': 12, 'derived': {'hp_max': 12, 'ac': 12}}]}
    session.combat_active = True
    combat = CombatState(session_id=session.id, round_number=1, current_turn_index=0,
        entity_positions={hero.id: {'x': 2, 'y': 2}, 'guard': {'x': 15, 'y': 8}},
        turn_order=[{'character_id': hero.id, 'name': hero.name, 'is_player': True}],
        turn_states={}, grid_data={'_authored_objective': {'scene_id': 'mine',
            'participant_ids': [hero.id], 'definition': {
                'id': 'escape', 'title': '坚守后撤离', 'kind': 'hold_then_reach', 'rounds': 2,
                'cells': [{'x': 3, 'y': 2}, {'x': 3, 'y': 3}], 'resolution': 'automatic',
                'deadline_round': 5, 'reward_ids': ['loot_gold_0'],
                'success_text': '队伍安全撤出矿洞。', 'failure_text': '出口关闭，请另寻通路。'}}})
    db_session.add(combat)
    await db_session.commit()
    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    return session, hero, combat, headers


def definition(combat, **updates):
    grid = deepcopy(combat.grid_data)
    grid['_authored_objective']['definition'].update(updates)
    combat.grid_data = grid


@pytest.mark.parametrize('patch', [
    {'kind': 'hold_then_reach', 'rounds': 2, 'cells': []},
    {'kind': 'hold_rounds', 'rounds': 2, 'resolution': 'progress_only', 'deadline_round': 4},
    {'kind': 'hold_rounds', 'rounds': 2, 'resolution': 'automatic', 'deadline_round': 2},
    {'kind': 'reach_zone', 'cells': [{'x': 1, 'y': 1}], 'reward_ids': ['missing']},
])
def test_invalid_automatic_contract(patch):
    with pytest.raises(ValidationError):
        EncounterObjective(id='x', title='目标', **patch)


async def test_exit_stays_closed_until_completed_rounds_and_reads_are_pure(db_session, encounter):
    session, hero, combat, _ = encounter
    combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 3, 'y': 2}}
    combat.round_number = 2
    assert await settle_objective(db_session, session, combat) is None
    combat.round_number = 3
    await db_session.commit()
    snapshot = await _build_combat_snapshot(db_session, session, combat)
    assert snapshot['objective_progress']['phase'] == 'reach'
    assert snapshot['objective_progress']['condition_met']
    assert session.combat_active
    assert 'last_encounter_result' not in session.game_state
    public = snapshot['grid_data']['_authored_objective']['definition']
    assert not {'reward_ids', 'success_text', 'failure_text'} & public.keys()
    assert combat.grid_data['_authored_objective']['definition']['reward_ids'] == ['loot_gold_0']


async def test_exit_movement_atomically_ends_and_session_get_recovers(client, db_session, encounter):
    session, hero, combat, headers = encounter
    combat.round_number = 3
    await db_session.commit()
    response = await client.post(f'/game/combat/{session.id}/move', headers=headers, json={
        'entity_id': hero.id, 'to_x': 3, 'to_y': 2, 'expected_turn_token': _combat_turn_token(combat)})
    assert response.status_code == 200, response.text
    assert response.json()['combat_over'] and response.json()['outcome'] == 'objective_success'
    await db_session.refresh(session)
    assert not session.combat_active
    assert await db_session.scalar(select(CombatState.id).where(CombatState.session_id == session.id)) is None
    assert session.session_revision == 1 and session.combat_revision == 1
    assert response.json()['session_revision'] == session.session_revision
    assert response.json()['combat_revision'] == session.combat_revision
    for _ in range(2):
        read = await client.get(f'/game/sessions/{session.id}', headers=headers)
        assert read.status_code == 200, read.text
        assert read.json()['game_state']['last_encounter_result']['status'] == 'succeeded'
    assert session.game_state['loot_pool']['items'][0]['status'] == 'available'
    assert await db_session.scalar(select(func.count(GameLog.id)).where(
        GameLog.session_id == session.id, GameLog.content.like('遭遇结算%'))) == 1


async def test_end_turn_receipt_replays_final_result_after_combat_deleted(
    client, db_session, encounter, combat_turn_intent,
):
    session, hero, combat, headers = encounter
    definition(combat, kind='hold_rounds', cells=[], rounds=1)
    await db_session.commit()
    intent = await combat_turn_intent(session.id)
    url = f'/game/combat/{session.id}/end-turn'
    first = await client.post(url, headers=headers, json=intent)
    assert first.status_code == 200, first.text
    assert first.json()['outcome'] == 'objective_success'
    replay = await client.post(url, headers=headers, json=intent)
    assert replay.status_code == 200 and replay.json() == first.json()
    await db_session.refresh(session)
    assert session.combat_revision == 1


@pytest.mark.parametrize('life,round_number,expected', [
    ('dying', 4, None), ('stable', 4, None), ('dead', 4, 'participant_dead'),
    ('alive', 5, None), ('alive', 6, 'deadline'),
])
async def test_failure_is_not_invented_death(db_session, encounter, life, round_number, expected):
    session, hero, combat, _ = encounter
    hero.hp_current = 12 if life == 'alive' else 0
    hero.death_saves = {'failures': 3 if life == 'dead' else 0, 'stable': life == 'stable'}
    combat.round_number = round_number
    before = (hero.hp_current, deepcopy(hero.death_saves))
    result = await settle_objective(db_session, session, combat)
    if expected:
        assert result['status'] == 'failed' and result['reason'] == expected
        assert not result['reward_ids']
    else:
        assert result is None
    assert (hero.hp_current, hero.death_saves) == before


async def test_original_party_must_arrive_together(db_session, encounter):
    session, hero, combat, _ = encounter
    guest = Character(id='exit-guest', session_id=session.id, name='同伴', race='Human',
        char_class='Fighter', hp_current=10, derived=hero.derived, ability_scores=hero.ability_scores)
    db_session.add(guest)
    combat.round_number = 3
    grid = deepcopy(combat.grid_data)
    grid['_authored_objective']['participant_ids'].append(guest.id)
    combat.grid_data = grid
    combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 3, 'y': 2}, guest.id: {'x': 2, 'y': 3}}
    assert await settle_objective(db_session, session, combat) is None
    combat.entity_positions = {**combat.entity_positions, guest.id: {'x': 3, 'y': 3}}
    result = await settle_objective(db_session, session, combat)
    assert result['status'] == 'succeeded'
    assert set(result['participant_ids']) == {hero.id, guest.id}


async def test_pending_roll_blocks_settlement_and_kill_all_does_not_bypass_exit(db_session, encounter):
    session, hero, combat, _ = encounter
    over, _ = await check_and_cleanup_combat_outcome(db_session, session=session, session_id=session.id,
        enemies=[], check_combat_over=CombatService().check_combat_over)
    assert not over and session.combat_active
    combat.round_number = 3
    combat.entity_positions = {hero.id: {'x': 3, 'y': 2}}
    combat.turn_states = {hero.id: {'pending_attack': {'hit': True}}}
    assert await settle_objective(db_session, session, combat) is None
    combat.turn_states = {}
    assert (await settle_objective(db_session, session, combat))['status'] == 'succeeded'


async def test_reward_claim_and_repeated_encounter_cannot_duplicate(db_session, encounter, sample_module):
    session, hero, combat, _ = encounter
    combat.round_number = 3
    combat.entity_positions = {hero.id: {'x': 3, 'y': 2}}
    result = await settle_objective(db_session, session, combat)
    assert await settle_objective(db_session, session, combat) == result
    claimed = claim_loot_item(session.game_state, sample_module.parsed_content, loot_id='loot_gold_0',
        character_id=hero.id, character_name=hero.name, equipment={})
    assert claimed['equipment']['gold'] == 20
    session.game_state = claimed['game_state']
    again = CombatState(id='new-battle', session_id=session.id, grid_data=deepcopy(combat.grid_data),
        round_number=3, current_turn_index=0, turn_order=deepcopy(combat.turn_order),
        entity_positions=deepcopy(combat.entity_positions), turn_states={})
    result = await settle_objective(db_session, session, again)
    assert result['reward_ids'] == []
    with pytest.raises(LootError, match='already claimed'):
        claim_loot_item(session.game_state, sample_module.parsed_content, loot_id='loot_gold_0',
            character_id=hero.id, character_name=hero.name, equipment=claimed['equipment'])


async def test_rollback_leaves_no_half_settlement(db_session, encounter):
    session, hero, combat, _ = encounter
    combat.round_number = 3
    combat.entity_positions = {hero.id: {'x': 3, 'y': 2}}
    await db_session.commit()
    await settle_objective(db_session, session, combat)
    await db_session.flush()
    await db_session.rollback()
    await db_session.refresh(session)
    assert session.combat_active and 'last_encounter_result' not in session.game_state
    assert await db_session.scalar(select(func.count(GameLog.id)).where(GameLog.session_id == session.id)) == 0


@pytest.mark.parametrize('pending_attack', [False, True])
async def test_manual_end_records_abort_without_reward(client, db_session, encounter, pending_attack):
    session, hero, combat, headers = encounter
    if pending_attack:
        combat.turn_states = {hero.id: {'pending_attack': {'hit': True}}}
        await db_session.commit()
    response = await client.post(f'/game/combat/{session.id}/end', headers=headers)
    if pending_attack:
        assert response.status_code == 409
        await db_session.refresh(session)
        assert session.combat_active and 'last_encounter_result' not in session.game_state
        return
    assert response.status_code == 200, response.text
    await db_session.refresh(session)
    result = session.game_state['last_encounter_result']
    assert result['status'] == 'aborted' and result['reward_ids'] == []


async def test_wall_route_rejected_before_spending_movement(client, db_session, encounter):
    session, hero, combat, headers = encounter
    combat.grid_data = {**combat.grid_data, '3_2': {'terrain': 'wall'}}
    await db_session.commit()
    response = await client.post(f'/game/combat/{session.id}/move', headers=headers, json={
        'entity_id': hero.id, 'to_x': 4, 'to_y': 2, 'expected_turn_token': _combat_turn_token(combat)})
    assert response.status_code == 400 and '障碍' in response.text
    await db_session.refresh(combat)
    assert combat.entity_positions[hero.id] == {'x': 2, 'y': 2}
    await db_session.refresh(session)
    assert session.combat_revision == 0


async def test_last_enemy_dodge_finishes_hold_in_same_commit(client, db_session, encounter, monkeypatch):
    session, hero, combat, headers = encounter
    definition(combat, kind='hold_rounds', cells=[], rounds=1)
    combat.turn_order = [*combat.turn_order, {'character_id': 'guard', 'name': '守卫', 'is_enemy': True}]
    combat.current_turn_index = 1
    await db_session.commit()
    async def dodge(**kwargs):
        assert kwargs['battlefield']['objective']['scope'] == 'automatic'
        return {'action_type': 'dodge', 'reason': '守住位置'}
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', dodge)
    response = await client.post(f'/game/combat/{session.id}/ai-turn', headers=headers,
        json={'expected_turn_token': _combat_turn_token(combat)})
    assert response.status_code == 200, response.text
    assert response.json()['outcome'] == 'objective_success'
    await db_session.refresh(session)
    assert session.session_revision == 1 and session.combat_revision == 1
    assert not session.combat_active


@pytest.mark.parametrize('party_size', [1, 2])
async def test_mine_scenario_full_rounds_exit_and_reward_recovery(
    client, db_session, encounter, sample_module, sample_user, combat_turn_intent, monkeypatch, party_size,
):
    import json
    from pathlib import Path
    from models import User, SessionMember
    from schemas.authored_module import AuthoredModule
    from services.game_combat_setup_service import init_combat
    session, hero, old_combat, host_headers = encounter
    module = AuthoredModule.model_validate_json(
        (Path(__file__).resolve().parents[3] / 'examples/modules/mine-evacuation.json').read_text(encoding='utf-8'))
    sample_module.parsed_content = module.content.model_dump(mode='json')
    session.game_state = {'location_graph': {'current_location_id': 'mine'}}
    party = [hero]
    headers = [host_headers]
    if party_size == 2:
        guest = User(id='mine-guest', username='mine-guest', password_hash='unused')
        companion = Character(id='mine-guest-hero', user_id=guest.id, session_id=session.id,
            name='同伴', race='Human', char_class='Fighter', is_player=True,
            ability_scores=hero.ability_scores, derived=hero.derived, hp_current=12)
        session.is_multiplayer = True
        session.host_user_id = sample_user.id
        session.room_code = '374910'
        db_session.add_all([guest, companion,
            SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role='host'),
            SessionMember(session_id=session.id, user_id=guest.id, character_id=companion.id, role='player')])
        party.append(companion)
        headers.append({'Authorization': f'Bearer {create_token(guest.id, guest.username)}'})
    await init_combat(session=session, initial_enemies=[{'monster_id': 'mine-raider'}],
        characters=party, module=sample_module, db=db_session)
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    enemy = session.game_state['enemies'][0]
    combat.turn_order = [{'character_id': c.id, 'name': c.name, 'is_player': True} for c in party] + [
        {'character_id': enemy['id'], 'name': enemy['name'], 'is_enemy': True}]
    combat.current_turn_index = 0
    await db_session.commit()
    async def dodge(**kwargs):
        return {'action_type': 'dodge', 'reason': '固定模拟：观察出口'}
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', dodge)
    # Real HTTP mutations, controlled AI decision; no external model call.
    for _ in range(3):
        for auth in headers:
            intent = await combat_turn_intent(session.id)
            response = await client.post(f'/game/combat/{session.id}/end-turn', headers=auth, json=intent)
            assert response.status_code == 200 and not response.json()['combat_over'], response.text
        await db_session.refresh(combat)
        response = await client.post(f'/game/combat/{session.id}/ai-turn', headers=host_headers,
            json={'expected_turn_token': _combat_turn_token(combat)})
        assert response.status_code == 200 and not response.json()['combat_over'], response.text
    await db_session.refresh(combat)
    assert combat.round_number == 4
    assert combat.grid_data['_battlefield_theme'] == 'mine'
    for index, (character, auth) in enumerate(zip(party, headers)):
        if party_size == 2 and index == 0:
            forbidden = await client.post(f'/game/combat/{session.id}/move', headers=headers[1], json={
                'entity_id': hero.id, 'to_x': 2, 'to_y': 4, 'expected_turn_token': _combat_turn_token(combat)})
            assert forbidden.status_code == 403
        response = await client.post(f'/game/combat/{session.id}/move', headers=auth, json={
            'entity_id': character.id, 'to_x': 2, 'to_y': 4 + index, 'expected_turn_token': _combat_turn_token(combat)})
        assert response.status_code == 200, response.text
        assert bool(response.json()['combat_over']) == (index == party_size - 1)
        if index < party_size - 1:
            intent = await combat_turn_intent(session.id)
            await client.post(f'/game/combat/{session.id}/end-turn', headers=auth, json=intent)
            await db_session.refresh(combat)
    results = []
    for auth in headers:
        response = await client.get(f'/game/sessions/{session.id}', headers=auth)
        assert response.status_code == 200, response.text
        results.append(response.json()['game_state']['last_encounter_result'])
    assert all(result == results[0] for result in results)
    assert results[0]['status'] == 'succeeded' and results[0]['reward_ids'] == ['loot_gold_0']
