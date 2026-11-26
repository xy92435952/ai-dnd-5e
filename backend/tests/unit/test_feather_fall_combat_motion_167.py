from copy import deepcopy

import pytest

from models import CombatState
from services.feather_fall_service import FeatherFallError
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.unit.test_feather_fall_motion_166 import scene, prepare, tick


def active(height=130):
    from services.feather_fall_motion_service import apply_feather_fall_motion
    session, caster, target = scene(height)
    snapshot = prepare(session, target)
    apply_feather_fall_motion(session, 'cast167', caster.id, snapshot['targets'], snapshot=snapshot)
    return session, caster, target


def enter(session):
    from services.feather_fall_motion_service import prepare_feather_fall_combat, bind_feather_fall_combat
    prepared = prepare_feather_fall_combat(session, participant_ids=['caster', 'falling', 'enemy'],
        grid_data={}, positions={'caster': {'x': 2, 'y': 3}, 'falling': {'x': 2, 'y': 4},
            'enemy': {'x': 17, 'y': 8}})
    combat = CombatState(id='combat167', session_id=session.id, round_number=1,
        entity_positions=prepared['positions'], grid_data=prepared['grid_data'],
        turn_order=[{'character_id': identity} for identity in prepared['positions']])
    session.combat_active = True
    bind_feather_fall_combat(session, combat, prepared)
    state = read_gameplay_state(session)
    state.world.physical_scene = None
    write_gameplay_state(session, state)
    return combat


async def test_same_tick_entry_round_descent_exit_and_world_resume_keep_original_deadline():
    from services.feather_fall_motion_service import (
        KEY, advance_feather_fall_motion, handoff_feather_fall_motion, public_feather_fall_rows)
    session, _, _ = active()
    original = deepcopy(session.game_state[KEY]['casts'])
    combat = enter(session)
    assert combat.entity_positions['falling'] == {'x': 2, 'y': 1, 'z': 130.0}
    assert session.game_state[KEY]['casts'] == original
    before = deepcopy(session.game_state)
    assert public_feather_fall_rows(session, combat=combat)[0]['remaining_rounds'] == 10
    assert session.game_state == before
    await tick(session)
    before = deepcopy(session.game_state)
    # The exploration callback cannot steal or poison a combat-owned row.
    advance_feather_fall_motion(session)
    assert session.game_state == before
    combat.entity_positions = {**combat.entity_positions, 'falling': {'x': 3, 'y': 1, 'z': 130.0}}
    advance_feather_fall_motion(session, combat=combat)
    assert combat.entity_positions['falling']['z'] == 70
    before = deepcopy((session.game_state, combat.entity_positions))
    advance_feather_fall_motion(session, combat=combat)
    assert (session.game_state, combat.entity_positions) == before
    handoff_feather_fall_motion(session, combat)
    session.combat_active = False
    physical = read_gameplay_state(session).world.physical_scene
    assert physical.positions['falling'].model_dump() == {'x': 3, 'y': 1, 'z': 70.0}
    await tick(session)
    advance_feather_fall_motion(session)
    view = public_feather_fall_rows(session)[0]
    assert view['current_z'] == 10 and view['remaining_rounds'] == 8
    row = session.game_state[KEY]['casts']['cast167']['targets'][0]
    assert row['deadline_tick'] == 10 and row['origin']['x'] == 2
    before = deepcopy(session.game_state)
    handoff_feather_fall_motion(session, combat)
    assert session.game_state == before


@pytest.mark.parametrize('fault', ['wall', 'bounds', 'occupied', 'missing', 'terrain'])
def test_entry_rejects_incompatible_geometry_without_changing_saved_fall(fault):
    from services.feather_fall_motion_service import prepare_feather_fall_combat
    session, _, _ = active()
    state = read_gameplay_state(session)
    positions = {'caster': {'x': 2, 'y': 3}, 'falling': {'x': 2, 'y': 4}, 'enemy': {'x': 17, 'y': 8}}
    grid = {}
    if fault == 'wall': grid['2_1'] = 'wall'
    elif fault == 'bounds': state.world.physical_scene.positions['falling'].x = 21
    elif fault == 'occupied': positions['enemy'] = {'x': 2, 'y': 1}
    elif fault == 'missing': state.world.physical_scene.positions.pop('falling')
    elif fault == 'terrain':
        state.world.physical_scene.grid_data['4_4'] = 'wall'
        grid['4_4'] = 'difficult'
    write_gameplay_state(session, state)
    before = deepcopy((session.game_state, positions, grid))
    with pytest.raises(FeatherFallError):
        prepare_feather_fall_combat(session, participant_ids=list(positions), positions=positions, grid_data=grid)
    assert (session.game_state, positions, grid) == before


async def test_tenth_tick_lands_before_expiry_and_over_six_hundred_never_invents_damage():
    from services.feather_fall_motion_service import advance_feather_fall_motion, public_feather_fall_rows
    for height in (600, 660):
        session, _, _ = active(height)
        combat = enter(session)
        await tick(session, 10)
        advance_feather_fall_motion(session, combat=combat)
        row = public_feather_fall_rows(session, combat=combat)[0]
        assert row['current_z'] == height - 600
        assert row['protected'] is False
        assert row['status'] == ('landed' if height == 600 else 'needs_fall_resolution')
        assert row['landed'] is (height == 600)


async def test_foreign_combat_or_changed_height_cannot_move_original_target():
    from services.feather_fall_motion_service import advance_feather_fall_motion, public_feather_fall_rows
    session, _, _ = active()
    combat = enter(session)
    await tick(session)
    foreign = CombatState(id='other', session_id=session.id, entity_positions=deepcopy(combat.entity_positions))
    before = deepcopy(session.game_state)
    advance_feather_fall_motion(session, combat=foreign)
    assert session.game_state == before and foreign.entity_positions['falling']['z'] == 130
    combat.entity_positions = {**combat.entity_positions, 'falling': {'x': 2, 'y': 1, 'z': 999.0}}
    advance_feather_fall_motion(session, combat=combat)
    assert combat.entity_positions['falling']['z'] == 999
    assert public_feather_fall_rows(session, combat=combat)[0]['status'] == 'needs_fall_resolution'


def test_no_motion_keeps_old_saves_untouched():
    from services.feather_fall_motion_service import prepare_feather_fall_combat, handoff_feather_fall_motion
    session, _, _ = scene()
    before = deepcopy(session.game_state)
    assert prepare_feather_fall_combat(session, participant_ids=[], positions={}, grid_data={}) is None
    handoff_feather_fall_motion(session, CombatState(id='unused'))
    assert session.game_state == before


def test_exit_projects_mechanical_cells_without_mutating_original_combat_hazard():
    from services.feather_fall_motion_service import handoff_feather_fall_motion
    session, _, _ = active()
    combat = enter(session)
    combat.grid_data = {'width': 20, 'height': 12,
        '5_5': {'terrain': 'wall', 'private_authored_fact': 'kept only in combat'},
        '6_5': {'hazard': True, 'damage_dice': '2d6', 'damage_type': 'fire'}}
    original = deepcopy(combat.grid_data)
    handoff_feather_fall_motion(session, combat)
    physical = read_gameplay_state(session).world.physical_scene
    assert physical.grid_data == {'5_5': 'wall', '6_5': 'hazard'}
    assert physical.positions['falling'].z == 130
    assert combat.grid_data == original


def test_exit_with_unproven_position_drops_stale_coordinate_and_keeps_original_fall():
    from services.feather_fall_motion_service import KEY, handoff_feather_fall_motion
    session, _, _ = active()
    combat = enter(session)
    combat.entity_positions = {**combat.entity_positions, 'falling': {'x': 21, 'y': 1, 'z': 130.0}}
    handoff_feather_fall_motion(session, combat)
    assert 'falling' not in read_gameplay_state(session).world.physical_scene.positions
    ledger = session.game_state[KEY]
    assert 'combat_binding' not in ledger
    row = ledger['casts']['cast167']['targets'][0]
    assert row['status'] == 'needs_fall_resolution'
    assert row['current_z'] == 130 and row['deadline_tick'] == 10


def test_exit_after_scene_change_releases_owner_without_restoring_old_scene():
    from services.feather_fall_motion_service import KEY, handoff_feather_fall_motion
    session, _, _ = active()
    combat = enter(session)
    session.current_scene = 'new scene'
    handoff_feather_fall_motion(session, combat)
    assert read_gameplay_state(session).world.physical_scene is None
    assert 'combat_binding' not in session.game_state[KEY]
    assert session.game_state[KEY]['casts']['cast167']['targets'][0]['status'] == 'needs_fall_resolution'
