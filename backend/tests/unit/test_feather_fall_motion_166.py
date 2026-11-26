from copy import deepcopy
from types import SimpleNamespace

import pytest

from models import Session
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.feather_fall_service import FeatherFallError


def scene(height=130):
    from schemas.physical_damage import PhysicalScene
    session = Session(id='world166', user_id='user', combat_active=False, current_scene='shaft',
        game_state={'location_graph': {'current_location_id': 'tower'}})
    state = read_gameplay_state(session)
    state.world.physical_scene = PhysicalScene(scene='shaft', location_id='tower', plane='material',
        positions={'caster': {'x': 1, 'y': 1, 'z': float(height)},
                   'falling': {'x': 2, 'y': 1, 'z': float(height)}}, grid_data={})
    write_gameplay_state(session, state)
    caster = SimpleNamespace(id='caster', name='Caster', conditions=[], class_resources={})
    target = SimpleNamespace(id='falling', name='Falling', conditions=['invisible'], class_resources={})
    return session, caster, target


async def tick(session, count=1):
    from services.long_casting_clock_service import advance_clock_interval
    for _ in range(count):
        await advance_clock_interval(None, session, 'unit166-clock')


def prepare(session, target):
    from services.feather_fall_motion_service import prepare_fall_targets
    return prepare_fall_targets(session, {'fall_id': 'fall166', 'landing_z_ft': 0}, [target])


@pytest.mark.parametrize('fault', ['duplicate', 'foreign', 'empty', 'range', 'wall', 'absent'])
def test_selection_uses_original_fall_and_current_geometry_before_payment(fault):
    from services.feather_fall_motion_service import validate_feather_fall_targets
    session, caster, target = scene()
    snapshot = prepare(session, target)
    ids = [target.id]
    if fault == 'duplicate': ids *= 2
    elif fault == 'foreign': ids = ['not-in-this-fall']
    elif fault == 'empty': ids = []
    elif fault in {'range', 'wall'}:
        state = read_gameplay_state(session)
        state.world.physical_scene.positions['caster'].x = 15 if fault == 'range' else 0
        if fault == 'wall': state.world.physical_scene.grid_data['1_1'] = 'wall'
        write_gameplay_state(session, state)
    elif fault == 'absent': target.class_resources = {'world_presence': {'status': 'departed'}}
    before = deepcopy(session.game_state)
    with pytest.raises(FeatherFallError):
        validate_feather_fall_targets(session, caster, snapshot, ids, target_entities=[target])
    assert session.game_state == before


@pytest.mark.parametrize('height,steps,landed', [(130, 3, True), (600, 10, True), (660, 10, False)])
async def test_real_world_ticks_descend_sixty_then_land_or_expire(height, steps, landed):
    from services.feather_fall_motion_service import (
        validate_feather_fall_targets, apply_feather_fall_motion, advance_feather_fall_motion,
        public_feather_fall_rows,
    )
    session, caster, target = scene(height)
    snapshot = prepare(session, target)
    rows = validate_feather_fall_targets(session, caster, snapshot, [target.id], target_entities=[target])
    result = apply_feather_fall_motion(session, 'cast166', caster.id, rows, snapshot=snapshot)
    assert result[0]['current_z'] == height and result[0]['protected']
    original = deepcopy(session.game_state)
    assert public_feather_fall_rows(session)[0]['remaining_feet'] == height
    assert session.game_state == original
    assert apply_feather_fall_motion(session, 'cast166', caster.id, rows, snapshot=snapshot) == result
    for step in range(1, steps + 1):
        await tick(session)
        advance_feather_fall_motion(session)
        view = public_feather_fall_rows(session)[0]
        assert view['current_z'] == max(0, height - 60 * step)
        before = deepcopy(session.game_state)
        advance_feather_fall_motion(session)
        assert session.game_state == before
    assert view['landed'] is landed and view['protected'] is False
    assert view['status'] == ('landed' if landed else 'needs_fall_resolution')
    await tick(session)
    advance_feather_fall_motion(session)
    assert public_feather_fall_rows(session)[0]['current_z'] == view['current_z']


async def test_changed_scene_does_not_move_or_reanchor_original_falling_target():
    from services.feather_fall_motion_service import (
        apply_feather_fall_motion, advance_feather_fall_motion, public_feather_fall_rows,
    )
    session, caster, target = scene()
    snapshot = prepare(session, target)
    apply_feather_fall_motion(session, 'cast166', caster.id, snapshot['targets'], snapshot=snapshot)
    session.current_scene = 'elsewhere'
    await tick(session)
    advance_feather_fall_motion(session)
    assert public_feather_fall_rows(session) == []
    assert read_gameplay_state(session).world.physical_scene.positions[target.id].z == 130


def test_text_only_fall_cannot_supply_authoritative_height():
    from services.feather_fall_motion_service import prepare_fall_targets
    session, _, target = scene()
    with pytest.raises(FeatherFallError):
        prepare_fall_targets(session, {'label': 'A deep falling pit'}, [target])


async def test_one_live_fall_cannot_be_redeclared_and_new_fall_has_one_public_row():
    from services.feather_fall_motion_service import apply_feather_fall_motion, advance_feather_fall_motion, public_feather_fall_rows
    session, caster, target = scene(20)
    snapshot = prepare(session, target)
    apply_feather_fall_motion(session, 'cast1', caster.id, snapshot['targets'], snapshot=snapshot)
    with pytest.raises(FeatherFallError, match='原坠落'):
        prepare(session, target)
    await tick(session)
    advance_feather_fall_motion(session)
    state = read_gameplay_state(session)
    state.world.physical_scene.positions[target.id].z = 20.0
    write_gameplay_state(session, state)
    next_fall = prepare(session, target)
    apply_feather_fall_motion(session, 'cast2', caster.id, next_fall['targets'], snapshot=next_fall)
    assert len(public_feather_fall_rows(session)) == 1
    assert public_feather_fall_rows(session)[0]['status'] == 'descending'


def test_shared_payment_uses_one_real_exploration_budget_for_all_targets():
    from services.feather_fall_service import resolve_feather_fall_reaction
    from services.exploration_counter_context import budget
    session, _, _ = scene()
    caster = SimpleNamespace(id='caster', name='Caster', char_class='Bard', hp_current=20,
        known_spells=['Feather Fall'], prepared_spells=[], spell_slots={'1st': 2},
        equipment={'gear': ['Small Feather']}, class_resources={}, conditions=[])
    event = {'is_fall': True, 'damage': 12}
    targets = [SimpleNamespace(id=f'target{i}', name=f'Target{i}') for i in range(5)]
    result = resolve_feather_fall_reaction(caster=caster, fall_event=event, targets=targets, session=session)
    assert len(result['target_ids']) == 5 and caster.spell_slots == {'1st': 1}
    assert budget(session).used == ['caster']
    before = deepcopy((session.game_state, caster.spell_slots))
    with pytest.raises(FeatherFallError, match='six-second'):
        resolve_feather_fall_reaction(caster=caster, fall_event=event, targets=targets[:1], session=session)
    assert (session.game_state, caster.spell_slots) == before


def test_duplicate_target_rejects_before_slot_or_material_payment():
    from services.feather_fall_service import resolve_feather_fall_reaction
    caster = SimpleNamespace(id='caster', name='Caster', char_class='Bard', hp_current=20,
        known_spells=['Feather Fall'], prepared_spells=[], spell_slots={'1st': 2},
        equipment={'gear': ['Small Feather']}, class_resources={}, conditions=[])
    before = deepcopy((caster.spell_slots, caster.equipment))
    with pytest.raises(FeatherFallError, match='distinct'):
        resolve_feather_fall_reaction(caster=caster, fall_event={'is_fall': True, 'damage': 12},
            targets=[{'id': 'same'}, {'id': 'same'}])
    assert (caster.spell_slots, caster.equipment) == before
