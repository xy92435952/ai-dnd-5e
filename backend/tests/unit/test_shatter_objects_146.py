"""Explicit Shatter object qualifications, original snapshots, and legacy fire."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from models import CombatState, Session
from schemas.authored_module import AuthoredContent
from schemas.gameplay import WorldPatch
from services.combat_area_object_service import (
    collect_bound_area_objects, prepare_shatter_object_targets, apply_shatter_object_damage,
)
from services.combat_object_service import (
    bind_authored_combat_objects, prepare_fire_bolt_object, apply_fire_bolt_object_damage,
)
from services.combat_shatter_material_service import shatter_inorganic_body
from services.game_combat_setup_service import build_enemy_from_module
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.world_state_service import initialize_module_world, apply_world_patch
from tests.unit.test_firebolt_object import content


def battle(*, magical=False, response='normal', carried=False, threshold=0, visibility='party'):
    raw = content(carried=carried, threshold=threshold)
    obj = raw['gameplay_world']['entities']['crate']
    obj['object_combat'].update(magical=magical, thunder_response=response)
    obj['visibility'] = {'scope': visibility}
    AuthoredContent.model_validate(raw, strict=True)
    session = Session(id='area-session', game_state={'location_graph': {'current_location_id': 'room'}})
    initialize_module_world(session, raw, authored_physical=True)
    combat = CombatState(id='area-combat', session_id=session.id, grid_data={},
        entity_positions={'caster': {'x': 1, 'y': 1}})
    module = SimpleNamespace(file_type='json', parsed_content={**raw,
        'authored_schema_version': 1, 'ruleset_id': 'dnd5e-2014'})
    bind_authored_combat_objects(session, combat, module, authored_positions=True)
    return session, combat, raw


@pytest.mark.parametrize('response,threshold,damage', [
    ('normal', 0, 7), ('resistant', 0, 3), ('immune', 0, 0), ('vulnerable', 0, 14),
    ('resistant', 4, 0), ('normal', 7, 7)])
def test_thunder_uses_original_response_and_threshold_once_without_ignition(response, threshold, damage):
    session, combat, _ = battle(response=response, threshold=threshold)
    snapshot, = prepare_shatter_object_targets(session, combat, ['crate'])
    state = read_gameplay_state(session)
    state.world.entities['crate'].object_combat.thunder_response = 'immune'
    state.world.entities['crate'].object_combat.damage_threshold = 100
    state.world.entities['crate'].object_combat.fire_response = 'immune'
    write_gameplay_state(session, state)
    result = apply_shatter_object_damage(session, combat, snapshot, damage=7, application_id='area-1')
    assert result['damage'] == damage and result['hp_current'] == 18 - damage
    assert result['damage_type'] == 'thunder' and not result['ignited'] and not result['burning']
    saved = deepcopy(session.game_state)
    assert apply_shatter_object_damage(session, combat, snapshot, damage=7, application_id='area-1') == result
    assert session.game_state == saved
    ledger = read_gameplay_state(session).world.entities['crate'].object_combat.applications['area-1']
    assert ledger.hit is None and ledger.damage_type == 'thunder' and ledger.requested_damage == 7
    with pytest.raises(HTTPException) as error:
        apply_shatter_object_damage(session, combat, snapshot, damage=8, application_id='area-1')
    assert error.value.status_code == 409


@pytest.mark.parametrize('magical,carried,response', [(True, False, None), (None, True, None), (False, True, 'normal')])
def test_known_exclusions_need_no_save_or_response(magical, carried, response):
    session, combat, _ = battle(magical=magical, carried=carried, response=response)
    before = deepcopy(session.game_state)
    assert prepare_shatter_object_targets(session, combat, ['crate']) == []
    assert session.game_state == before


@pytest.mark.parametrize('magical,response', [(None, 'normal'), (False, None)])
def test_unknown_eligibility_rejects_without_guessing_or_mutating(magical, response):
    session, combat, _ = battle(magical=magical, response=response)
    before = deepcopy(session.game_state)
    with pytest.raises(HTTPException) as error:
        prepare_shatter_object_targets(session, combat, ['crate'])
    assert error.value.status_code == 400 and session.game_state == before


def test_hidden_object_is_authoritatively_affected_but_not_publicly_publishable():
    session, combat, _ = battle(visibility='dm')
    row, = collect_bound_area_objects(session, combat)
    assert row['id'] == 'crate' and row['position'] == {'x': 5, 'y': 1}
    assert not row['public_visible']
    snapshot, = prepare_shatter_object_targets(session, combat, ['crate'])
    result = apply_shatter_object_damage(session, combat, snapshot, damage=7, application_id='hidden-area')
    assert result['hp_current'] == 11 and not result['public_visible']
    assert result['_object_visibility']['scope'] == 'dm'


def test_formed_event_keeps_original_target_after_departure_but_new_plan_is_rejected():
    session, combat, _ = battle()
    snapshot, = prepare_shatter_object_targets(session, combat, ['crate'])
    apply_world_patch(session, WorldPatch.model_validate({'entities': [
        {'id': 'crate', 'kind': 'object', 'name': 'Crate', 'state': {'departed': True}}]}), source_action_id='leave')
    state = read_gameplay_state(session)
    state.world.entities['crate'].object_combat.magical = True
    state.world.entities['crate'].object_combat.worn_or_carried = True
    write_gameplay_state(session, state)
    result = apply_shatter_object_damage(session, combat, snapshot, damage=3, application_id='before-departure')
    assert result['damage'] == 3 and result['hp_current'] == 15
    saved = deepcopy(session.game_state)
    assert collect_bound_area_objects(session, combat) == []
    assert apply_shatter_object_damage(session, combat, snapshot, damage=3, application_id='before-departure') == result
    with pytest.raises(HTTPException):
        prepare_shatter_object_targets(session, combat, ['crate'])
    changed = deepcopy(snapshot)
    changed['visibility']['scope'] = 'dm'
    with pytest.raises(HTTPException):
        apply_shatter_object_damage(session, combat, changed, damage=3, application_id='before-departure')
    assert session.game_state == saved


def test_old_fire_records_keep_defaults_and_cannot_claim_a_thunder_receipt():
    session, combat, _ = battle()
    state = read_gameplay_state(session)
    profile = state.world.entities['crate'].object_combat
    profile.magical = profile.thunder_response = None
    write_gameplay_state(session, state)
    fire = prepare_fire_bolt_object(session, combat, {'id': 'caster'}, 'crate')
    result = apply_fire_bolt_object_damage(session, combat, fire, damage=2, hit=True, hit_id='old-fire')
    assert result['damage_type'] == 'fire' and result['ignited'] and result['hp_current'] == 16
    old = read_gameplay_state(session)
    old.world.entities['crate'].object_combat.magical = False
    old.world.entities['crate'].object_combat.thunder_response = 'normal'
    write_gameplay_state(session, old)
    snapshot, = prepare_shatter_object_targets(session, combat, ['crate'])
    with pytest.raises(HTTPException):
        apply_shatter_object_damage(session, combat, snapshot, damage=2, application_id='old-fire')
    thunder = apply_shatter_object_damage(session, combat, snapshot, damage=2, application_id='new-thunder')
    assert thunder['burning'] and not thunder['ignited'] and thunder['hp_current'] == 14


@pytest.mark.parametrize('field,value', [('magical', 'false'), ('magical', 0), ('thunder_response', 'wood'), ('inorganic_body', 'true')])
def test_author_rejects_coerced_or_inferred_facts(field, value):
    raw = content()
    if field == 'inorganic_body':
        raw['monsters'][0][field] = value
    else:
        raw['gameplay_world']['entities']['crate']['object_combat'][field] = value
    with pytest.raises(ValidationError):
        AuthoredContent.model_validate(raw, strict=True)


def test_body_fact_only_enters_author_spawn_and_never_comes_from_name_or_type():
    monster = {'id': 'stone', 'name': 'Stone Construct', 'type': 'construct', 'inorganic_body': True}
    assert not shatter_inorganic_body(build_enemy_from_module(monster))
    assert shatter_inorganic_body(build_enemy_from_module(monster, authored_physical=True))
    for value in (False, None):
        actor = build_enemy_from_module({**monster, 'inorganic_body': value}, authored_physical=True)
        assert not shatter_inorganic_body(actor)
    assert not shatter_inorganic_body({'name': 'Stone Construct', 'type': 'construct'})
    assert not shatter_inorganic_body({'inorganic_body': 1})
