"""Trusted scene objects: no inferred statistics, duplicate damage, or hidden targets."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from models import CombatState, Session
from schemas.authored_module import AuthoredContent
from schemas.gameplay import WorldPatch
from services.gameplay_domain import public_gameplay_state, read_gameplay_state
from services.world_state_service import apply_world_patch, initialize_module_world


def content(*, carried=False, threshold=0):
    return {
        'setting': 'Object test', 'plot_summary': 'An explicitly authored scene.',
        'scenes': [{'id': 'room', 'name': 'Room', 'description': 'A room', 'order': 0,
            'combat_start': {'party': [{'x': 1, 'y': 1}], 'enemies': {'guard': [{'x': 9, 'y': 1}]},
                'objects': {'crate': {'x': 5, 'y': 1}}}}],
        'monsters': [{'id': 'guard', 'name': 'Guard'}],
        'gameplay_world': {'entities': {
            'room': {'id': 'room', 'kind': 'location', 'name': 'Room'},
            'crate': {'id': 'crate', 'kind': 'object', 'name': 'Wooden crate', 'location_id': 'room',
                'object_combat': {'version': 1, 'material': 'wood', 'ac': 15,
                    'hp_max': 18, 'hp_current': 18, 'flammable': True,
                    'worn_or_carried': carried, 'damage_threshold': threshold}},
        }},
    }


def scene(**kwargs):
    raw = content(**kwargs)
    session = Session(id='session', game_state={'location_graph': {'current_location_id': 'room'}})
    initialize_module_world(session, raw, authored_physical=True)
    combat = CombatState(id='combat', session_id='session', grid_data={},
        entity_positions={'caster': {'x': 1, 'y': 1}, 'guard-actor': {'x': 9, 'y': 1}})
    caster = {'id': 'caster', 'class_resources': {}, 'conditions': []}
    module = SimpleNamespace(file_type='json', parsed_content={**raw,
        'authored_schema_version': 1, 'ruleset_id': 'dnd5e-2014'})
    return session, combat, caster, module


def bind(session, combat, module):
    from services.combat_object_service import bind_authored_combat_objects
    return bind_authored_combat_objects(session, combat, module, authored_positions=True)


def test_author_profile_and_position_validate_without_inferred_defaults():
    parsed = AuthoredContent.model_validate(content(), strict=True)
    assert parsed.gameplay_world.entities['crate'].object_combat.hp_current == 18
    assert parsed.scenes[0].combat_start.objects['crate'].x == 5


@pytest.mark.parametrize('bad', ['bool_ac', 'missing_material', 'missing_carried', 'over_max', 'npc',
                                  'runtime_burning', 'runtime_receipt', 'runtime_geometry', 'unknown_object', 'wrong_location'])
def test_author_rejects_untrusted_or_incomplete_object_facts(bad):
    raw = content()
    entity = raw['gameplay_world']['entities']['crate']
    profile = entity['object_combat']
    if bad == 'bool_ac': profile['ac'] = True
    if bad == 'missing_material': profile.pop('material')
    if bad == 'missing_carried': profile.pop('worn_or_carried')
    if bad == 'over_max': profile['hp_current'] = 19
    if bad == 'npc': entity['kind'] = 'npc'
    if bad == 'runtime_burning': profile['burning'] = True
    if bad == 'runtime_receipt': profile['applications'] = {'fake': {}}
    if bad == 'runtime_geometry': profile['geometry_revision'] = 1
    if bad == 'unknown_object': raw['scenes'][0]['combat_start']['objects']['unknown'] = {'x': 6, 'y': 1}
    if bad == 'wrong_location': entity['location_id'] = 'other'
    with pytest.raises(ValidationError):
        AuthoredContent.model_validate(raw, strict=True)


def test_narrative_cannot_create_erase_or_change_object_mechanics_and_public_hides_profile():
    session, combat, caster, module = scene()
    original = deepcopy(read_gameplay_state(session).world.entities['crate'].object_combat)
    with pytest.raises(ValidationError):
        WorldPatch.model_validate({'entities': [content()['gameplay_world']['entities']['crate']]})
    patch = WorldPatch.model_validate({'entities': [{'id': 'crate', 'name': 'Crate', 'kind': 'object',
        'object_combat': None, 'state': {'hp_current': 900, 'burning': False, 'ac': 1}}]})
    apply_world_patch(session, patch, source_action_id='narrative')
    assert read_gameplay_state(session).world.entities['crate'].object_combat == original
    assert 'object_combat' not in public_gameplay_state(session)['world']['entities']['crate']
    initialize_module_world(session, content(), authored_physical=False)
    assert read_gameplay_state(session).world.entities['crate'].object_combat is None


def test_only_exact_authored_combat_map_binds_without_resetting_saved_health():
    from services.combat_object_service import object_target, apply_fire_bolt_object_damage, prepare_fire_bolt_object
    session, combat, caster, module = scene()
    bind(session, combat, module)
    assert 'crate' not in combat.entity_positions
    assert combat.grid_data['_object_bindings']['positions']['crate'] == {'x': 5, 'y': 1}
    assert object_target(session, combat, caster, 'crate')['ac'] == 15
    plan = prepare_fire_bolt_object(session, combat, caster, 'crate')
    apply_fire_bolt_object_damage(session, combat, plan, damage=7, hit=True, hit_id='hit-1')
    replacement = CombatState(id='next-combat', session_id='session', grid_data={},
        entity_positions={'caster': {'x': 1, 'y': 1}})
    bind(session, replacement, module)
    assert object_target(session, replacement, caster, 'crate')['hp_current'] == 11
    assert read_gameplay_state(session).world.entities['crate'].object_combat.burning is True
    other = CombatState(id='random-combat', session_id='session', grid_data={}, entity_positions={})
    from services.combat_object_service import bind_authored_combat_objects
    bind_authored_combat_objects(session, other, module, authored_positions=False)
    assert 'crate' not in other.entity_positions


@pytest.mark.parametrize('damage,hit,carried,threshold,expected_damage,ignited', [
    (7, True, False, 0, 7, True), (0, True, False, 0, 0, True),
    (4, True, False, 5, 0, True), (7, True, True, 0, 7, False),
    (7, False, False, 0, 0, False),
])
def test_hit_damage_ignition_and_exact_idempotent_replay(damage, hit, carried, threshold, expected_damage, ignited):
    from services.combat_object_service import prepare_fire_bolt_object, apply_fire_bolt_object_damage
    session, combat, caster, module = scene(carried=carried, threshold=threshold)
    bind(session, combat, module)
    plan = prepare_fire_bolt_object(session, combat, caster, 'crate')
    result = apply_fire_bolt_object_damage(session, combat, plan, damage=damage, hit=hit, hit_id='original-hit')
    assert (result['damage'], result['hp_current'], result['ignited']) == (expected_damage, 18-expected_damage, ignited)
    frozen = deepcopy(session.game_state)
    assert apply_fire_bolt_object_damage(session, combat, plan, damage=damage, hit=hit, hit_id='original-hit') == result
    assert session.game_state == frozen
    with pytest.raises(HTTPException) as error:
        apply_fire_bolt_object_damage(session, combat, plan, damage=damage+1, hit=hit, hit_id='original-hit')
    assert error.value.status_code == 409


@pytest.mark.parametrize('invalid', ['hidden', 'wrong_scene', 'unknown_id', 'absent', 'other_plane', 'missing_position', 'wall'])
def test_object_selection_rejects_unavailable_identity_or_geometry(invalid):
    from services.combat_object_service import object_target
    from services.gameplay_domain import write_gameplay_state
    session, combat, caster, module = scene()
    bind(session, combat, module)
    state = read_gameplay_state(session)
    obj = state.world.entities['crate']
    key = 'crate'
    if invalid == 'hidden': obj.visibility.scope = 'dm'
    if invalid == 'wrong_scene': obj.location_id = 'elsewhere'
    if invalid == 'unknown_id': key = 'forged'
    if invalid == 'absent': obj.state['present'] = False
    if invalid == 'other_plane': obj.state['current_plane'] = 'ethereal'
    if invalid == 'missing_position': combat.grid_data['_object_bindings']['positions'].pop('crate')
    if invalid == 'wall': combat.grid_data['3_1'] = {'terrain': 'total_cover'}
    write_gameplay_state(session, state)
    with pytest.raises(HTTPException): object_target(session, combat, caster, key)


def test_hidden_objects_and_raw_mechanics_never_enter_public_object_rows():
    from services.combat_object_service import public_combat_objects
    from services.gameplay_domain import write_gameplay_state
    session, combat, caster, module = scene()
    bind(session, combat, module)
    rows = public_combat_objects(session, combat)
    assert rows == [{'id': 'crate', 'name': 'Wooden crate', 'target_kind': 'object',
        'hp_current': 18, 'hp_max': 18, 'burning': False, 'destroyed': False,
        'position': {'x': 5, 'y': 1}}]
    state = read_gameplay_state(session)
    state.world.entities['crate'].visibility.scope = 'dm'
    write_gameplay_state(session, state)
    assert public_combat_objects(session, combat) == []


@pytest.mark.parametrize('response,threshold,expected', [('immune', 0, 0), ('resistant', 4, 0), ('vulnerable', 8, 14)])
def test_explicit_fire_response_is_saved_and_hit_still_ignites(response, threshold, expected):
    from services.combat_object_service import prepare_fire_bolt_object, apply_fire_bolt_object_damage
    from services.gameplay_domain import write_gameplay_state
    session, combat, caster, module = scene(threshold=threshold)
    state = read_gameplay_state(session)
    state.world.entities['crate'].object_combat.fire_response = response
    write_gameplay_state(session, state)
    bind(session, combat, module)
    plan = prepare_fire_bolt_object(session, combat, caster, 'crate')
    state.world.entities['crate'].object_combat.fire_response = 'normal'
    write_gameplay_state(session, state)
    result = apply_fire_bolt_object_damage(session, combat, plan, damage=7, hit=True, hit_id='response-hit')
    assert result['damage'] == expected and result['ignited'] is True


def test_known_carrier_moves_object_without_leaking_identity_or_inferring_a_duplicate():
    from schemas.gameplay import WorldEntity
    from services.combat_object_service import object_target, public_combat_objects
    from services.gameplay_domain import write_gameplay_state
    session, combat, caster, module = scene(carried=True)
    state = read_gameplay_state(session)
    state.world.entities['guard'] = WorldEntity(id='guard', kind='npc', name='Guard', location_id='room')
    state.world.entities['crate'].object_combat.carrier_entity_id = 'guard'
    write_gameplay_state(session, state)
    actor = {'id': 'guard-actor', 'source_monster_id': 'guard', 'hp_current': 10, 'conditions': []}
    session.game_state = {**session.game_state, 'enemies': [actor]}
    bind(session, combat, module)
    assert object_target(session, combat, caster, 'crate')['position'] == {'x': 9, 'y': 1}
    combat.entity_positions = {**combat.entity_positions, 'guard-actor': {'x': 7, 'y': 2}}
    assert object_target(session, combat, caster, 'crate')['position'] == {'x': 7, 'y': 2}
    assert public_combat_objects(session, combat)[0]['position'] == {'x': 7, 'y': 2}
    session.game_state = {**session.game_state, 'enemies': [actor, {**actor, 'id': 'duplicate'}]}
    with pytest.raises(HTTPException): object_target(session, combat, caster, 'crate')
    assert public_combat_objects(session, combat) == []


def test_existing_vertical_distance_is_not_flattened_and_unseen_caster_can_attack():
    from services.combat_object_service import object_target
    session, combat, caster, module = scene()
    bind(session, combat, module)
    caster['conditions'] = ['blinded']
    combat.entity_positions['caster']['z'] = 120
    assert object_target(session, combat, caster, 'crate')['id'] == 'crate'
    combat.entity_positions['caster']['z'] = 125
    with pytest.raises(HTTPException, match='120'):
        object_target(session, combat, caster, 'crate')


def test_object_departure_and_return_do_not_restore_old_coordinates_or_reset_health():
    from services.combat_object_service import object_target, public_combat_objects
    session, combat, caster, module = scene()
    bind(session, combat, module)
    def patch(**values):
        apply_world_patch(session, WorldPatch.model_validate({'entities': [{
            'id': 'crate', 'kind': 'object', 'name': 'Renamed crate', **values}]}), source_action_id='move')
    patch(state={'description': 'A different description', 'present': True, 'departed': False})
    assert object_target(session, combat, caster, 'crate')['name'] == 'Renamed crate'
    assert read_gameplay_state(session).world.entities['crate'].object_combat.geometry_revision == 0
    patch(location_id='elsewhere')
    patch(location_id='room')
    with pytest.raises(HTTPException): object_target(session, combat, caster, 'crate')
    assert public_combat_objects(session, combat) == []
    profile = read_gameplay_state(session).world.entities['crate'].object_combat
    assert profile.geometry_revision == 2 and profile.hp_current == 18
    next_combat = CombatState(id='next', session_id='session', grid_data={}, entity_positions={'caster': {'x': 1, 'y': 1}})
    assert bind(session, next_combat, module) is False
    frozen = deepcopy(session.game_state)
    assert public_combat_objects(session, next_combat) == []
    assert session.game_state == frozen
