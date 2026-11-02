"""Real encounter exits retain the original Banishment and its world clock."""
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import CombatState
from services.banishment_continuation_service import records
from services.long_casting_clock_service import enter_combat_clock, world_tick
from tests.integration.test_banishment_world_presence import setup
from tests.integration.test_banishment_continuation import tick
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def prepare(db, battle, *, native='astral', character=False, used=True):
    session, hero, combat, _ = battle
    source, target = await setup(db, battle, native=native, character=character)
    enter_combat_clock(session, combat)
    combat.turn_states = {hero.id: {'action_used': used}}
    await db.commit()
    return source, target


@pytest.mark.parametrize('native', ['material', 'astral'])
@pytest.mark.parametrize('character', [False, True])
@pytest.mark.parametrize('used', [False, True])
async def test_manual_exit_keeps_original_effect_and_elapsed_time(
        client, db_session, fighter_battle, native, character, used):
    session, hero, combat, headers = fighter_battle
    source, target = await prepare(db_session, fighter_battle, native=native, character=character, used=used)
    cost = deepcopy((hero.spell_slots, hero.hp_current, hero.class_resources))
    combat_id = str(combat.id)
    body = {'request_id': str(uuid4()), 'combat_id': combat_id}
    url = f'/game/combat/{session.id}/end'
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200 and first.json()['combat_over'], first.text
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert not session.combat_active
    assert await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id)) is None
    row, = records(session)['casts'].values()
    assert row['combat_id'] == combat_id and row['cast_id'] == 'world-presence'
    assert row['cast']['caster_id'] == source and row['phase'] == 'active'
    assert row['cast']['targets'][target]['status'] == 'active'
    assert row['clock'] == {'last_world_tick': int(used), 'remaining_rounds': 10 - int(used)}
    assert (hero.spell_slots, hero.hp_current, hero.class_resources) == cost
    assert (await client.post(url, headers=headers, json=body)).json() == first.json()
    await db_session.refresh(session)
    assert world_tick(session) == int(used)
    # The production adventure projection exposes an active effect, not an
    # immediate return; the private cast/geometry never appear in its JSON.
    view = await client.get(f'/game/sessions/{session.id}/banishment-returns/{hero.id}', headers=headers)
    assert view.status_code == 200 and view.json()['entries'][0]['status'] == 'active', view.text
    assert 'remaining_rounds' not in view.text and 'world-presence' not in view.text
    await tick(db_session, session, 10 - int(used))
    await db_session.commit()
    await db_session.refresh(session)
    row, = records(session)['casts'].values()
    assert row['phase'] == 'finished' and row['clock']['remaining_rounds'] == 0
    assert row['cast']['targets'][target]['status'] == ('departed' if native == 'astral' else 'returned')
    assert row['cast']['targets'][target]['full_duration'] is True


@pytest.mark.parametrize('after_commit', [False, True])
async def test_exit_failure_recovers_same_clock_and_source(
        client, db_session, fighter_battle, monkeypatch, after_commit):
    import api.combat.ai_end as route
    session, hero, combat, headers = fighter_battle
    await prepare(db_session, fighter_battle)
    ids = session.id, combat.id
    body = {'request_id': str(uuid4()), 'combat_id': ids[1]}
    url = f'/game/combat/{ids[0]}/end'
    original = route.commit_revisioned
    async def failure(db, session, **kwargs):
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('exit commit interrupted')
    monkeypatch.setattr(route, 'commit_revisioned', failure)
    with pytest.raises(RuntimeError, match='exit commit interrupted'):
        await client.post(url, headers=headers, json=body)
    monkeypatch.setattr(route, 'commit_revisioned', original)
    await db_session.refresh(session)
    assert world_tick(session) == int(after_commit)
    assert bool(records(session)['casts']) is after_commit
    assert session.combat_active is (not after_commit)
    recovered = await client.post(url, headers=headers, json=body)
    assert recovered.status_code == 200 and recovered.json()['combat_over'], recovered.text
    assert (await client.post(url, headers=headers, json=body)).json() == recovered.json()
    await db_session.refresh(session)
    row, = records(session)['casts'].values()
    assert row['clock'] == {'last_world_tick': 1, 'remaining_rounds': 9}
    assert row['cast_id'] == 'world-presence' and row['phase'] == 'active'


@pytest.mark.parametrize('outcome', ['victory', 'defeat'])
async def test_shared_outcome_cleanup_transfers_without_ending_concentration(
        db_session, fighter_battle, outcome):
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    session, hero, _, _ = fighter_battle
    await prepare(db_session, fighter_battle)
    result = await check_and_cleanup_combat_outcome(db_session, session=session,
        session_id=session.id, enemies=session.game_state['enemies'],
        check_combat_over=lambda *_: (True, outcome))
    assert result == (True, outcome)
    await db_session.commit()
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert hero.concentration == 'Banishment'
    row, = records(session)['casts'].values()
    assert row['phase'] == 'active' and row['clock']['remaining_rounds'] == 9
    assert not session.combat_active


async def test_clock_close_rejects_unfinished_return_instead_of_erasing_choice(
        db_session, fighter_battle):
    from fastapi import HTTPException
    from services.combat_banishment_service import end_banishments_for_caster
    from services.long_casting_clock_service import leave_combat_clock
    session, _, combat, _ = fighter_battle
    source, _ = await prepare(db_session, fighter_battle)
    combat.grid_data = {**combat.grid_data, '6_5': {'terrain': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'}}
    await end_banishments_for_caster(db_session, session=session, combat=combat, caster_id=source)
    before = deepcopy((session.game_state, combat.grid_data, combat.entity_positions))
    with pytest.raises(HTTPException) as error:
        await leave_combat_clock(db_session, session, combat)
    assert error.value.status_code == 409
    assert (session.game_state, combat.grid_data, combat.entity_positions) == before
    assert world_tick(session) == 0 and not records(session)['casts']


@pytest.mark.parametrize('status', ['succeeded', 'failed', 'aborted'])
async def test_author_objective_settlement_keeps_cast_and_does_not_duplicate_time(
        db_session, fighter_battle, status):
    from services.encounter_objectives import settle_objective
    from services.long_casting_clock_service import leave_combat_clock
    session, hero, combat, _ = fighter_battle
    await prepare(db_session, fighter_battle)
    definition = {'id': 'leave-mine', 'title': '撤出矿井', 'kind': 'reach_zone',
        'resolution': 'automatic', 'cells': [{'x': 5, 'y': 5}]}
    if status == 'failed':
        definition['deadline_round'] = 1
        combat.round_number = 2
        state = deepcopy(session.game_state)
        state['gameplay']['adjudication']['combat_clock']['round_number'] = 2
        session.game_state = state
    combat.grid_data = {**combat.grid_data, '_authored_objective': {
        'definition': definition, 'participant_ids': [hero.id], 'scene_id': 'mine'}}
    result = await settle_objective(db_session, session, combat, aborted=status == 'aborted')
    assert result['status'] == status
    after = deepcopy(session.game_state)
    assert await settle_objective(db_session, session, combat, aborted=status == 'aborted') == result
    assert await leave_combat_clock(db_session, session, combat) == 0
    assert session.game_state == after
    await db_session.commit()
    await db_session.refresh(session)
    row, = records(session)['casts'].values()
    assert row['phase'] == 'active' and row['cast']['targets']['target']['status'] == 'active'
    assert row['clock']['remaining_rounds'] == (8 if status == 'failed' else 9)
    assert world_tick(session) == 1


@pytest.mark.parametrize('native', ['material', 'astral'])
async def test_last_final_interval_does_not_reset_duration_or_recast(
        client, db_session, fighter_battle, native):
    session, hero, combat, headers = fighter_battle
    await prepare(db_session, fighter_battle, native=native)
    # Nine completed rounds plus the actual, already-used final round.
    combat.round_number = 10
    state = deepcopy(session.game_state)
    state['gameplay']['adjudication']['combat_clock']['round_number'] = 10
    session.game_state = state
    await db_session.commit()
    result = await client.post(f'/game/combat/{session.id}/end', headers=headers,
        json={'request_id': str(uuid4()), 'combat_id': combat.id})
    assert result.status_code == 200 and result.json()['combat_over'], result.text
    await db_session.refresh(session)
    row, = records(session)['casts'].values()
    assert row['clock']['remaining_rounds'] == 0
    target = row['cast']['targets']['target']
    assert target['full_duration'] is True
    if native == 'astral':
        assert target['status'] == 'departed'
    else:
        from services.world_banishment_return_service import return_id
        key, = records(session)['casts']
        # Exit's final world interval is after tactical reactions close. An
        # arrival then uses the adventure command and its saved consequences.
        answer = await client.post(f'/game/sessions/{session.id}/banishment-returns', headers=headers,
            json={'request_id': str(uuid4()), 'character_id': hero.id, 'return_id': return_id(key, 'target')})
        assert answer.status_code == 200 and answer.json()['status'] == 'completed', answer.text
