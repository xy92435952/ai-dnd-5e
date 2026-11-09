"""D1 source service: absolute world deadlines survive storage and new combats.

HTTP exit/clock/GET ownership is exercised separately by policy contract tests.
These tests use the isolated in-memory SQLite fixture, never a running server.
"""
from copy import deepcopy
import json
from uuid import uuid4

import pytest

from models import Character, CombatState
from services import ray_of_frost_service as frost
from services.combat_concentration_effect_service import _source_map, _set_source_map
from services.combat_turn_state_service import get_turn_state, save_turn_state, add_dash_movement
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401

pytestmark = pytest.mark.integration


def set_tick(session, tick):
    state = read_gameplay_state(session)
    state.world.clock.elapsed_minutes, state.world.clock.subminute_rounds = divmod(tick, 10)
    write_gameplay_state(session, state)


def enemy(session):
    return session.game_state['enemies'][0]


async def hit(db, session, combat, caster_id, target_id='target'):
    enemies = deepcopy(session.game_state['enemies'])
    await frost.apply_ray_of_frost_hit(db, session=session, combat=combat,
        target_id=target_id, enemies=enemies, caster_id=caster_id,
        spell_name='Ray of Frost', spell={})
    session.game_state = {**session.game_state, 'enemies': enemies}
    target = enemy(session) if target_id == 'target' else await db.get(Character, target_id)
    return deepcopy(frost.sources(target)[-1])


@pytest.mark.parametrize('final_elapsed', [0, 1])
async def test_handoff_uses_actual_final_time_preserves_identity_and_public_hint(
        db_session, spell_battle, final_elapsed):
    session, caster, combat, *_ = spell_battle
    set_tick(session, 9)
    original = await hit(db_session, session, combat, caster.id)
    set_tick(session, 9 + final_elapsed)  # Already advanced by the owning coordinator.
    changes = await frost.handoff_ray_of_frost_sources(db_session, session, combat,
        final_elapsed_rounds=final_elapsed)
    assert original['condition_instance_id'] not in json.dumps(changes)
    assert 'ray_frost_clock' not in json.dumps(changes)
    assert 'world_expires_at_tick' not in json.dumps(changes)
    await db_session.commit()
    await db_session.refresh(session)
    if final_elapsed:
        assert not frost.sources(enemy(session))
        assert frost.speed_reduction(enemy(session)) == 0
        assert get_turn_state(combat, 'target')['movement_max'] == 6
    else:
        row = frost.sources(enemy(session))[0]
        assert row['condition_instance_id'] == original['condition_instance_id']
        assert row['caster_id'] == original['caster_id']
        assert row['spell_duration'] == 'instantaneous'
        assert row['ray_frost_clock'] == {**original['ray_frost_clock'],
            'mode': 'world', 'world_handoff_tick': 9, 'world_expires_at_tick': 10}
        duration = enemy(session)['condition_durations']['ray_of_frost']
        assert duration == {'spell_name': 'Ray of Frost', 'speed_reduction_ft': 10,
            'expires_on': 'world_time', 'remaining_seconds': 6, 'clock': 'caster_turn'}
        assert frost.speed_reduction(enemy(session)) == 10


async def test_saved_world_deadline_never_restarts_on_reentry_or_original_caster_start(
        db_session, spell_battle):
    session, caster, combat, *_ = spell_battle
    set_tick(session, 39)
    await hit(db_session, session, combat, caster.id)
    await frost.handoff_ray_of_frost_sources(db_session, session, combat, final_elapsed_rounds=0)
    await db_session.commit()
    await db_session.refresh(session)
    saved = deepcopy(frost.sources(enemy(session))[0])
    # A real saved replacement CombatState, with fresh default speed allowances.
    later = CombatState(id=str(uuid4()), session_id=session.id, round_number=1,
        current_turn_index=0, turn_order=deepcopy(combat.turn_order),
        entity_positions=deepcopy(combat.entity_positions), turn_states={})
    db_session.add(later)
    await db_session.flush()
    turn = get_turn_state(later, 'target')
    add_dash_movement(turn)
    turn['movement_used'] = 3
    save_turn_state(later, 'target', turn)
    await frost.advance_world_ray_of_frost(db_session, session, combat=later)
    assert get_turn_state(later, 'target')['movement_max'] == 8
    assert get_turn_state(later, 'target')['movement_used'] == 3
    combat.round_number += 1
    await frost.expire_ray_of_frost_source(db_session, session, combat, source_id=caster.id)
    await frost.handoff_ray_of_frost_sources(db_session, session, later, final_elapsed_rounds=0)
    assert frost.sources(enemy(session)) == [saved]
    assert world_tick(session) == 39
    set_tick(session, 40)
    await frost.advance_world_ray_of_frost(db_session, session, combat=later)
    assert frost.sources(enemy(session)) == []
    turn = get_turn_state(later, 'target')
    assert (turn['movement_max'], turn['movement_used'], turn['speed_allowances']) == (12, 3, 2)
    stable = deepcopy((session.game_state, later.turn_states))
    assert await frost.advance_world_ray_of_frost(db_session, session, combat=later) == []
    assert stable == (session.game_state, later.turn_states)


@pytest.mark.parametrize('first_clock', ['world', 'caster'])
async def test_mixed_sources_expire_only_their_own_clock_and_restore_other_projection(
        db_session, spell_battle, first_clock):
    session, caster, combat, *_ = spell_battle
    world_row = await hit(db_session, session, combat, caster.id)
    await frost.handoff_ray_of_frost_sources(db_session, session, combat, final_elapsed_rounds=0)
    combat.round_number += 1
    combat_row = await hit(db_session, session, combat, 'second-caster')
    combat.round_number += 1
    if first_clock == 'world':
        set_tick(session, 1)
        await frost.advance_world_ray_of_frost(db_session, session, combat=combat)
        expected, hint = combat_row, 'caster_turn_start'
    else:
        await frost.expire_ray_of_frost_source(db_session, session, combat, source_id='second-caster')
        expected, hint = world_row, 'world_time'
    assert [row['condition_instance_id'] for row in frost.sources(enemy(session))] == [expected['condition_instance_id']]
    assert enemy(session)['condition_durations']['ray_of_frost']['expires_on'] == hint
    assert get_turn_state(combat, 'target')['movement_max'] == 4
    set_tick(session, 1)
    await frost.advance_world_ray_of_frost(db_session, session, combat=combat)
    await frost.expire_ray_of_frost_source(db_session, session, combat, source_id='second-caster')
    assert frost.sources(enemy(session)) == []
    assert get_turn_state(combat, 'target')['movement_max'] == 6


@pytest.mark.parametrize('other_source', [False, True])
async def test_absent_party_and_retained_npc_expire_without_creating_offboard_turns(
        db_session, spell_battle, other_source):
    session, caster, combat, *_ = spell_battle
    await hit(db_session, session, combat, 'npc-caster')
    await hit(db_session, session, combat, 'npc-caster', caster.id)
    await frost.handoff_ray_of_frost_sources(db_session, session, combat, final_elapsed_rounds=0)
    retained = deepcopy(enemy(session))
    if other_source:
        from services.combat_concentration_effect_service import track_concentration_condition
        retained['conditions'].append('blinded')
        track_concentration_condition(retained, 'blinded', caster_id='npc-caster',
            spell_name='Blindness/Deafness', source_type='spell',
            condition_preexisting=False, duration_value=5)
    other_saved = deepcopy(_source_map(retained).get('blinded'))
    npc = {'id': 'npc-caster', 'name': 'Original NPC'}
    assert frost.needed_ray_of_frost_entities([caster, retained, npc]) == {caster.id, 'target', 'npc-caster'}
    session.game_state = {**session.game_state, 'enemies': [], '_stoneskin_entities': {
        'target': {'actor': retained, 'world_entity_id': None},
        'npc-caster': {'actor': npc, 'world_entity_id': None}}}
    combat.entity_positions = {}
    combat.turn_states = {}
    set_tick(session, 1)
    await frost.advance_world_ray_of_frost(db_session, session, combat=combat)
    await db_session.commit()
    for item in (session, caster, combat):
        await db_session.refresh(item)
    assert frost.sources(caster) == []
    ledger = session.game_state.get('_stoneskin_entities') or {}
    assert set(ledger) == ({'target'} if other_source else set())
    if other_source:
        retained = ledger['target']['actor']
        assert frost.sources(retained) == []
        assert _source_map(retained)['blinded'] == other_saved
    assert combat.turn_states == {}
    assert frost.needed_ray_of_frost_entities([caster, *(row['actor'] for row in ledger.values()), npc]) == set()


async def test_handoff_and_expiry_remain_in_callers_transaction(db_session, spell_battle):
    session, caster, combat, *_ = spell_battle
    original = await hit(db_session, session, combat, caster.id)
    await db_session.commit()
    await frost.handoff_ray_of_frost_sources(db_session, session, combat, final_elapsed_rounds=0)
    await db_session.rollback()
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert frost.sources(enemy(session)) == [original]
    await frost.handoff_ray_of_frost_sources(db_session, session, combat, final_elapsed_rounds=0)
    await db_session.commit()
    saved = deepcopy(frost.sources(enemy(session)))
    set_tick(session, 1)
    await frost.advance_world_ray_of_frost(db_session, session, combat=combat)
    await db_session.rollback()
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert world_tick(session) == 0
    assert frost.sources(enemy(session)) == saved
    assert get_turn_state(combat, 'target')['movement_max'] == 4
    set_tick(session, 1)
    await frost.advance_world_ray_of_frost(db_session, session, combat=combat)
    await db_session.commit()
    await db_session.refresh(session)
    assert frost.sources(enemy(session)) == []


async def test_unknown_saved_facts_are_not_adopted_and_invalid_handoff_is_atomic(
        db_session, spell_battle):
    session, caster, combat, *_ = spell_battle
    await hit(db_session, session, combat, caster.id)
    target = deepcopy(enemy(session))
    rows = _source_map(target)
    base = rows['ray_of_frost'][0]
    rows['ray_of_frost'] = []
    for index, clock in enumerate([
            {'version': 1},  # No original combat/turn identity.
            {**base['ray_frost_clock'], 'version': 2},
            {**base['ray_frost_clock'], 'mode': 'future'},
            {**base['ray_frost_clock'], 'mode': 'world'},
            {**base['ray_frost_clock'], 'mode': 'world', 'world_handoff_tick': 0,
             'world_expires_at_tick': True}]):
        rows['ray_of_frost'].append({**base, 'condition_instance_id': f'unknown-{index}',
            'ray_frost_clock': clock})
    _set_source_map(target, rows)
    session.game_state = {**session.game_state, 'enemies': [target]}
    set_tick(session, 20)
    before = deepcopy((session.game_state, combat.turn_states))
    with pytest.raises(ValueError):
        await frost.handoff_ray_of_frost_sources(db_session, session, combat, final_elapsed_rounds=True)
    assert await frost.handoff_ray_of_frost_sources(db_session, session, combat, final_elapsed_rounds=0) == []
    assert await frost.advance_world_ray_of_frost(db_session, session) == []
    assert before == (session.game_state, combat.turn_states)
