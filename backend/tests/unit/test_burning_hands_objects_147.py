"""Burning Hands ignites qualified objects without a creature/HP damage event."""
from copy import deepcopy

import pytest
from fastapi import HTTPException

from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.unit.test_firebolt_object import scene, bind


def effects():
    from services.combat_burning_hands_object_service import (
        collect_burning_hands_objects, prepare_burning_hands_object_targets,
        apply_burning_hands_ignition,
    )
    return collect_burning_hands_objects, prepare_burning_hands_object_targets, apply_burning_hands_ignition


def battle(**changes):
    session, combat, caster, module = scene()
    bind(session, combat, module)
    state = read_gameplay_state(session)
    profile = state.world.entities['crate'].object_combat
    for key, value in changes.items():
        setattr(profile, key, value)
    write_gameplay_state(session, state)
    return session, combat, caster


@pytest.mark.parametrize('magical,response', [(True, 'immune'), (False, 'resistant'), (None, 'normal')])
def test_ignites_magic_or_legacy_flammable_objects_without_hp_damage(magical, response):
    collect, prepare, apply = effects()
    session, combat, _ = battle(magical=magical, fire_response=response, damage_threshold=100)
    before = deepcopy(session.game_state)
    row, = collect(session, combat)
    snapshot, = prepare(session, combat, [row['id'], row['id']])
    assert session.game_state == before
    result = apply(session, combat, snapshot, application_id='burning-cast:crate')
    assert result['effect'] == 'ignition' and result['ignited'] and result['burning']
    assert result['hp_before'] == result['hp_current'] == result['hp_max'] == 18
    assert not {'damage', 'save', 'attack', 'attack_roll', 'damage_type'} & result.keys()
    profile = read_gameplay_state(session).world.entities['crate'].object_combat
    assert profile.hp_current == 18 and profile.burning
    saved = deepcopy(session.game_state)
    assert apply(session, combat, snapshot, application_id='burning-cast:crate') == result
    assert session.game_state == saved
    ledger = profile.applications['burning-cast:crate']
    assert ledger.hit is None and ledger.requested_damage == 0 and ledger.result.damage == 0


@pytest.mark.parametrize('changes', [{'flammable': False}, {'worn_or_carried': True}, {'hp_current': 0}])
def test_nonflammable_carried_and_destroyed_objects_are_not_ignition_targets(changes):
    collect, prepare, _ = effects()
    session, combat, _ = battle(**changes)
    before = deepcopy(session.game_state)
    assert collect(session, combat) == [] and prepare(session, combat, ['crate']) == []
    assert session.game_state == before


def test_original_formed_event_keeps_eligibility_and_visibility_but_not_changed_hp():
    _, prepare, apply = effects()
    session, combat, _ = battle()
    state = read_gameplay_state(session)
    state.world.entities['crate'].visibility.scope = 'dm'
    write_gameplay_state(session, state)
    snapshot, = prepare(session, combat, ['crate'])
    state = read_gameplay_state(session)
    entity = state.world.entities['crate']
    entity.object_combat.flammable = False
    entity.object_combat.worn_or_carried = True
    entity.object_combat.hp_current = 11
    entity.visibility.scope = 'party'
    write_gameplay_state(session, state)
    result = apply(session, combat, snapshot, application_id='original-formed')
    assert result['ignited'] and result['hp_current'] == result['hp_before'] == 11
    assert not result['public_visible'] and result['_object_visibility']['scope'] == 'dm'
    assert prepare(session, combat, ['crate']) == []


def test_already_burning_and_old_receipt_replay_never_reignite_later_extinguished_state():
    _, prepare, apply = effects()
    session, combat, _ = battle(burning=True)
    snapshot, = prepare(session, combat, ['crate'])
    result = apply(session, combat, snapshot, application_id='same-event')
    assert result['burning'] and not result['ignited']
    state = read_gameplay_state(session)
    state.world.entities['crate'].object_combat.burning = False
    write_gameplay_state(session, state)
    saved = deepcopy(session.game_state)
    assert apply(session, combat, snapshot, application_id='same-event') == result
    assert session.game_state == saved
    assert not read_gameplay_state(session).world.entities['crate'].object_combat.burning


def test_missing_binding_refuses_candidate_and_replay_cannot_change_original_identity():
    collect, prepare, apply = effects()
    session, combat, _ = battle()
    snapshot, = prepare(session, combat, ['crate'])
    result = apply(session, combat, snapshot, application_id='original')
    saved = deepcopy(session.game_state)
    for key, value in [('kind', 'shatter_object'), ('session_id', 'other'), ('name', 'different')]:
        wrong = {**snapshot, key: value}
        with pytest.raises(HTTPException) as error:
            apply(session, combat, wrong, application_id='original')
        assert error.value.status_code == 409
    assert session.game_state == saved
    combat.grid_data['_object_bindings']['geometry_revisions']['crate'] = 1
    with pytest.raises(HTTPException) as error:
        collect(session, combat)
    assert error.value.status_code == 400
    assert apply(session, combat, snapshot, application_id='original') == result


def test_ignition_cannot_claim_fire_bolt_damage_receipt_or_reverse():
    _, prepare, apply = effects()
    from services.combat_object_service import prepare_fire_bolt_object, apply_fire_bolt_object_damage
    session, combat, caster = battle()
    fire = prepare_fire_bolt_object(session, combat, caster, 'crate')
    apply_fire_bolt_object_damage(session, combat, fire, damage=0, hit=True, hit_id='fire-original')
    snapshot, = prepare(session, combat, ['crate'])
    with pytest.raises(HTTPException):
        apply(session, combat, snapshot, application_id='fire-original')
    apply(session, combat, snapshot, application_id='burning-original')
    with pytest.raises(HTTPException):
        apply_fire_bolt_object_damage(session, combat, fire, damage=0, hit=True, hit_id='burning-original')
    assert read_gameplay_state(session).world.entities['crate'].object_combat.hp_current == 18
