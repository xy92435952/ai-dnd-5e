from types import SimpleNamespace

import pytest

from services.combat_weapon_profile_service import build_weapon_profile
from services.combat_attack_service import resolve_melee_attack
from services.combat_damage_bonus_service import apply_basic_damage_bonuses


DERIVED = {'attack_bonus': 5, 'ranged_attack_bonus': 3, 'melee_damage_bonus': 2,
    'ability_modifiers': {'str': 3, 'dex': 1}}


@pytest.mark.parametrize('name,extra,ranged,expected', [
    ('Longsword', {}, False, 2), ('长剑', {}, False, 2),
    ('Longsword', {'shield': {'equipped': True}}, False, 2),
    ('Longsword', {'gear': [{'name': 'Torch', 'held': True}]}, False, 2),
    ('Longsword', {'weapons': [{'name': 'Dagger', 'equipped': True}]}, False, 0),
    ('Longsword', {'weapons': [{'name': 'Dagger', 'equipped': False}]}, False, 2),
    ('Greatsword', {}, False, 0), ('Glaive', {}, False, 0),
    ('Longbow', {}, True, 0), ('Dart', {}, True, 0),
    ('Javelin', {}, True, 2), ('Dagger', {}, True, 2),
    ('Javelin', {'weapons': [{'name': 'Dagger', 'equipped': True}]}, True, 0),
])
def test_dueling_uses_weapon_category_and_other_held_weapons(name, extra, ranged, expected):
    weapon = {'name': name, 'equipped': True, 'quantity': 1}
    equipment = {**extra, 'weapons': [weapon, *extra.get('weapons', [])]}
    profile = build_weapon_profile(DERIVED, weapon, is_ranged=ranged, equipment=equipment)
    assert profile['dueling_bonus'] == expected


@pytest.mark.parametrize('weapon', [None,
    {'name': 'Claw', 'damage': '1d6+3', 'type': 'simple_melee', 'natural': True, 'equipped': True},
    {'name': 'Longsword', 'grip': 'two_handed', 'equipped': True},
    {'name': 'Custom', 'damage': '1d8', 'equipped': True},
    {'name': 'Longsword', 'equipped': False},
])
def test_no_bonus_for_natural_unarmed_stowed_or_unverified_one_hand(weapon):
    assert build_weapon_profile(DERIVED, weapon, equipment={'weapons': [weapon] if weapon else []}).get('dueling_bonus', 0) == 0


@pytest.mark.parametrize('critical,hit', [(False, True), (True, True), (False, False)])
def test_common_resolver_applies_flat_bonus_once_and_never_doubles_it(monkeypatch, critical, hit):
    monkeypatch.setattr('services.combat_attack_service.roll_attack', lambda *a, **kw:
        {'hit': hit, 'is_crit': critical, 'is_fumble': False, 'attack_total': 20, 'target_ac': 10})
    monkeypatch.setattr('services.combat_attack_service.roll_dice', lambda expr:
        {'rolls': [3], 'total': 6 if '+' in expr else 3})
    actor = SimpleNamespace(equipment={'weapons': [{'name': 'Longsword', 'equipped': True}]})
    result = resolve_melee_attack(DERIVED, {'ac': 10}, attacker_entity=actor)
    assert result.damage == (8 + (3 if critical else 0) if hit else 0)
    if hit: assert result.damage_roll['dueling_bonus'] == 2


def test_legacy_pending_attack_cannot_infer_a_grip_from_current_style_flag():
    result = apply_basic_damage_bonuses(base_damage=6, pending={}, attacker_derived=DERIVED,
        level=3, is_ranged=False, get_rage_bonus=lambda _: 0)
    assert result[:3] == (6, [], 0)


@pytest.mark.parametrize('quantity', [None, True, 'one', 0, -1])
def test_malformed_held_quantity_does_not_crash_or_grant_bonus(quantity):
    weapon = {'name': 'Longsword', 'equipped': True, 'quantity': quantity}
    assert build_weapon_profile(DERIVED, weapon, equipment={'weapons': [weapon]})['dueling_bonus'] == 0


@pytest.mark.parametrize('level,bonus', [(9, 0), (10, 2)])
def test_champion_second_style_uses_actual_level_and_physical_weapon(level, bonus):
    from services.dnd_rules import calc_derived, get_effective_derived
    from services.combat_weapon_profile_service import character_attack_profile
    scores = dict(str=16, dex=12, con=14, int=10, wis=10, cha=10)
    choices = {'additional_fighting_style': 'Dueling'}
    actor = SimpleNamespace(char_class='Fighter', subclass='Champion', level=level,
        fighting_style='Defense', class_resources={'feature_choices': choices}, conditions=[],
        equipment={'weapons': [{'name': 'Longsword', 'equipped': True}]},
        derived=calc_derived('Fighter', 10, scores, 'Champion', fighting_style='Defense', feature_choices=choices))
    profile = character_attack_profile(actor, get_effective_derived(actor))['_weapon_profile']
    assert profile['dueling_bonus'] == bonus
