"""Trusted noncreature plants, unique health and saved Blight outcomes."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from models import CombatState, Session
from schemas.authored_module import AuthoredContent
from schemas.gameplay import WorldPatch
from services.gameplay_domain import public_gameplay_state, read_gameplay_state, write_gameplay_state
from services.world_state_service import apply_world_patch, initialize_module_world
from tests.unit.test_firebolt_object import content


def plant_content(*, magical=False, mixed=False):
    raw = content()
    entity = raw['gameplay_world']['entities']['crate']
    entity['name'] = 'Living shrub'
    entity['plant'] = {'magical': magical}
    if not mixed:
        entity.pop('object_combat')
    if magical:
        entity['plant'].update(con_save_bonus=3, necrotic_response='normal')
        if not mixed:
            entity['plant'].update(hp_current=100, hp_max=100)
    return raw


def scene(*, magical=False, mixed=False):
    from services.combat_blight_plant_service import bind_authored_combat_plants
    from services.combat_object_service import bind_authored_combat_objects
    raw = plant_content(magical=magical, mixed=mixed)
    AuthoredContent.model_validate(raw, strict=True)
    session = Session(id='session', game_state={'location_graph': {'current_location_id': 'room'}})
    initialize_module_world(session, raw, authored_physical=True)
    combat = CombatState(id='combat', session_id='session', grid_data={},
        entity_positions={'caster': {'x': 1, 'y': 1}})
    caster = {'id': 'caster', 'conditions': [], 'class_resources': {}}
    module = SimpleNamespace(file_type='json', parsed_content={**raw,
        'authored_schema_version': 1, 'ruleset_id': 'dnd5e-2014'})
    bind_authored_combat_objects(session, combat, module, authored_positions=True)
    assert bind_authored_combat_plants(session, combat, module, authored_positions=True)
    return session, combat, caster, module


def test_author_accepts_no_stats_nonmagical_plant_and_preserves_old_layout_shape():
    parsed = AuthoredContent.model_validate(plant_content(), strict=True)
    plant = parsed.gameplay_world.entities['crate']
    assert plant.plant.magical is False and plant.object_combat is None
    assert plant.plant.hp_current is None and plant.plant.con_save_bonus is None
    assert parsed.scenes[0].combat_start.model_dump() == AuthoredContent.model_validate(content()).scenes[0].combat_start.model_dump()


@pytest.mark.parametrize('invalid', ['npc', 'runtime_withered', 'runtime_revision', 'boolean_con', 'double_hp'])
def test_author_rejects_runtime_or_ambiguous_plant_facts(invalid):
    raw = plant_content(magical=True, mixed=invalid == 'double_hp')
    entity = raw['gameplay_world']['entities']['crate']
    if invalid == 'npc': entity['kind'] = 'npc'
    if invalid == 'runtime_withered': entity['plant']['withered'] = True
    if invalid == 'runtime_revision': entity['plant']['geometry_revision'] = 1
    if invalid == 'boolean_con': entity['plant']['con_save_bonus'] = True
    if invalid == 'double_hp': entity['plant'].update(hp_current=50, hp_max=50)
    with pytest.raises(ValidationError): AuthoredContent.model_validate(raw, strict=True)


def test_narrative_cannot_create_or_erase_plant_mechanics_and_public_get_is_read_only():
    from services.combat_blight_plant_service import public_combat_plants
    session, combat, _, _ = scene(magical=True)
    original = deepcopy(read_gameplay_state(session).world.entities['crate'].plant)
    with pytest.raises(ValidationError):
        WorldPatch.model_validate({'entities': [plant_content()['gameplay_world']['entities']['crate']]})
    apply_world_patch(session, WorldPatch.model_validate({'entities': [{
        'id': 'crate', 'kind': 'npc', 'name': 'Still a plant', 'plant': None,
        'state': {'hp_current': 900, 'withered': True}}]}), source_action_id='narrative')
    assert read_gameplay_state(session).world.entities['crate'].plant == original
    assert read_gameplay_state(session).world.entities['crate'].kind == 'object'
    saved = deepcopy(session.game_state)
    assert 'plant' not in public_gameplay_state(session)['world']['entities']['crate']
    rows = public_combat_plants(session, combat)
    assert rows[0]['target_kind'] == 'plant' and rows[0]['hp_current'] == 100
    assert not {'con_save_bonus', 'magical', 'necrotic_response', 'applications'} & rows[0].keys()
    assert session.game_state == saved
    initialize_module_world(session, plant_content(), authored_physical=False)
    assert read_gameplay_state(session).world.entities['crate'].plant is None


def test_nonmagical_wither_no_health_or_dice_exact_replay_and_reentry(monkeypatch):
    from services.combat_blight_plant_service import (apply_blight_plant, prepare_blight_plant,
        bind_authored_combat_plants, public_combat_plants)
    import services.dnd_rules as rules
    monkeypatch.setattr(rules, 'roll_dice', lambda *_a, **_k: pytest.fail('wither must not roll'))
    session, combat, caster, module = scene()
    snapshot = prepare_blight_plant(session, combat, caster, 'crate')
    assert snapshot['phase'] == 'wither'
    result = apply_blight_plant(session, combat, snapshot, application_id='original')
    assert result['effect'] == 'wither' and result['withered'] is True
    assert not {'damage', 'save', 'hp_current', 'attack_roll'} & result.keys()
    saved = deepcopy(session.game_state)
    assert apply_blight_plant(session, combat, snapshot, application_id='original') == result
    assert session.game_state == saved
    replacement = CombatState(id='next', session_id='session', grid_data={}, entity_positions={})
    bind_authored_combat_plants(session, replacement, module, authored_positions=True)
    assert public_combat_plants(session, replacement)[0]['withered'] is True
    assert session.game_state == saved


@pytest.mark.parametrize('success,response,threshold,expected', [
    (False, 'normal', 0, 64), (True, 'normal', 0, 32),
    (True, 'resistant', 0, 16), (False, 'immune', 0, 0),
    (False, 'vulnerable', 0, 128), (True, 'resistant', 20, 0)])
def test_magic_uses_original_response_and_saved_save_once(success, response, threshold, expected):
    from services.combat_blight_plant_service import apply_blight_plant, prepare_blight_plant
    session, combat, caster, _ = scene(magical=True)
    state = read_gameplay_state(session)
    state.world.entities['crate'].plant.necrotic_response = response
    state.world.entities['crate'].plant.damage_threshold = threshold
    write_gameplay_state(session, state)
    snapshot = prepare_blight_plant(session, combat, caster, 'crate')
    assert snapshot['phase'] == 'magical' and snapshot['con_save_bonus'] == 3
    state.world.entities['crate'].plant.necrotic_response = 'normal'
    state.world.entities['crate'].plant.con_save_bonus = 20
    write_gameplay_state(session, state)
    save = {'ability': 'con', 'success': success, 'rolls': [2, 18], 'roll': 2, 'modifier': 3, 'dc': 15}
    result = apply_blight_plant(session, combat, snapshot, application_id='magic', base_damage=64, save_result=save)
    assert result['damage'] == expected and result['hp_current'] == max(0, 100-expected)
    saved = deepcopy(session.game_state)
    assert apply_blight_plant(session, combat, snapshot, application_id='magic', base_damage=64, save_result=save) == result
    assert session.game_state == saved
    with pytest.raises(HTTPException):
        apply_blight_plant(session, combat, snapshot, application_id='magic', base_damage=72, save_result=save)


def test_mixed_object_plant_has_single_hp_owner_and_preserves_other_object_ledger():
    from services.combat_blight_plant_service import apply_blight_plant, prepare_blight_plant
    session, combat, caster, _ = scene(magical=True, mixed=True)
    snapshot = prepare_blight_plant(session, combat, caster, 'crate')
    assert snapshot['profile']['hp_owner'] == 'object'
    result = apply_blight_plant(session, combat, snapshot, application_id='magic', base_damage=64,
        save_result={'ability': 'con', 'success': True})
    entity = read_gameplay_state(session).world.entities['crate']
    assert result['hp_current'] == entity.object_combat.hp_current == 0
    assert entity.plant.hp_current is None and not entity.object_combat.applications
    assert not entity.object_combat.burning


@pytest.mark.parametrize('missing', ['magical', 'con_save_bonus', 'hp_current', 'necrotic_response'])
def test_unknown_selected_magic_facts_reject_without_defaults(missing):
    from services.combat_blight_plant_service import prepare_blight_plant
    session, combat, caster, _ = scene(magical=True)
    state = read_gameplay_state(session)
    setattr(state.world.entities['crate'].plant, missing, None)
    if missing == 'hp_current': state.world.entities['crate'].plant.hp_max = None
    write_gameplay_state(session, state)
    saved = deepcopy(session.game_state)
    with pytest.raises(HTTPException): prepare_blight_plant(session, combat, caster, 'crate')
    assert session.game_state == saved


@pytest.mark.parametrize('invalid', ['hidden', 'range', 'wall', 'darkness', 'plane', 'absent', 'binding', 'geometry'])
def test_selection_checks_real_visibility_presence_and_current_geometry(invalid):
    from services.combat_blight_plant_service import prepare_blight_plant
    session, combat, caster, _ = scene()
    state = read_gameplay_state(session)
    if invalid == 'hidden': state.world.entities['crate'].visibility.scope = 'dm'
    if invalid == 'range': combat.entity_positions['caster'] = {'x': 15, 'y': 1}
    if invalid == 'wall': combat.grid_data['3_1'] = {'terrain': 'wall'}
    if invalid == 'darkness': combat.grid_data['5_1'] = {'terrain': 'darkness'}
    if invalid == 'plane': state.world.entities['crate'].state['current_plane'] = 'ethereal'
    if invalid == 'absent': state.world.entities['crate'].state['present'] = False
    if invalid == 'binding': combat.grid_data.pop('_plant_bindings')
    if invalid == 'geometry': state.world.entities['crate'].plant.geometry_revision += 1
    write_gameplay_state(session, state)
    with pytest.raises(HTTPException): prepare_blight_plant(session, combat, caster, 'crate')


def test_world_location_roundtrip_does_not_restore_old_plant_binding():
    from services.combat_blight_plant_service import prepare_blight_plant, bind_authored_combat_plants
    session, combat, caster, module = scene()
    for location in ('elsewhere', 'room'):
        apply_world_patch(session, WorldPatch.model_validate({'entities': [{
            'id': 'crate', 'kind': 'object', 'name': 'Plant', 'location_id': location}]}), source_action_id=location)
    with pytest.raises(HTTPException): prepare_blight_plant(session, combat, caster, 'crate')
    assert bind_authored_combat_plants(session, combat, module, authored_positions=True) is False


def test_personal_plant_visibility_and_saved_fact_rejection_do_not_mutate():
    from services.combat_blight_plant_service import public_combat_plants, prepare_blight_plant, apply_blight_plant
    session, combat, caster, _ = scene(magical=True)
    state = read_gameplay_state(session)
    state.world.entities['crate'].visibility.scope = 'characters'
    state.world.entities['crate'].visibility.character_ids = ['caster']
    write_gameplay_state(session, state)
    assert public_combat_plants(session, combat) == []
    assert public_combat_plants(session, combat, viewer_character_id='other') == []
    assert public_combat_plants(session, combat, viewer_character_id='caster')[0]['id'] == 'crate'
    snapshot = prepare_blight_plant(session, combat, caster, 'crate')
    assert snapshot['public_visible'] is False
    saved = deepcopy(session.game_state)
    for key in ('profile', 'con_save_bonus', 'visibility', 'session_id'):
        invalid = deepcopy(snapshot)
        invalid.pop(key)
        with pytest.raises(HTTPException) as error:
            apply_blight_plant(session, combat, invalid, application_id='bad', base_damage=64,
                save_result={'ability': 'con', 'success': False})
        assert error.value.status_code == 409 and session.game_state == saved


def test_nonmagical_mixed_plant_wither_does_not_invent_physical_damage():
    from services.combat_blight_plant_service import apply_blight_plant, prepare_blight_plant
    session, combat, caster, _ = scene(mixed=True)
    snapshot = prepare_blight_plant(session, combat, caster, 'crate')
    before = deepcopy(read_gameplay_state(session).world.entities['crate'].object_combat)
    apply_blight_plant(session, combat, snapshot, application_id='wither')
    entity = read_gameplay_state(session).world.entities['crate']
    assert entity.plant.withered and entity.object_combat == before


def test_mixed_profiles_cannot_contradict_explicit_magical_fact():
    raw = plant_content(magical=True, mixed=True)
    raw['gameplay_world']['entities']['crate']['object_combat']['magical'] = False
    with pytest.raises(ValidationError): AuthoredContent.model_validate(raw, strict=True)


def test_known_altitude_range_boundary_is_checked_without_changing_ready_declaration():
    from services.combat_blight_plant_service import prepare_blight_plant
    session, combat, caster, _ = scene()
    combat.entity_positions['caster'] = {'x': 5, 'y': 1, 'z': 35}
    saved = deepcopy(session.game_state)
    with pytest.raises(HTTPException) as error:
        prepare_blight_plant(session, combat, caster, 'crate')
    assert error.value.status_code == 400 and session.game_state == saved
    assert prepare_blight_plant(session, combat, caster, 'crate', validate_range=False)['id'] == 'crate'
    combat.entity_positions['caster']['z'] = 30
    assert prepare_blight_plant(session, combat, caster, 'crate')['id'] == 'crate'
