"""Use the same Thunderwave aim and persisted coordinates on any authored floor."""
from copy import deepcopy

import pytest
from fastapi import HTTPException

from models import CombatState
from services.combat_ai_area_targets import planned_area_targets
from services.combat_area_spell_service import require_area_plan
from services.combat_thunderwave_target_service import prepare_thunderwave_area, thunderwave_member
from tests.unit.test_thunderwave_area_148 import plan, thunderwave_spell
from tests.unit.test_thunderwave_objects_148 import AREA, battle, effects


@pytest.mark.parametrize('height', [None, 0.0, 20.5])
async def test_authoritative_area_translates_the_same_ruling_and_freezes_real_coordinates(height):
    session, _, _ = battle()
    caster = {'id': 'caster', 'hp_current': 100}
    foes = [{'id': key, 'hp_current': 10} for key in ('wall', 'outside', 'far', 'face', 'below')]
    altitude = {'z': height} if height is not None else {}
    positions = {
        'caster': {'x': 4, 'y': 5, **altitude},
        'wall': {'x': 6, 'y': 5, **altitude},
        'outside': {'x': 7, 'y': 4, **altitude},
        'far': {'x': 7, 'y': 8, **altitude},
        'face': {'x': 4, 'y': 6, **altitude},
        'below': {'x': 5, 'y': 6, 'z': 8},
    }
    combat = CombatState(id='high', session_id=session.id, entity_positions=deepcopy(positions),
        turn_order=[{'character_id': key} for key in ('face', 'far', 'caster', 'wall', 'outside', 'below')],
        grid_data={'5_5': 'wall'})
    result = await prepare_thunderwave_area(None, session=session, combat=combat,
        caster=caster, caster_id='caster', center='5_5', enemies=[caster, *foes],
        include_origin=True, face_offset_ft=7.5)
    assert result['center'] == positions['caster']
    assert result['creature_ids'] == ['face', 'far', 'caster']
    assert result['push_origins'] == {key: positions[key] for key in result['creature_ids']}
    assert result['direction'] == {'x': 1, 'y': 0} and result['face_offset_ft'] == 7.5
    assert require_area_plan({'area_plan': result}) == result
    assert combat.entity_positions == positions


def test_ai_planner_uses_the_same_high_floor_and_departure_face():
    caster = {'id': 'caster', 'hp_current': 30}
    hero = {'id': 'hero', 'hp_current': 30}
    ally = {'id': 'ally', 'hp_current': 30}
    positions = {
        'caster': {'x': 4, 'y': 5, 'z': 20}, 'hero': {'x': 7, 'y': 5, 'z': 20},
        'ally': {'x': 6, 'y': 5, 'z': 0},
    }
    spell = {**thunderwave_spell(), 'range': 3, 'desc': '15-foot cube'}
    assert planned_area_targets(spell, 'caster', 'hero', [hero], [caster, ally], positions, {}) == ['hero']
    assert planned_area_targets(spell, 'caster', 'hero', [hero], [caster, ally], positions, {'5_5': 'wall'}) == []
    positions['ally']['z'] = 20
    assert planned_area_targets(spell, 'caster', 'hero', [hero], [caster, ally], positions, {}) == []


def test_mixed_old_and_explicit_ground_positions_validate_without_rewriting_either():
    data = plan(center={'x': 4, 'y': 5, 'z': 0})
    assert require_area_plan({'area_plan': data}) == data
    assert thunderwave_member(data['center'], data['direction'], data['push_origins']['victim'])


@pytest.mark.parametrize('z', [False, None, '20', -1, float('nan'), 10001, 19.9])
def test_paid_area_rejects_untrusted_or_different_height_facts(z):
    data = plan(center={'x': 4, 'y': 5, 'z': 20}, push_origins={'victim': {'x': 5, 'y': 5, 'z': z}})
    with pytest.raises(HTTPException) as error:
        require_area_plan({'area_plan': data})
    assert error.value.status_code == 409


def test_whole_high_floor_object_keeps_fractional_height_in_route_and_reentry():
    from services.combat_area_push_service import plan_area_push
    from services.combat_object_service import bind_authored_combat_objects, public_combat_objects
    from services.combat_thunderwave_object_service import plan_thunderwave_object_push

    _, prepare, apply = effects()
    origin = {'x': 3, 'y': 3, 'z': 20.5}
    session, combat, module = battle(point=origin)
    assert prepare(session, combat, area_plan=AREA) == []
    same_floor = {**AREA, 'center': {'x': 1, 'y': 3, 'z': 20.5}}
    snapshot, = prepare(session, combat, area_plan=same_floor)
    assert snapshot['position'] == origin
    base = plan_area_push(combat, source_position=same_floor['center'], target_id='crate', target_origin=origin)
    route = plan_thunderwave_object_push(combat, snapshot, base)
    wrong = {**route, 'path': [{**origin, 'x': 4, 'z': 0}, {'x': 5, 'y': 3, 'z': 20.5}]}
    with pytest.raises(HTTPException) as error:
        apply(session, combat, snapshot, application_id='wrong-height', movement_plan=wrong)
    assert error.value.status_code == 409
    result = apply(session, combat, snapshot, application_id='original', movement_plan=route)
    assert result['to'] == {'x': 5, 'y': 3, 'z': 20.5}
    assert result['path'] == [{**origin, 'x': x} for x in (4, 5)]
    assert apply(session, combat, snapshot, application_id='original', movement_plan=route) == result
    replacement = CombatState(id='second-174', session_id=session.id, grid_data={}, entity_positions={})
    assert bind_authored_combat_objects(session, replacement, module, authored_positions=True)
    assert public_combat_objects(session, replacement)[0]['position'] == result['to']
