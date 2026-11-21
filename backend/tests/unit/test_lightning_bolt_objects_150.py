"""Lightning Bolt ignition keeps original object facts and distinct source receipts."""
from copy import deepcopy
import json
from pathlib import Path

import pytest
from fastapi import HTTPException

from schemas.object_combat import ObjectDamageApplication
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.unit.test_burning_hands_objects_147 import battle


def effects():
    from services.combat_lightning_bolt_object_service import (
        collect_lightning_bolt_objects, prepare_lightning_bolt_object_targets, apply_lightning_bolt_ignition,
    )
    return collect_lightning_bolt_objects, prepare_lightning_bolt_object_targets, apply_lightning_bolt_ignition


@pytest.mark.parametrize('magical,response', [(True, 'immune'), (False, 'resistant'), (None, 'normal')])
def test_lightning_bolt_ignition_uses_no_damage_roll_or_hp_event(monkeypatch, magical, response):
    collect, prepare, apply = effects()
    session, combat, _ = battle(magical=magical, fire_response=response, damage_threshold=100)
    from services import dnd_rules
    monkeypatch.setattr(dnd_rules, 'roll_dice', lambda *_: pytest.fail('Object ignition has no damage roll'))
    before = deepcopy(session.game_state)
    row, = collect(session, combat)
    snapshot, = prepare(session, combat, [row['id'], row['id']])
    assert session.game_state == before
    assert snapshot['kind'] == 'lightning_bolt_ignition'
    result = apply(session, combat, snapshot, application_id='lightning_bolt:crate')
    assert result['effect'] == 'ignition' and result['ignited'] and result['burning']
    assert result['hp_before'] == result['hp_current'] == result['hp_max'] == 18
    assert not {'damage', 'damage_type', 'save', 'attack', 'attack_roll'} & result.keys()
    saved = deepcopy(session.game_state)
    assert apply(session, combat, snapshot, application_id='lightning_bolt:crate') == result
    assert session.game_state == saved
    profile = read_gameplay_state(session).world.entities['crate'].object_combat
    assert profile.burning and profile.hp_current == 18 and len(profile.applications) == 1


@pytest.mark.parametrize('changes', [{'flammable': False}, {'worn_or_carried': True}, {'hp_current': 0}])
def test_lightning_bolt_only_collects_qualified_trusted_objects(changes):
    collect, prepare, _ = effects()
    session, combat, _ = battle(**changes)
    before = deepcopy(session.game_state)
    assert collect(session, combat) == []
    assert prepare(session, combat, ['crate']) == []
    assert session.game_state == before


def test_lightning_bolt_keeps_formed_eligibility_and_original_visibility():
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
    result = apply(session, combat, snapshot, application_id='formed-lightning_bolt')
    assert result['ignited'] and result['hp_before'] == result['hp_current'] == 11
    assert result['public_visible'] is False and result['_object_visibility']['scope'] == 'dm'
    assert prepare(session, combat, ['crate']) == []


def test_lightning_bolt_and_burning_hands_cannot_claim_each_others_original_receipt():
    from services.combat_burning_hands_object_service import (
        prepare_burning_hands_object_targets, apply_burning_hands_ignition,
    )
    _, prepare, apply = effects()
    session, combat, _ = battle()
    burning, = prepare_burning_hands_object_targets(session, combat, ['crate'])
    lightning_bolt, = prepare(session, combat, ['crate'])
    assert {**burning, 'kind': 'lightning_bolt_ignition'} == lightning_bolt
    original = apply_burning_hands_ignition(session, combat, burning, application_id='original-source')
    saved = deepcopy(session.game_state)
    for resolver, snapshot in ((apply, burning), (apply_burning_hands_ignition, lightning_bolt), (apply, lightning_bolt)):
        with pytest.raises(HTTPException) as error:
            resolver(session, combat, snapshot, application_id='original-source')
        assert error.value.status_code == 409
        assert session.game_state == saved
    assert apply_burning_hands_ignition(session, combat, burning, application_id='original-source') == original
    result = apply(session, combat, lightning_bolt, application_id='independent-lightning_bolt')
    assert result['burning'] and not result['ignited'] and result['hp_current'] == 18


def test_lightning_bolt_missing_binding_refuses_new_membership_but_replays_formed_event():
    collect, prepare, apply = effects()
    session, combat, _ = battle()
    snapshot, = prepare(session, combat, ['crate'])
    original = apply(session, combat, snapshot, application_id='original-event')
    combat.grid_data['_object_bindings']['geometry_revisions']['crate'] += 1
    before = deepcopy(session.game_state)
    with pytest.raises(HTTPException) as error:
        collect(session, combat)
    assert error.value.status_code == 400
    assert apply(session, combat, snapshot, application_id='original-event') == original
    assert session.game_state == before


def test_pre_extraction_burning_hands_snapshots_and_receipts_remain_exact():
    from services.combat_burning_hands_object_service import (
        prepare_burning_hands_object_targets, apply_burning_hands_ignition,
    )
    rows = json.loads((Path(__file__).parent/'fixtures/lightning_bolt_150_burning_hands_legacy.json').read_text(encoding='utf-8'))
    for row in rows:
        session, combat, _ = battle()
        if not row['omit_148_fields']:
            assert prepare_burning_hands_object_targets(session, combat, ['crate']) == [row['snapshot']]
        state = read_gameplay_state(session)
        profile = state.world.entities['crate'].object_combat
        profile.applications['original-burning-cast'] = ObjectDamageApplication.model_validate(row['application'], strict=True)
        profile.burning = False  # A later event extinguished it; replay must not undo that event.
        write_gameplay_state(session, state)
        before = deepcopy(session.game_state)
        assert apply_burning_hands_ignition(session, combat, row['snapshot'], application_id='original-burning-cast') == row['result']
        assert session.game_state == before
