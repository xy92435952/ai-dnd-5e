from copy import deepcopy
import json

import pytest

from services.feather_fall_service import FeatherFallError
from services.feather_fall_motion_service import KEY
from tests.unit.test_combat_feather_fall_169 import battle, cast, prepared


def begin(session, combat, caster, target, snapshot):
    from services.combat_feather_fall_service import begin_combat_feather_fall

    return begin_combat_feather_fall(session, combat, caster, snapshot, [target.id],
        cast_id=snapshot['fall_id'], target_entities=[target])


def finish(session, combat, caster, target, snapshot, payment, *, countered=False):
    from services.combat_feather_fall_service import finish_combat_feather_fall

    return finish_combat_feather_fall(session, combat, caster, snapshot, [target.id],
        cast_id=snapshot['fall_id'], target_entities=[target], payment=payment, countered=countered)


def test_paid_battle_fall_survives_serialization_and_finishes_once_without_available_slot():
    session, combat, caster, target, event = battle()
    caster.spell_slots = {'1st': 0, '2nd': 1, '3rd': 2}
    snapshot = prepared(session, combat, event, target)
    start = deepcopy(combat.entity_positions)
    payment = begin(session, combat, caster, target, snapshot)
    assert payment['slot_level_number'] == 2 and payment['slot_level'] == '2nd'
    assert caster.spell_slots == {'1st': 0, '2nd': 0, '3rd': 2}
    assert combat.turn_states[caster.id]['reaction_used'] is True
    assert 'feather_fall' not in combat.turn_states[caster.id]
    assert not session.game_state[KEY]['casts'] and combat.entity_positions == start
    assert begin(session, combat, caster, target, snapshot) == payment
    with pytest.raises(FeatherFallError):
        cast(session, combat, caster, target, snapshot)
    assert not session.game_state[KEY]['casts']
    state = json.loads(json.dumps(session.game_state))
    session.game_state = state
    caster.known_spells = []
    caster.equipment = {}
    restored = finish(session, combat, caster, target, snapshot, json.loads(json.dumps(payment)))
    assert restored['feather_fall_descents'][0]['protected'] is True
    assert 'payment_id' not in restored
    assert caster.spell_slots == {'1st': 0, '2nd': 0, '3rd': 2}
    assert target.hp_current == 30 and combat.entity_positions == start
    before = deepcopy((session.game_state, combat.turn_states, caster.spell_slots))
    assert finish(session, combat, caster, target, snapshot, payment) == restored
    assert (session.game_state, combat.turn_states, caster.spell_slots) == before
    with pytest.raises(FeatherFallError):
        finish(session, combat, caster, target, snapshot, payment, countered=True)


def test_countered_battle_fall_keeps_fee_and_another_caster_can_protect_same_event():
    session, combat, caster, target, event = battle()
    target.char_class, target.level = 'Bard', 3
    target.known_spells, target.spell_slots = ['Feather Fall'], {'1st': 1}
    target.equipment = {'gear': ['Small Feather']}
    snapshot = prepared(session, combat, event, target)
    original = begin(session, combat, caster, target, snapshot)
    with pytest.raises(FeatherFallError):
        begin(session, combat, target, target, snapshot)
    failed = finish(session, combat, caster, target, snapshot, original, countered=True)
    assert failed['counterspelled'] is True and failed['feather_fall_descents'] == []
    assert 'payment_id' not in failed
    assert caster.spell_slots == {'1st': 1}
    assert combat.turn_states[caster.id]['reaction_used'] is True
    assert not session.game_state[KEY]['casts'] and target.hp_current == 30
    assert combat.entity_positions[target.id]['z'] == 20
    with pytest.raises(FeatherFallError):
        finish(session, combat, caster, target, snapshot, original)
    second = begin(session, combat, target, target, snapshot)
    assert second['payment_id'] != original['payment_id']
    saved = finish(session, combat, target, target, snapshot, second)
    assert target.spell_slots == {'1st': 0} and caster.spell_slots == {'1st': 1}
    assert list(session.game_state[KEY]['casts']) == [event['id']]
    assert session.game_state[KEY]['casts'][event['id']]['caster_id'] == target.id
    assert saved['feather_fall_descents'][0]['protected'] is True
    assert finish(session, combat, caster, target, snapshot, original, countered=True) == failed
    with pytest.raises(FeatherFallError):
        cast(session, combat, caster, target, snapshot)


@pytest.mark.parametrize('fault', ['payment_id', 'slot', 'caster', 'position', 'turn', 'unstaged'])
def test_paid_fall_rejects_missing_or_mismatching_original_evidence(fault):
    session, combat, caster, target, event = battle()
    snapshot = prepared(session, combat, event, target)
    payment = (begin(session, combat, caster, target, snapshot) if fault != 'unstaged'
        else {'payment_id': 'pretend-payment', 'slot_level': '1st', 'slot_level_number': 1})
    if fault == 'payment_id':
        payment['payment_id'] = 'different'
    elif fault == 'slot':
        payment['slot_level_number'] = 8
    elif fault == 'caster':
        caster = target
    elif fault == 'position':
        combat.entity_positions[target.id]['z'] -= 5
    elif fault == 'turn':
        combat.current_turn_index = 1
    before = deepcopy((session.game_state, combat.turn_states, combat.entity_positions, caster.spell_slots))
    with pytest.raises(FeatherFallError):
        finish(session, combat, caster, target, snapshot, payment)
    assert (session.game_state, combat.turn_states, combat.entity_positions, caster.spell_slots) == before


def test_closed_battle_cancels_pending_payment_without_refunding_or_registering_protection():
    from services.combat_feather_fall_service import (
        cancel_combat_feather_fall_payment, require_combat_feather_fall_payment,
    )

    session, combat, caster, target, event = battle()
    snapshot = prepared(session, combat, event, target)
    payment = begin(session, combat, caster, target, snapshot)
    session.combat_active = False
    combat.current_turn_index = 1
    combat.entity_positions = {}
    original = (session, combat, event['id'], caster.id, snapshot, [target.id], payment)
    cancel_combat_feather_fall_payment(*original)
    assert require_combat_feather_fall_payment(*original)['outcome'] == 'cancelled'
    before = deepcopy((session.game_state, combat.turn_states, caster.spell_slots))
    cancel_combat_feather_fall_payment(*original)
    assert (session.game_state, combat.turn_states, caster.spell_slots) == before
    assert caster.spell_slots == {'1st': 1} and combat.turn_states[caster.id]['reaction_used'] is True
    assert not session.game_state[KEY]['casts']


def test_legacy_completed_cast_replays_without_new_payment_record():
    session, combat, caster, target, event = battle()
    snapshot = prepared(session, combat, event, target)
    result = cast(session, combat, caster, target, snapshot)
    session.game_state[KEY].pop('combat_payments')
    before = deepcopy((session.game_state, combat.turn_states, caster.spell_slots))
    assert cast(session, combat, caster, target, snapshot) == result
    assert (session.game_state, combat.turn_states, caster.spell_slots) == before
