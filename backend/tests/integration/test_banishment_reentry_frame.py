"""New encounters cannot erase an outstanding return site's hazards or extent."""
from copy import deepcopy
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from models import CombatState
from services.banishment_continuation_service import LEDGER, records
from services.long_casting_clock_service import world_tick
from tests.integration.test_banishment_cast import setup as paid_setup
from tests.integration.test_banishment_continuation import stage
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def start_encounter(client, battle, monkeypatch, combat_server_dice):
    session, hero, _, headers = battle
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'narrative': 'A new guard enters the same room.', 'action_type': 'combat',
        'needs_check': {'required': False}, 'state_delta': {'time_cost_minutes': 0,
            'combat_trigger': True, 'initial_enemies': [{'name': 'New guard', 'hp': 100}]}})})
    monkeypatch.setattr('services.langgraph_client.langgraph_client.call_dm_agent', dm)
    combat_server_dice(d20=[20, 1, 1])
    request = {'session_id': session.id, 'character_id': hero.id,
        'action_text': 'Face the approaching guard', 'idempotency_key': str(uuid4())}
    result = await client.post('/game/action', headers=headers, json=request)
    assert result.status_code == 200, result.text
    assert (await client.post('/game/action', headers=headers, json=request)).json() == result.json()
    assert dm.await_count == 1
    return (await client.get(f'/game/combat/{session.id}', headers=headers)).json()


@pytest.mark.parametrize('pending,fault', [(False, None), (True, None), (False, 'before'), (False, 'after')])
async def test_paid_cast_reentry_keeps_original_walls_fire_and_single_payment(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice, combat_turn_intent, pending, fault):
    session, hero, combat, headers = fighter_battle
    url, cast = await paid_setup(db_session, fighter_battle, monkeypatch)
    fire = {'terrain': 'hazard', 'label': 'Original fire', 'damage_dice': '1d6', 'damage_type': 'fire'}
    combat.grid_data = {**combat.grid_data, '6_5': fire, '2_3': 'wall'}
    await db_session.commit()
    # All subsequent game writes use the real application HTTP routes.
    combat_server_dice(d20=[1])
    assert (await client.post(url+'/spell', headers=headers, json=cast)).status_code == 200
    assert (await client.post(url+'/end', headers=headers,
        json={'combat_id': combat.id, 'request_id': str(uuid4())})).status_code == 200
    await db_session.refresh(session)
    key, = records(session)['casts']
    original = deepcopy(records(session)['casts'][key])
    if pending:
        base = f'/game/sessions/{session.id}/banishment-returns'
        entry = (await client.get(base+'/'+hero.id, headers=headers)).json()['concentrations'][0]
        ended = await client.post(base, headers=headers, json={'character_id': hero.id,
            'return_id': entry['id'], 'operation': 'end_concentration', 'request_id': str(uuid4())})
        assert ended.status_code == 200, ended.text
    battle = await start_encounter(client, fighter_battle, monkeypatch, combat_server_dice)
    assert battle['grid_data']['2_3'] == 'wall'
    assert battle['grid_data']['6_5'] == fire
    assert battle['entity_positions'][hero.id] != {'x': 2, 'y': 3}
    combat_server_dice(damage=[5])
    if pending:
        endpoint, request = '/end-turn', await combat_turn_intent(session.id)
    else:
        endpoint, request = '/concentration/end', {'combat_id': battle['combat_id'],
            'character_id': hero.id, 'request_id': str(uuid4())}
    if fault:
        from api.combat import concentration as route
        commit = route.commit_revisioned
        async def interrupted(db, save, **kwargs):
            if fault == 'after': await commit(db, save, **kwargs)
            raise RuntimeError('reentry return commit interrupted')
        monkeypatch.setattr(route, 'commit_revisioned', interrupted)
        with pytest.raises(RuntimeError, match='reentry return commit interrupted'):
            await client.post(url+endpoint, headers=headers, json=request)
        monkeypatch.setattr(route, 'commit_revisioned', commit)
        await db_session.refresh(session)
        actor = next(actor for actor in session.game_state['enemies'] if actor['id'] == 'target')
        assert actor['hp_current'] == (995 if fault == 'after' else 1000)
        if fault == 'after':
            def forbid_roll(*args, **kwargs):
                raise AssertionError('A committed return must not roll again')
            monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
        else:
            combat_server_dice(damage=[5])
    result = await client.post(url+endpoint, headers=headers, json=request)
    assert result.status_code == 200, result.text
    assert (await client.post(url+endpoint, headers=headers, json=request)).json() == result.json()
    await db_session.refresh(session)
    await db_session.refresh(hero)
    row = records(session)['casts'][key]
    target = row['cast']['targets']['target']
    assert target['status'] == 'returned' and target['returned_position'] == {'x': 6, 'y': 5}
    assert target['origin'] == original['cast']['targets']['target']['origin']
    assert row['cast']['concentration_instance_id'] == original['cast']['concentration_instance_id']
    assert next(actor for actor in session.game_state['enemies'] if actor['id'] == 'target')['hp_current'] == 995
    assert hero.spell_slots['4th'] == 1 and world_tick(session) == 1


@pytest.mark.parametrize('leave_again', [False, True])
async def test_legacy_compact_return_extent_survives_reentry_and_second_exit(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice, leave_again):
    session, hero, _, headers = fighter_battle
    key, _, target = await stage(db_session, fighter_battle, remove_enemies=True)
    ledger = deepcopy(session.game_state[LEDGER])
    row = ledger['casts'][key]
    fire = {'terrain': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'}
    row['arena'].update(width=8, height=6, grid_data={'7_2': fire})
    row['cast']['targets'][target]['origin'] = {'x': 17, 'y': 12}
    session.game_state = {**session.game_state, LEDGER: ledger}
    await db_session.commit()
    battle = await start_encounter(client, fighter_battle, monkeypatch, combat_server_dice)
    url = f'/game/combat/{session.id}'
    if leave_again:
        result = await client.post(url+'/end', headers=headers,
            json={'combat_id': battle['combat_id'], 'request_id': str(uuid4())})
        assert result.status_code == 200, result.text
        await db_session.refresh(session)
        saved = records(session)['casts'][key]
        assert (saved['arena']['width'], saved['arena']['height']) == (8, 6)
        assert saved['arena']['grid_data']['7_2'] == fire
        assert saved['cast']['targets'][target]['origin'] == {'x': 17, 'y': 12}
        return
    combat_server_dice(damage=[5])
    result = await client.post(url+'/concentration/end', headers=headers, json={
        'combat_id': battle['combat_id'], 'character_id': hero.id, 'request_id': str(uuid4())})
    assert result.status_code == 200, result.text
    await db_session.refresh(session)
    saved = records(session)['casts'][key]
    assert saved['cast']['targets'][target]['returned_position'] == {'x': 7, 'y': 2}
    assert next(actor for actor in session.game_state['enemies'] if actor['id'] == target)['hp_current'] == 995


@pytest.mark.parametrize('invalid', ['oversized', 'missing_bounds', 'unknown_origin', 'authored_wall'])
async def test_incompatible_reentry_preserves_original_world_record(
        db_session, fighter_battle, sample_module, invalid):
    from services.game_combat_setup_service import init_combat
    from services.character_roster import CharacterRoster
    session, _, _, _ = fighter_battle
    key, _, target = await stage(db_session, fighter_battle, remove_enemies=True)
    ledger = deepcopy(session.game_state[LEDGER])
    row = ledger['casts'][key]
    if invalid == 'oversized': row['arena']['width'] = 30
    if invalid == 'missing_bounds': row['arena'].pop('width')
    if invalid == 'unknown_origin': row['cast']['targets'][target]['origin']['z'] = 10
    if invalid == 'authored_wall': row['arena']['grid_data']['2_3'] = 'wall'
    session.game_state = {**session.game_state, LEDGER: ledger}
    sample_module.parsed_content = {'monsters': [{'id': 'guard', 'name': 'New guard', 'hp': 100}],
        'scenes': [{'id': 'mine', 'name': 'Mine entrance', 'combat_start': {
            'party': [{'x': 2, 'y': 3}], 'enemies': {'guard': [{'x': 17, 'y': 8}]}}}]}
    await db_session.commit()
    before = deepcopy(session.game_state)
    with pytest.raises(HTTPException) as rejected:
        await init_combat(session=session, initial_enemies=['New guard'], module=sample_module,
            characters=await CharacterRoster(db_session, session).party(), db=db_session)
    assert rejected.value.status_code == 409
    assert ('作者布阵' if invalid == 'authored_wall' else '原返场场地') in rejected.value.detail
    await db_session.rollback()
    await db_session.refresh(session)
    assert session.game_state == before and not session.combat_active
    assert await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id)) is None
