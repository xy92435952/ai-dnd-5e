from copy import deepcopy
from types import SimpleNamespace

import pytest

from services.combat_absorb_elements_service import (
    advance_absorb_elements, apply_absorb_elements_state, consume_absorb_rider, eligible_absorb_rider,
)
from services.combat_condition_duration_service import tick_character_conditions
from services.combat_damage_bonus_service import apply_absorb_elements_damage_rider
from services.combat_death_save_service import record_turn_start
from tests.absorb_elements_helpers import actor_turn, prime_absorb_rider


@pytest.fixture
def actor():
    return SimpleNamespace(id='actor', name='Knight', class_resources={}, conditions=[],
        condition_durations={}, derived={}, hp_current=20, char_class='Fighter', level=3,
        subclass='Eldritch Knight', death_saves={})


def hit(actor, combat, *, ranged=False, consume=True, crit=False):
    return apply_absorb_elements_damage_rider(attacker=actor, combat=combat, damage=10,
        extra_damage_notes=[], is_ranged=ranged, target_id='other', target_is_enemy=True,
        enemies=[{'id': 'other'}], apply_damage_with_resistance=lambda value, *_: value,
        roll_dice_func=lambda _: {'rolls': [4], 'total': 4}, consume=consume, is_crit=crit)


@pytest.mark.parametrize('own_turn', [False, True])
def test_waits_for_next_own_turn_then_expires_resistance_before_damage(actor, own_turn):
    combat = actor_turn()
    combat.current_turn_index = 0 if own_turn else 1
    apply_absorb_elements_state(actor, 'fire', 2, combat=combat)
    original = deepcopy(actor.class_resources)
    assert hit(actor, combat).damage == 10
    assert actor.class_resources == original
    if own_turn:
        record_turn_start(combat, actor)  # First snapshot must not activate a same-turn cast.
        advance_absorb_elements(actor, combat, phase='end')
        tick_character_conditions(actor)
        assert 'fire_resistance' in actor.conditions
    combat.current_turn_index = 0
    combat.round_number += 1
    record_turn_start(combat, actor)
    assert 'fire_resistance' not in actor.conditions
    assert eligible_absorb_rider(actor, combat)
    saved = deepcopy(actor.class_resources)
    record_turn_start(combat, actor)  # Reconnect is not another turn.
    assert actor.class_resources == saved
    assert hit(actor, combat).damage == 14
    assert hit(actor, combat).damage == 10


def test_ranged_hit_and_other_actors_turn_cannot_consume_eligible_rider(actor):
    combat = actor_turn()
    prime_absorb_rider(actor, combat)
    saved = deepcopy(actor.class_resources)
    assert hit(actor, combat, ranged=True).damage == 10
    combat.current_turn_index = 1
    assert hit(actor, combat).damage == 10
    assert actor.class_resources == saved
    combat.current_turn_index = 0
    assert hit(actor, combat, crit=True).damage == 18


def test_unspent_rider_ends_with_eligible_turn_even_when_delayed(actor):
    combat = actor_turn()
    prime_absorb_rider(actor, combat)
    advance_absorb_elements(actor, combat, phase='end')
    combat.turn_order.reverse()
    combat.current_turn_index = 1
    record_turn_start(combat, actor)
    assert hit(actor, combat).damage == 10
    assert 'absorb_elements' not in actor.class_resources


@pytest.mark.parametrize('existing', ['permanent', 'timed', 'concentration', 'none'])
def test_own_resistance_expiry_preserves_other_sources_and_their_clock(actor, existing):
    combat = actor_turn()
    if existing != 'none': actor.conditions = ['fire_resistance']
    if existing == 'timed': actor.condition_durations = {'fire_resistance': 3}
    if existing == 'concentration':
        from services.combat_concentration_effect_service import track_concentration_condition
        track_concentration_condition(actor, 'fire_resistance', caster_id='caster',
            spell_name='protection', condition_preexisting=False)
    apply_absorb_elements_state(actor, 'fire', 1, combat=combat)
    tick_character_conditions(actor)
    combat.round_number += 1
    record_turn_start(combat, actor)
    assert ('fire_resistance' in actor.conditions) == (existing != 'none')
    assert actor.condition_durations == ({'fire_resistance': 2} if existing == 'timed' else {})
    if existing == 'concentration':
        from services.combat_concentration_effect_service import clear_concentration_sources_from_target
        clear_concentration_sources_from_target(actor, caster_id='caster')
        assert 'fire_resistance' not in actor.conditions


def test_other_timed_source_can_expire_while_absorb_still_resists(actor):
    combat = actor_turn()
    actor.conditions, actor.condition_durations = ['fire_resistance'], {'fire_resistance': 1}
    apply_absorb_elements_state(actor, 'fire', 1, combat=combat)
    tick_character_conditions(actor)
    assert 'fire_resistance' in actor.conditions and actor.condition_durations == {}
    combat.round_number += 1
    record_turn_start(combat, actor)
    assert actor.conditions == []


def test_earlier_eligible_cast_survives_new_own_turn_cast_and_deferred_hit(actor):
    combat = actor_turn()
    prime_absorb_rider(actor, combat, 'cold', 2)
    saved_hit = deepcopy(eligible_absorb_rider(actor, combat))
    assert hit(actor, combat, consume=False).damage == 14
    apply_absorb_elements_state(actor, 'fire', 1, combat=combat)
    assert eligible_absorb_rider(actor, combat) == saved_hit
    consume_absorb_rider(actor, saved_hit)
    consume_absorb_rider(actor, saved_hit)
    assert actor.class_resources['absorb_elements']['damage_type'] == 'fire'
    assert hit(actor, combat).damage == 10
    advance_absorb_elements(actor, combat, phase='end')
    assert 'fire_resistance' in actor.conditions
    combat.round_number += 1
    record_turn_start(combat, actor)
    assert actor.conditions == [] and hit(actor, combat).damage == 14


@pytest.mark.parametrize('boundary', ['time', 'combat', 'missed_end'])
def test_no_rider_or_owned_resistance_leaks_past_lifecycle(actor, boundary):
    combat = actor_turn()
    apply_absorb_elements_state(actor, 'fire', 1, combat=combat)
    if boundary == 'time':
        tick_character_conditions(actor, elapsed_rounds=10)
    elif boundary == 'combat':
        combat.id = 'new-battle'
        record_turn_start(combat, actor)
    else:
        combat.round_number += 1
        record_turn_start(combat, actor)
        combat.round_number += 1
        record_turn_start(combat, actor)
    assert 'absorb_elements' not in actor.class_resources and actor.conditions == []


def test_untimed_legacy_record_cannot_grant_damage_or_remove_permanent_resistance(actor):
    combat = actor_turn()
    actor.class_resources = {'absorb_elements': {'damage_type': 'fire', 'damage_dice': '9d6'}}
    actor.conditions = ['fire_resistance']
    assert hit(actor, combat).damage == 10
    record_turn_start(combat, actor)
    assert 'absorb_elements' not in actor.class_resources
    assert actor.conditions == ['fire_resistance']


def test_strongest_eligible_cast_applies_once_with_no_stacking(actor):
    combat = actor_turn()
    apply_absorb_elements_state(actor, 'fire', 3, combat=combat)
    apply_absorb_elements_state(actor, 'cold', 1, combat=combat)
    combat.round_number += 1
    record_turn_start(combat, actor)
    assert eligible_absorb_rider(actor, combat)['slot_level'] == 3
    assert hit(actor, combat).damage == 14
    assert 'absorb_elements' not in actor.class_resources


def test_ai_companion_ends_unused_rider_without_losing_same_turn_new_cast(actor):
    from api.combat.ai_turn_utils import tick_ai_actor_conditions
    from models import Session
    combat = actor_turn()
    prime_absorb_rider(actor, combat, 'cold')
    apply_absorb_elements_state(actor, 'fire', 1, combat=combat)
    tick_ai_actor_conditions(session_id='session', session=Session(id='session'), combat=combat,
        actor_name=actor.name, is_enemy=False, enemy=None, character=actor)
    assert eligible_absorb_rider(actor, combat) is None
    assert actor.class_resources['absorb_elements']['damage_type'] == 'fire'
    assert 'prior_casts' not in actor.class_resources['absorb_elements']
    assert actor.conditions == ['fire_resistance']


def test_ending_concentration_does_not_end_independent_absorb_resistance(actor):
    from services.combat_concentration_effect_service import (
        track_concentration_condition, clear_concentration_sources_from_target,
    )
    combat = actor_turn()
    actor.conditions, actor.condition_durations = ['fire_resistance'], {'fire_resistance': 10}
    track_concentration_condition(actor, 'fire_resistance', caster_id='caster',
        spell_name='protection', condition_preexisting=False)
    apply_absorb_elements_state(actor, 'fire', 1, combat=combat)
    clear_concentration_sources_from_target(actor, caster_id='caster')
    assert actor.conditions == ['fire_resistance'] and actor.condition_durations == {}
    combat.round_number += 1
    record_turn_start(combat, actor)
    assert actor.conditions == []


def test_late_turn_start_record_expires_other_timer_without_deleting_same_turn_cast(actor):
    combat = actor_turn()
    actor.conditions = ['fire_resistance']
    actor.condition_durations = {'fire_resistance': {'duration': 1, 'expires_on': 'turn_start',
        'applied_turn_token': 'previous'}}
    apply_absorb_elements_state(actor, 'fire', 1, combat=combat)
    record_turn_start(combat, actor)
    assert actor.conditions == ['fire_resistance'] and actor.condition_durations == {}
    assert eligible_absorb_rider(actor, combat) is None
    combat.round_number += 1
    record_turn_start(combat, actor)
    assert actor.conditions == [] and eligible_absorb_rider(actor, combat)
