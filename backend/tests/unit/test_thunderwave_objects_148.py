"""Whole, unsecured authored objects move once without a creature damage event."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from models import CombatState, Session
from schemas.authored_module import AuthoredContent
from services.combat_object_service import bind_authored_combat_objects, public_combat_objects
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.world_state_service import initialize_module_world
from tests.unit.test_firebolt_object import content


def effects():
    from services.combat_thunderwave_object_service import (
        collect_thunderwave_objects, prepare_thunderwave_object_targets, apply_thunderwave_object_push,
    )
    return collect_thunderwave_objects, prepare_thunderwave_object_targets, apply_thunderwave_object_push


def battle(*, point=None, **facts):
    raw = content()
    raw['scenes'][0]['combat_start']['objects']['crate'] = point or {'x': 3, 'y': 3}
    raw['gameplay_world']['entities']['crate']['object_combat'].update({
        'secured': False, 'footprint': {'width_ft': 4.0, 'depth_ft': 4.0}, **facts})
    AuthoredContent.model_validate(raw, strict=True)
    session = Session(id='session', game_state={'location_graph': {'current_location_id': 'room'}})
    initialize_module_world(session, raw, authored_physical=True)
    combat = CombatState(id='combat', session_id='session', grid_data={},
        entity_positions={'caster': {'x': 1, 'y': 3}}, turn_states={})
    module = SimpleNamespace(file_type='json', parsed_content={**raw,
        'authored_schema_version': 1, 'ruleset_id': 'dnd5e-2014'})
    assert bind_authored_combat_objects(session, combat, module, authored_positions=True)
    return session, combat, module


AREA = {'kind': 'thunderwave', 'version': 3, 'center': {'x': 1, 'y': 3},
    'direction': {'x': 1, 'y': 0}, 'face_offset_ft': 0.0, 'include_origin': False}
MOVE = {'from': {'x': 3, 'y': 3}, 'to': {'x': 5, 'y': 3},
    'path': [{'x': 4, 'y': 3}, {'x': 5, 'y': 3}], 'requested_distance_ft': 10,
    'distance_ft': 10, 'blocked_by': None}


def test_whole_footprint_and_unknown_facts_only_matter_for_possible_area_objects():
    collect, prepare, _ = effects()
    session, combat, _ = battle()
    saved = deepcopy(session.game_state)
    assert collect(session, combat)[0]['footprint'] == {'width_ft': 4.0, 'depth_ft': 4.0}
    assert len(prepare(session, combat, area_plan=AREA)) == 1
    assert session.game_state == saved
    state = read_gameplay_state(session)
    profile = state.world.entities['crate'].object_combat
    profile.footprint = None
    write_gameplay_state(session, state)
    with pytest.raises(HTTPException) as error:
        prepare(session, combat, area_plan=AREA)
    assert error.value.status_code == 400 and '占地' in error.value.detail
    combat.grid_data['_object_bindings']['positions']['crate'] = {'x': 15, 'y': 9}
    assert prepare(session, combat, area_plan=AREA) == []
    combat.grid_data['_object_bindings']['positions']['crate'] = {'x': 3, 'y': 3}
    state = read_gameplay_state(session)
    state.world.entities['crate'].object_combat.secured = True
    write_gameplay_state(session, state)
    assert prepare(session, combat, area_plan=AREA) == []


def test_center_inside_is_not_whole_object_and_unknown_secured_is_not_loose():
    _, prepare, _ = effects()
    session, combat, _ = battle(point={'x': 4, 'y': 3})
    assert prepare(session, combat, area_plan=AREA) == []
    combat.grid_data['_object_bindings']['positions']['crate'] = {'x': 3, 'y': 3}
    state = read_gameplay_state(session)
    state.world.entities['crate'].object_combat.secured = None
    write_gameplay_state(session, state)
    with pytest.raises(HTTPException) as error:
        prepare(session, combat, area_plan=AREA)
    assert '固定' in error.value.detail


def test_displacement_persists_reentry_and_old_replay_cannot_rewind_later_position():
    _, prepare, apply = effects()
    session, combat, module = battle(magical=True, thunder_response='immune', damage_threshold=99)
    snapshot, = prepare(session, combat, area_plan=AREA)
    result = apply(session, combat, snapshot, application_id='original:crate', movement_plan=MOVE)
    assert result['effect'] == 'forced_movement' and result['distance_ft'] == 10
    assert result['from'] == MOVE['from'] and result['to'] == MOVE['to']
    assert not {'damage', 'save', 'attack', 'damage_type'} & result.keys()
    profile = read_gameplay_state(session).world.entities['crate'].object_combat
    assert profile.hp_current == 18 and not profile.burning and not profile.applications
    assert len(profile.movement_applications) == 1
    assert public_combat_objects(session, combat)[0]['position'] == MOVE['to']
    replacement = CombatState(id='second', session_id='session', grid_data={}, entity_positions={})
    assert bind_authored_combat_objects(session, replacement, module, authored_positions=True)
    assert public_combat_objects(session, replacement)[0]['position'] == MOVE['to']
    saved = deepcopy(session.game_state)
    assert apply(session, combat, snapshot, application_id='original:crate', movement_plan=MOVE) == result
    assert session.game_state == saved
    altered = deepcopy(MOVE)
    altered.update(to={'x': 4, 'y': 3}, path=[{'x': 4, 'y': 3}], distance_ft=5, blocked_by='occupied')
    with pytest.raises(HTTPException):
        apply(session, combat, snapshot, application_id='original:crate', movement_plan=altered)
    other_layout = deepcopy(module)
    other_layout.parsed_content['scenes'][0]['combat_start']['objects']['crate']['x'] = 9
    changed = CombatState(id='different-map', session_id='session', grid_data={}, entity_positions={})
    assert not bind_authored_combat_objects(session, changed, other_layout, authored_positions=True)
    assert public_combat_objects(session, changed) == []


def test_blocked_original_plan_records_zero_movement_without_hp_or_fake_damage():
    _, prepare, apply = effects()
    session, combat, _ = battle()
    snapshot, = prepare(session, combat, area_plan=AREA)
    plan = {**MOVE, 'to': MOVE['from'], 'path': [], 'distance_ft': 0, 'blocked_by': 'obstacle'}
    result = apply(session, combat, snapshot, application_id='wall-stop', movement_plan=plan)
    assert result['distance_ft'] == 0 and result['blocked_by'] == 'obstacle'
    assert public_combat_objects(session, combat)[0]['position'] == MOVE['from']
    assert read_gameplay_state(session).world.entities['crate'].object_combat.hp_current == 18
    with pytest.raises(HTTPException):
        apply(session, combat, snapshot, application_id='bad-path', movement_plan={**MOVE, 'path': [MOVE['to']]})


@pytest.mark.parametrize('key', ['battle_position', 'movement_applications'])
def test_author_cannot_supply_runtime_position_or_movement_receipt(key):
    _, prepare, apply = effects()
    session, combat, module = battle()
    snapshot, = prepare(session, combat, area_plan=AREA)
    apply(session, combat, snapshot, application_id='real', movement_plan=MOVE)
    raw = deepcopy(module.parsed_content)
    raw['gameplay_world']['entities']['crate']['object_combat'][key] = (
        read_gameplay_state(session).world.entities['crate'].object_combat.model_dump(mode='json')[key])
    with pytest.raises(ValidationError):
        AuthoredContent.model_validate(raw, strict=True)


def test_missing_old_facts_remain_unknown_and_get_does_not_migrate():
    raw = content()
    parsed = AuthoredContent.model_validate(raw, strict=True)
    profile = parsed.gameplay_world.entities['crate'].object_combat
    assert profile.secured is None and profile.footprint is None
    assert profile.battle_position is None and not profile.movement_applications


def test_whole_footprint_uses_positive_cell_intersection_and_every_wall_path():
    from services.combat_thunderwave_object_service import object_footprint_cells
    _, prepare, _ = effects()
    assert object_footprint_cells({'x': 3, 'y': 3}, {'width_ft': 5, 'depth_ft': 5}) == [{'x': 3, 'y': 3}]
    assert object_footprint_cells({'x': 0, 'y': 3}, {'width_ft': 6, 'depth_ft': 4}) is None
    session, combat, _ = battle(footprint={'width_ft': 4.0, 'depth_ft': 10.0})
    assert len(prepare(session, combat, area_plan=AREA)) == 1
    combat.grid_data['3_2'] = 'wall'
    assert prepare(session, combat, area_plan=AREA) == []
    combat.grid_data['3_2'] = 'half_cover'
    assert len(prepare(session, combat, area_plan=AREA)) == 1


def test_paid_staging_detaches_one_loose_world_object_before_its_carrier_moves():
    from schemas.gameplay import WorldEntity
    from services.combat_thunderwave_object_service import stage_thunderwave_object_push
    _, prepare, apply = effects()
    session, combat, _ = battle(worn_or_carried=True)
    state = read_gameplay_state(session)
    state.world.entities['guard'] = WorldEntity(id='guard', kind='npc', name='Guard', location_id='room')
    state.world.entities['crate'].object_combat.carrier_entity_id = 'guard'
    write_gameplay_state(session, state)
    session.game_state = {**session.game_state, 'enemies': [
        {'id': 'guard-actor', 'source_monster_id': 'guard', 'hp_current': 20, 'conditions': []}]}
    combat.entity_positions['guard-actor'] = {'x': 3, 'y': 3}
    snapshot, = prepare(session, combat, area_plan=AREA)
    original = read_gameplay_state(session).world.entities['crate'].object_combat
    assert original.carrier_entity_id == 'guard' and not original.movement_applications
    stage_thunderwave_object_push(session, combat, snapshot, application_id='paid')
    combat.entity_positions['guard-actor'] = {'x': 5, 'y': 3}
    assert public_combat_objects(session, combat)[0]['position'] == MOVE['from']
    result = apply(session, combat, snapshot, application_id='paid', movement_plan=MOVE)
    assert result['to'] == MOVE['to']  # Not x7 after first following the carrier.
    profile = read_gameplay_state(session).world.entities['crate'].object_combat
    assert profile.carrier_entity_id is None and not profile.worn_or_carried
    assert profile.hp_current == 18 and set(read_gameplay_state(session).world.entities) == {'room', 'crate', 'guard'}
    before = deepcopy(session.game_state)
    stage_thunderwave_object_push(session, combat, snapshot, application_id='paid')
    assert session.game_state == before and public_combat_objects(session, combat)[0]['position'] == MOVE['to']


def test_changed_position_after_staging_finishes_cancelled_without_rewinding():
    from services.combat_thunderwave_object_service import stage_thunderwave_object_push
    _, prepare, apply = effects()
    session, combat, _ = battle()
    snapshot, = prepare(session, combat, area_plan=AREA)
    stage_thunderwave_object_push(session, combat, snapshot, application_id='paid')
    combat.grid_data['_object_bindings']['positions']['crate'] = {'x': 7, 'y': 3}
    result = apply(session, combat, snapshot, application_id='paid', movement_plan=MOVE)
    assert result['status'] == 'cancelled' and result['to'] is None and result['distance_ft'] == 0
    assert public_combat_objects(session, combat)[0]['position'] == {'x': 7, 'y': 3}
    saved = deepcopy(session.game_state)
    assert apply(session, combat, snapshot, application_id='paid', movement_plan=MOVE) == result
    assert session.game_state == saved


def test_large_object_cannot_follow_a_clear_anchor_through_walls_or_occupied_cells():
    from services.combat_thunderwave_object_service import plan_thunderwave_object_push
    _, prepare, _ = effects()
    session, combat, _ = battle(footprint={'width_ft': 4.0, 'depth_ft': 10.0})
    snapshot, = prepare(session, combat, area_plan=AREA)
    combat.grid_data['4_2'] = 'wall'
    result = plan_thunderwave_object_push(combat, snapshot, MOVE)
    assert result['path'] == [] and result['blocked_by'] == 'obstacle'
    combat.grid_data.pop('4_2')
    combat.entity_positions['bystander'] = {'x': 5, 'y': 2}
    result = plan_thunderwave_object_push(combat, snapshot, MOVE)
    assert result['path'] == [{'x': 4, 'y': 3}] and result['blocked_by'] == 'occupied'
    combat.entity_positions.pop('bystander')
    combat.grid_data['_object_bindings']['positions']['paper'] = {'x': 4, 'y': 3}
    assert plan_thunderwave_object_push(combat, snapshot, MOVE)['path'] == MOVE['path']
