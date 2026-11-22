"""Ice Storm's saved area persists independently of creatures and base terrain."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from models import CombatState
from services.combat_movement_cost_service import build_movement_cost_breakdown, movement_blocked_cells


def service():
    from services import combat_ice_storm_terrain_service
    return combat_ice_storm_terrain_service


@pytest.fixture
def battle(sample_session):
    sample_session.game_state = {**sample_session.game_state,
        'location_graph': {'current_location_id': 'courtyard'}, 'current_plane': 'material'}
    combat = CombatState(id='ice-combat', session_id=sample_session.id,
        round_number=1, current_turn_index=0,
        turn_order=[{'character_id': 'original'}, {'character_id': 'second'}],
        entity_positions={'original': {'x': 1, 'y': 1}}, turn_states={},
        grid_data={'5_5': {'terrain': 'hazard', 'damage_dice': '1d4'}, '6_5': 'difficult', '7_5': 'wall'})
    return sample_session, combat


def apply(battle, *, caster='original', cells=('5_5', '6_5'), key='cast-one'):
    session, combat = battle
    return service().apply_ice_storm_terrain(session, combat,
        caster_id=caster, cells=list(cells), application_id=key)


def advance(battle, caster, phase):
    return service().advance_ice_storm_terrain_turn(*battle, caster_id=caster, phase=phase)


def cost(grid, start=None, end=None, **kwargs):
    return build_movement_cost_breakdown(grid, start or {'x': 4, 'y': 5},
        end or {'x': 6, 'y': 5}, **kwargs)


def test_existing_movement_cost_counts_overlay_without_overwriting_hazard_or_double_mud():
    grid = {'5_5': {'terrain': 'hazard', 'damage_dice': '1d4'}, '6_5': 'difficult', '7_5': 'wall',
        '_terrain_overlays': [{'effect': 'ice_storm', 'cells': ['5_5', '6_5', '7_5'],
            'min_z': 0, 'max_z': 40, 'expires_on': 'caster_turn_end'}]}
    before = deepcopy(grid)
    assert cost(grid)['movement_cost'] == 4
    assert cost(grid, ignore_difficult_terrain=True)['movement_cost'] == 2
    assert movement_blocked_cells(grid, {'x': 6, 'y': 5}, {'x': 7, 'y': 5})
    assert grid == before


@pytest.mark.parametrize('z,extra', [(0, 1), (40, 1), (45, 0)])
def test_known_height_uses_original_cylinder_bounds(z, extra):
    grid = {'_terrain_overlays': [{'effect': 'ice_storm', 'cells': ['5_5'], 'min_z': 0, 'max_z': 40}]}
    detail = cost(grid, {'x': 4, 'y': 5, 'z': z}, {'x': 5, 'y': 5})
    assert detail['difficult_terrain_extra'] == extra


def test_source_union_next_caster_end_and_base_terrain_survive_independently(battle):
    session, combat = battle
    apply(battle)
    advance(battle, 'original', 'end')
    assert cost(combat.grid_data)['movement_cost'] == 4
    combat.current_turn_index = 1
    apply(battle, caster='second', cells=('5_5', '8_5'), key='cast-two')
    combat.round_number, combat.current_turn_index = 2, 0
    advance(battle, 'original', 'start')
    assert cost(combat.grid_data)['movement_cost'] == 4
    advance(battle, 'original', 'end')
    assert service().project_ice_storm_terrain(session, combat)[0]['cells'] == ['5_5', '8_5']
    combat.current_turn_index = 1
    advance(battle, 'second', 'start'); advance(battle, 'second', 'end')
    assert not service().project_ice_storm_terrain(session, combat)
    assert cost(combat.grid_data)['movement_cost'] == 3
    assert combat.grid_data['5_5'] == {'terrain': 'hazard', 'damage_dice': '1d4'}
    assert combat.grid_data['7_5'] == 'wall'


def test_ready_cast_in_other_turn_expires_at_original_caster_next_end(battle):
    session, combat = battle
    combat.current_turn_index = 1
    apply(battle)
    advance(battle, 'second', 'end')
    combat.round_number, combat.current_turn_index = 2, 0
    advance(battle, 'original', 'start')
    assert service().project_ice_storm_terrain(session, combat)
    advance(battle, 'original', 'end')
    assert not service().project_ice_storm_terrain(session, combat)


def test_projection_is_read_only_and_replay_never_restarts_expired_application(battle):
    session, combat = battle
    result = apply(battle)
    before = deepcopy((session.game_state, combat.grid_data))
    combat.round_number = 2
    assert service().project_ice_storm_terrain(session, combat)
    assert (session.game_state, combat.grid_data) == before  # GET is not an end event.
    advance(battle, 'original', 'start'); advance(battle, 'original', 'end')
    ended = deepcopy((session.game_state, combat.grid_data))
    assert apply(battle) == result
    assert (session.game_state, combat.grid_data) == ended
    with pytest.raises(HTTPException) as caught:
        apply(battle, cells=('9_9',))
    assert caught.value.status_code == 409
    assert (session.game_state, combat.grid_data) == ended


@pytest.mark.parametrize('change', ['location', 'plane', 'combat', 'session'])
def test_projection_does_not_transfer_cells_to_another_world_space(battle, change):
    session, combat = battle
    apply(battle)
    if change == 'location':
        session.game_state['location_graph']['current_location_id'] = 'other-room'
    elif change == 'plane':
        session.game_state['current_plane'] = 'ethereal'
    elif change == 'combat':
        combat.id = 'another-encounter'
    else:
        combat.session_id = 'another-session'
    before = deepcopy((session.game_state, combat.grid_data))
    assert service().project_ice_storm_terrain(session, combat) == []
    assert (session.game_state, combat.grid_data) == before
    service().sync_ice_storm_terrain(session, combat)
    assert not combat.grid_data.get('_terrain_overlays')


def test_empty_ground_area_has_saved_idempotence_without_a_visible_fake_cell(battle):
    session, combat = battle
    first = apply(battle, cells=())
    before = deepcopy(session.game_state)
    assert apply(battle, cells=()) == first
    assert session.game_state == before
    assert not service().project_ice_storm_terrain(session, combat)
    with pytest.raises(HTTPException):
        apply(battle, cells=('5_5',))


def test_sync_preserves_other_overlay_and_public_projection_has_no_source_identity(battle):
    session, combat = battle
    other = {'effect': 'other_effect', 'cells': ['9_9'], 'label': 'Existing'}
    combat.grid_data['_terrain_overlays'] = [deepcopy(other)]
    apply(battle)
    assert combat.grid_data['_terrain_overlays'][0] == other
    assert service().project_ice_storm_terrain(session, combat) == [{
        'effect': 'ice_storm', 'cells': ['5_5', '6_5'], 'min_z': 0, 'max_z': 40,
        'expires_on': 'caster_turn_end'}]


@pytest.mark.parametrize('cells', [['20_5'], ['-1_0'], ['5.5_0'], [True]])
def test_invalid_cells_fail_before_saving_any_source(battle, cells):
    session, combat = battle
    before = deepcopy((session.game_state, combat.grid_data))
    with pytest.raises(HTTPException):
        apply(battle, cells=cells)
    assert (session.game_state, combat.grid_data) == before


def test_jump_approach_and_landing_share_overlay_without_charging_airborne_cells():
    from services.combat_jump_service import plan_long_jump
    actor = SimpleNamespace(id='jumper', ability_scores={'str': 20}, class_resources={},
        derived={'hp_max': 100}, char_class='Fighter', level=1, subclass=None)
    grid = {'_terrain_overlays': [{'effect': 'ice_storm',
        'cells': ['1_0', '2_0', '3_0', '4_0'], 'min_z': 0, 'max_z': 40}]}
    result = plan_long_jump(actor, 'running', {'x': 0, 'y': 0}, {'x': 4, 'y': 0}, grid, {})
    assert result['movement_cost'] == 6  # Four movement cells, two difficult approach cells.
    assert result['jump']['landing_difficult'] is True


async def test_source_grid_and_expiry_rollback_together(db_session, battle):
    session, combat = battle
    db_session.add(combat)
    await db_session.commit()
    before = deepcopy((session.game_state, combat.grid_data))
    with pytest.raises(RuntimeError):
        async with db_session.begin_nested():
            apply(battle)
            await db_session.flush()
            raise RuntimeError('before parent commit')
    await db_session.refresh(session); await db_session.refresh(combat)
    assert (session.game_state, combat.grid_data) == before
    apply(battle)
    await db_session.commit()
    await db_session.refresh(session); await db_session.refresh(combat)
    assert cost(combat.grid_data)['movement_cost'] == 4


@pytest.mark.parametrize('height,expected', [(40, 10), (45, 5)])
def test_reaction_step_uses_same_layer_and_preserves_original_height(battle, height, expected):
    from services.combat_reaction_movement_service import _step
    session, combat = battle
    apply(battle, cells=('5_5',))
    actor = {'id': 'mover', 'conditions': [], 'condition_durations': {}}
    positions = {'mover': {'x': 4, 'y': 5, 'z': height}}
    context = {'dragged': [], 'entities': {}, 'friends': set()}
    spent, after, _ = _step(session, combat, actor, context, positions,
        {'x': 5, 'y': 5}, final=True, crawling=False)
    assert spent == expected
    assert after['mover'] == {'x': 5, 'y': 5, 'z': height}


def test_ai_same_height_candidate_uses_overlay_and_does_not_lower_actor():
    from services.combat_grid_service import ai_move_toward
    from services.combat_ai_movement_service import choose_skirmisher_reposition
    grid = {'_terrain_overlays': [{'effect': 'ice_storm', 'cells': ['5_5', '6_5'], 'min_z': 0, 'max_z': 40}]}
    moved = ai_move_toward({'x': 4, 'y': 5, 'z': 45}, {'x': 8, 'y': 5}, 2, {}, 'enemy', grid)
    assert moved == {'x': 6, 'y': 5, 'z': 45, 'steps': 2}
    result = choose_skirmisher_reposition(actor={'id': 'enemy', 'tactical_role': 'skirmisher'},
        party=[{'id': 'hero', 'hp_current': 100}],
        positions={'enemy': {'x': 5, 'y': 2, 'z': 40}, 'hero': {'x': 5, 'y': 5}},
        turn_state={'movement_max': 6, 'movement_used': 0}, grid_data=grid)
    assert result['from']['z'] == 40 and result['z'] == 40


async def test_jump_landing_rechecks_layer_created_while_move_was_waiting(db_session, battle, sample_character, monkeypatch):
    from services import combat_jump_service as jump
    from unittest.mock import AsyncMock
    session, combat = battle
    combat.entity_positions = {str(sample_character.id): {'x': 5, 'y': 5}}
    jump_state = {'landing_difficult': False, 'landing': {'x': 5, 'y': 5}}
    apply(battle, cells=('5_5',))
    calls = []
    monkeypatch.setattr('services.combat_fear_service.fear_in_sight', AsyncMock(return_value=False))
    monkeypatch.setattr(jump, 'roll_skill_check', lambda *args: calls.append(args) or {'success': True})
    await jump.settle_jump_landing(db_session, session, combat, sample_character, jump_state)
    assert jump_state['landing_difficult'] is True
    assert len(calls) == 1 and calls[0][1:] == ('Acrobatics', 10)


def world_tick(session, value):
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    state = read_gameplay_state(session)
    state.world.clock.elapsed_minutes, state.world.clock.subminute_rounds = divmod(value, 10)
    write_gameplay_state(session, state)


@pytest.mark.parametrize('policy,elapsed,retained', [
    ('world_clock', 0, True), ('world_clock', 1, False),
    ('combat_end', 0, False), ('combat_end', 1, False)])
def test_explicit_candidate_handoff_uses_actual_final_elapsed(policy, elapsed, retained, battle):
    session, combat = battle
    world_tick(session, 7)
    original = apply(battle)
    service().handoff_ice_storm_terrain(session, combat, policy=policy, final_elapsed_rounds=elapsed)
    projected = service().project_ice_storm_terrain(session, combat)
    assert bool(projected) is retained
    if retained:
        assert projected[0]['expires_on'] == 'world_time'
        assert projected[0]['remaining_seconds'] == 6
    before = deepcopy((session.game_state, combat.grid_data))
    service().handoff_ice_storm_terrain(session, combat, policy=policy, final_elapsed_rounds=elapsed)
    assert (session.game_state, combat.grid_data) == before
    assert apply(battle) == original
    world_tick(session, 8)
    service().advance_world_ice_storm_terrain(session, combat=combat)
    assert not service().project_ice_storm_terrain(session, combat)


def test_world_deadline_survives_reentry_and_no_time_get_without_restarting_caster_clock(battle):
    session, combat = battle
    world_tick(session, 19)
    apply(battle)
    service().handoff_ice_storm_terrain(session, combat, policy='world_clock', final_elapsed_rounds=0)
    combat.id = 'next-combat'
    service().sync_ice_storm_terrain(session, combat)
    assert cost(combat.grid_data)['movement_cost'] == 4
    advance(battle, 'original', 'start'); advance(battle, 'original', 'end')
    assert service().project_ice_storm_terrain(session, combat)[0]['remaining_seconds'] == 6
    before = deepcopy((session.game_state, combat.grid_data))
    for _ in range(3):
        service().project_ice_storm_terrain(session, combat)
    assert (session.game_state, combat.grid_data) == before
    world_tick(session, 20)
    service().advance_world_ice_storm_terrain(session, combat=combat)
    assert cost(combat.grid_data)['movement_cost'] == 3


@pytest.mark.parametrize('policy', [None, '', 'guess'])
def test_world_policy_must_be_explicit_and_known_without_mutation(battle, policy):
    apply(battle)
    session, combat = battle
    before = deepcopy((session.game_state, combat.grid_data))
    with pytest.raises((ValueError, HTTPException)):
        service().handoff_ice_storm_terrain(session, combat, policy=policy, final_elapsed_rounds=0)
    assert (session.game_state, combat.grid_data) == before


def test_world_reentry_never_transfers_missing_location_or_changed_authored_layout(battle):
    session, combat = battle
    session.game_state['location_graph'] = {}
    apply(battle)
    service().handoff_ice_storm_terrain(session, combat, policy='world_clock', final_elapsed_rounds=0)
    combat.id = 'new-unknown-layout'
    assert service().project_ice_storm_terrain(session, combat) == []
    session.game_state['location_graph'] = {'current_location_id': 'courtyard'}
    combat.grid_data['_object_bindings'] = {'version': 1, 'location_id': 'courtyard', 'plane': 'material', 'layout_fingerprint': 'layout-original'}
    apply(battle, key='layout-cast')
    service().handoff_ice_storm_terrain(session, combat, policy='world_clock', final_elapsed_rounds=0)
    combat.id = 'new-authored-layout'
    combat.grid_data['_object_bindings']['layout_fingerprint'] = 'layout-other'
    assert service().project_ice_storm_terrain(session, combat) == []


def test_reaction_xy_occupancy_is_not_bypassed_by_preserved_height(battle):
    from services.combat_reaction_movement_service import _step
    session, combat = battle
    actor = {'id': 'mover', 'conditions': [], 'condition_durations': {}}
    positions = {'mover': {'x': 4, 'y': 5, 'z': 0}, 'other': {'x': 5, 'y': 5, 'z': 0}}
    context = {'dragged': [], 'entities': {}, 'friends': set()}
    with pytest.raises(HTTPException):
        _step(session, combat, actor, context, positions, {'x': 5, 'y': 5}, final=True, crawling=False)
