"""Ownership is frozen before attack choices; completed hits keep original dice."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from services.combat_damage_bonus_service import apply_sustained_damage_effects
from services.combat_sustained_source_service import capture_sustained_damage_context_from_target
from tests.sustained_damage_helpers import owned_mark_context, track_mark


MARKS = [('Hex', 'hexed'), ("Hunter's Mark", 'hunters_marked')]


def roll_rider(context, *, actor_id='hero-1', target_id='enemy-1', concentration='Hex', conditions=None):
    rolls = []

    def dice(expression):
        rolls.append(expression)
        return {'total': 3, 'rolls': [3]}

    result = apply_sustained_damage_effects(damage=5, extra_damage_notes=[], attacker_id=actor_id,
        attacker_concentration=concentration, target_conditions=conditions or ['hexed'],
        target_id=target_id, target_is_enemy=True, enemies=[], weapon_damage_type='piercing',
        apply_damage_with_resistance=lambda amount, *_: amount,
        sustained_context=context, roll_dice_func=dice)
    return result, rolls


@pytest.mark.parametrize('spell,condition', MARKS)
def test_two_owners_keep_their_own_mark_and_third_attacker_cannot_borrow(spell, condition):
    target = {'id': 'enemy-1', 'conditions': [condition]}
    track_mark(target, 'first', spell)
    track_mark(target, 'second', spell)
    before = deepcopy(target)
    results = []
    for actor_id in ('first', 'second', 'third'):
        actor = SimpleNamespace(id=actor_id, concentration=spell, class_resources={})
        context = capture_sustained_damage_context_from_target(
            attacker=actor, attacker_id=actor_id, target=target, target_id=target['id'])
        result, rolls = roll_rider(context, actor_id=actor_id, concentration=spell, conditions=[condition])
        results.append((result.damage, rolls))
    assert results == [(8, ['1d6']), (8, ['1d6']), (5, [])]
    assert target == before


@pytest.mark.parametrize('spell,condition', MARKS)
@pytest.mark.parametrize('original_owner', [True, False])
async def test_direct_attack_choice_keeps_original_owner_and_concentration(monkeypatch, spell, condition, original_owner):
    from services.combat_direct_attack_service import prepare_direct_attack
    from tests.unit.test_combat_direct_attack_service import (
        FakeDb, FakeCombat, FakeCombatService, javelin_fighter, save_turn_state,
    )
    actor = javelin_fighter()
    actor.concentration, actor.class_resources = spell, {}
    target = {'id': 'goblin-1', 'name': 'Target', 'hp_current': 20, 'derived': {'ac': 15},
        'conditions': [condition]}
    track_mark(target, actor.id if original_owner else 'another-caster', spell)
    rolls = []

    def dice(expression):
        rolls.append(expression)
        return {'total': 3, 'rolls': [3]}

    monkeypatch.setattr('services.combat_damage_bonus_service.roll_dice', dice)

    async def choice_boundary(context, _result):
        assert context['_sustained_damage_context']['marks'][condition]['owned'] is original_owner
        # Simulate live changes while a precision/hit/GWF decision owns the saved context.
        actor.concentration = None if original_owner else spell
        target['condition_sources'] = {}
        if original_owner:
            target['conditions'] = []
        else:
            track_mark(target, actor.id, spell)

    result = await prepare_direct_attack(FakeDb(), combat=FakeCombat(), player=actor,
        player_id=actor.id, target_id=target['id'], enemies=[target], is_ranged=False,
        after_roll=choice_boundary, combat_service=FakeCombatService(), save_turn_state_func=save_turn_state)
    assert result.raw_damage == (8 if original_owner else 5)
    assert rolls == (['1d6'] if original_owner else [])


@pytest.mark.parametrize('spell,condition', MARKS)
async def test_manual_attack_pending_captures_before_damage_and_does_not_borrow_new_mark(spell, condition):
    from services.combat_attack_prepare_service import prepare_attack_roll
    from tests.unit.test_combat_attack_prepare_service import (
        FakeDb, FakeCombat, FakePlayer, fixed_roll_attack, save_turn_state,
    )
    actor = FakePlayer()
    actor.concentration, actor.class_resources = spell, {}
    target = {'id': 'goblin-1', 'name': 'Target', 'hp_current': 20, 'derived': {'ac': 12},
        'conditions': [condition]}
    track_mark(target, 'another-caster', spell)
    prepared = await prepare_attack_roll(FakeDb(), combat=FakeCombat(), session=None,
        player=actor, player_id=actor.id, target_id=target['id'], action_type='melee',
        is_offhand=False, d20_value=None, enemies=[target],
        roll_attack_func=fixed_roll_attack, save_turn_state_func=save_turn_state)
    snapshot = deepcopy(prepared.pending_attack['_sustained_damage_context'])
    track_mark(target, actor.id, spell)
    result, rolls = roll_rider(snapshot, actor_id=actor.id, target_id=target['id'],
        concentration=spell, conditions=prepared.pending_attack['target_conditions'])
    assert result.damage == 5 and rolls == []
    assert prepared.pending_attack['_sustained_damage_context'] == snapshot


@pytest.mark.parametrize('context', [None, {}, {'version': 1}])
def test_missing_or_invalid_old_pending_never_borrows_generic_mark(context):
    result, rolls = roll_rider(context)
    assert result.damage == 5 and rolls == []


@pytest.mark.parametrize('mismatch', ['attacker', 'target'])
def test_mismatched_context_cannot_fall_back_to_live_divine_favor(mismatch):
    context = owned_mark_context()
    context['attacker_id' if mismatch == 'attacker' else 'target_id'] = 'unrelated'
    result, rolls = roll_rider(context, concentration='Divine Favor')
    assert result.damage == 5 and rolls == []


def test_legacy_no_context_keeps_existing_divine_favor_behavior():
    result, rolls = roll_rider(None, concentration='Divine Favor')
    assert result.damage == 8 and rolls == ['1d4']


def test_private_snapshot_is_removed_from_owner_state_and_nested_public_responses():
    from api.combat._shared import _public_spell_save_prompt
    from services.combat_move_continuation_service import public_move_state
    snapshot = owned_mark_context()
    pending = {'pending_attack_id': 'original', '_sustained_damage_context': snapshot}
    state = {'pending_attack': pending}
    before = deepcopy(state)
    assert public_move_state(state) == {'pending_attack': {'pending_attack_id': 'original'}}
    payload = {'turn_state': state, 'nested': [{'frame': {'_sustained_damage_context': snapshot}}]}
    projected = _public_spell_save_prompt(payload)
    assert projected['turn_state'] == {'pending_attack': {'pending_attack_id': 'original'}}
    assert projected['nested'] == [{'frame': {}}]
    assert state == before


def test_completed_old_raw_hit_keeps_saved_mark_damage_without_recapture_or_dice(monkeypatch):
    from services.combat_resistance_service import resolve_incoming_damage
    def forbidden(*_args, **_kwargs):
        raise AssertionError('Completed raw damage must not recapture marks or reroll dice')
    monkeypatch.setattr('services.combat_sustained_source_service.capture_sustained_damage_context_from_target', forbidden)
    monkeypatch.setattr('services.combat_damage_bonus_service.roll_dice', forbidden)
    pending = {'damage_basis': 'raw_v1', 'events': [{'damage': 8, 'damage_type': 'piercing',
        'damage_components': [{'damage': 5, 'damage_type': 'piercing'},
                              {'damage': 3, 'damage_type': 'necrotic', 'magical': True}]}]}
    before = deepcopy(pending)
    defender = SimpleNamespace(derived={}, conditions=[], class_resources={})
    assert resolve_incoming_damage(defender, pending) == 8
    assert resolve_incoming_damage(defender, pending) == 8
    assert pending == before
