"""Damage provenance and conditional defenses before Stoneskin is enabled."""
from copy import deepcopy
from types import SimpleNamespace
import json

import pytest

from services.combat_damage_origin_service import weapon_damage_origin, enemy_attack_origin
from services.combat_damage_service import apply_damage_with_resistance
from services.combat_incoming_attack_service import capture_incoming_hit
from services.combat_resistance_service import resolve_typed_damage_resistance, resolve_incoming_damage_details
from services.combat_spell_damage_component_service import resolve_spell_damage_components, apply_save_to_damage_components
from services.combat_weapon_profile_service import build_weapon_profile


def defender(kind='character', **defenses):
    if kind == 'enemy':
        return {'conditions': [], **defenses}
    return SimpleNamespace(id='hero', hp_current=50, conditions=[], condition_durations={},
        derived=defenses, class_resources={}, char_class='Fighter')


@pytest.mark.parametrize('origin,expected', [(False, 5), (True, 11), (None, 11), ('false', 11), (0, 11)])
def test_only_proven_nonmagical_damage_meets_conditional_resistance(origin, expected):
    assert apply_damage_with_resistance(11, 'slashing', ['nonmagical_slashing'], [], magical=origin) == expected


@pytest.mark.parametrize('kind', ['character', 'enemy'])
@pytest.mark.parametrize('defenses,expected', [
    ({'resistances': ['nonmagical_slashing']}, 4),
    ({'resistances': ['slashing', 'nonmagical_slashing']}, 3),
    ({'resistances': ['all']}, 3),
    ({'immunities': ['nonmagical_slashing']}, 3),
    ({'resistances': ['nonmagical_slashing'], 'vulnerabilities': ['slashing']}, 8),
    ({'immunities': ['all'], 'vulnerabilities': ['slashing']}, 0),
])
def test_same_type_parts_round_by_applicable_defense_not_by_origin(kind, defenses, expected):
    parts = [{'damage': 3, 'damage_type': '挥砍', 'magical': False},
        {'damage': 3, 'damage_type': 'slashing', 'magical': True}]
    before = deepcopy(parts)
    result = resolve_typed_damage_resistance(defender(kind, **defenses), parts)
    assert result['damage'] == expected and result['raw_damage'] == 6
    assert len(result['components']) == 1 and parts == before


@pytest.mark.parametrize('reaction,prevention,expected', [(None, 0, 4), ('parry', 2, 3),
    ('cutting_words_damage', 4, 2), ('uncanny_dodge', 0, 2)])
def test_reactions_preserve_origins_after_json_round_trip(reaction, prevention, expected):
    actor = defender(resistances=['nonmagical_slashing'])
    components = [{'damage': 3, 'damage_type': 'slashing', 'magical': False},
        {'damage': 3, 'damage_type': 'slashing', 'magical': True}]
    pending = capture_incoming_hit(actor, attacker_id='attacker', attacker_name='Attacker',
        attack_roll={'hit': True, 'total': 20}, damage=6, damage_type='slashing', is_ranged=False,
        damage_components=components)
    components[0]['magical'] = True  # Caller mutation cannot change the saved trigger.
    saved = json.loads(json.dumps(pending))
    result = resolve_incoming_damage_details(actor, saved, reaction_type=reaction, damage_prevented=prevention)
    assert result['damage'] == expected
    assert result['components'][0]['damage_before_reaction'] == 6
    assert saved['events'][0]['damage_components'][0]['magical'] is False


def test_legacy_defended_receipt_is_not_reinterpreted():
    pending = {'events': [{'damage': 7, 'damage_type': 'slashing'}]}
    assert resolve_incoming_damage_details(defender(resistances=['slashing']), pending)['damage'] == 7


@pytest.mark.parametrize('weapon,expected', [(None, False), ({'name': 'Longsword'}, False),
    ({'name': '长剑'}, False), ({'name': 'Longsword', 'magical': True}, True),
    ({'name': 'Longsword', 'magical': 'true'}, None),
    ({'name': 'Magic Sword +1', 'damage': '1d8+1'}, None),
    ({'name': 'Claw', 'natural': True}, None)])
def test_source_is_explicit_or_known_catalogue_not_a_name_or_bonus(weapon, expected):
    assert weapon_damage_origin(weapon) is expected


def test_enemy_action_uses_selected_item_and_keeps_unknown_legacy_source():
    assert enemy_attack_origin({'_physical_weapon': {'name': 'Longsword', 'magical': True}}) is True
    assert enemy_attack_origin({'name': 'Magic claw', 'attack_bonus': 15}) is None
    profile = build_weapon_profile({'ability_modifiers': {'str': 2}}, {'name': 'Longsword', 'magical': True})
    assert profile['magical'] is True


def test_physical_spell_damage_stays_magical_after_save_and_upcast_grouping():
    parts = resolve_spell_damage_components('Ice Storm', {'name_en': 'Ice Storm'}, total_damage=14,
        dice_detail={'base_roll': {'parts': [{'total': 3}, {'total': 8}]}, 'extra_rolls': [{'total': 3}]})
    saved = apply_save_to_damage_components(parts, save_result={'success': True}, save_ability='dex',
        half_on_save=True, target={})
    assert [(p['damage_type'], p['damage'], p['magical']) for p in saved] == [
        ('bludgeoning', 3, True), ('cold', 4, True)]
    assert resolve_typed_damage_resistance(defender(resistances=['nonmagical_bludgeoning']), saved)['damage'] == 7


def test_flat_reduction_keeps_existing_type_order_with_interleaved_origins():
    pending = {'damage_basis': 'raw_v1', 'events': [{'damage': 9, 'damage_components': [
        {'damage': 3, 'damage_type': 'slashing', 'magical': False},
        {'damage': 3, 'damage_type': 'fire', 'magical': True},
        {'damage': 3, 'damage_type': 'slashing', 'magical': True}]}]}
    result = resolve_incoming_damage_details(defender(resistances=['slashing']), pending,
        reaction_type='cutting_words_damage', damage_prevented=5)
    assert result['damage'] == 3  # One remaining slash point halves to zero; fire stays three.


@pytest.mark.parametrize('resistance,expected', [('piercing', 3), ('nonmagical_piercing', 5)])
async def test_offhand_and_spell_rider_use_one_defense_pass(monkeypatch, resistance, expected):
    from tests.sustained_damage_helpers import track_mark
    from services import combat_damage_bonus_service
    from services.combat_offhand_attack_service import resolve_offhand_attack
    from tests.unit.test_combat_offhand_attack_service import (
        FakeDb, FakeSession, FakeCombat, FakePlayer, FakeCombatService, save_turn_state)
    monkeypatch.setattr(combat_damage_bonus_service, 'roll_dice', lambda expr: {'rolls': [3], 'total': 3})
    enemy = {'id': 'goblin-1', 'name': 'Target', 'hp_current': 30, 'derived': {'hp_max': 30, 'ac': 12},
        'conditions': ['hunters_marked'], 'resistances': [resistance]}
    player = FakePlayer()
    player.concentration = "Hunter's Mark"
    player.id = 'char-1'
    track_mark(enemy, player.id, "Hunter's Mark")
    result = await resolve_offhand_attack(FakeDb(), session_id='sess-1', session=FakeSession(),
        combat=FakeCombat(), player=player, player_id='char-1', player_name='Attacker', target_id='goblin-1',
        state={'enemies': [enemy]}, enemies=[enemy], combat_service=FakeCombatService(),
        flag_modified_func=lambda *_args: None, save_turn_state_func=save_turn_state)
    assert result.damage == expected and enemy['hp_current'] == 30 - expected


@pytest.mark.parametrize('resistance,expected', [('piercing', 3), ('nonmagical_piercing', 5)])
def test_legacy_action_executor_uses_whole_hit_too(monkeypatch, resistance, expected):
    from tests.sustained_damage_helpers import track_mark
    from services import combat_damage_bonus_service
    from services.game_combat_action_steps import execute_attack_action
    from tests.unit.test_game_combat_action_steps import FakeCombatService
    monkeypatch.setattr(combat_damage_bonus_service, 'roll_dice', lambda expr: {'rolls': [3], 'total': 3})
    enemy = {'id': 'target', 'hp_current': 30, 'derived': {'hp_max': 30, 'ac': 12},
        'conditions': ['hunters_marked'], 'resistances': [resistance]}
    track_mark(enemy, 'hero', "Hunter's Mark")
    state = {'enemies': [enemy]}
    damage = execute_attack_action(session=SimpleNamespace(game_state=state), combat_state=SimpleNamespace(),
        positions={'hero': {'x': 0, 'y': 0}, 'target': {'x': 1, 'y': 0}}, state=state, enemies=[enemy],
        player_id='hero', player_derived={'damage_type': 'piercing', '_weapon_profile': {'magical': False}},
        player=SimpleNamespace(id='hero', concentration="Hunter's Mark", class_resources={}),
        player_conditions=[], player_concentration="Hunter's Mark", action={'type': 'attack', 'target_id': 'target'},
        action_results=[], dice_display=[], executed_action_types=[], combat_service=FakeCombatService(),
        check_attack_range=lambda *_args: (True, 1, None), distance=lambda *_args: 1)
    assert damage == expected and enemy['hp_current'] == 30 - expected
