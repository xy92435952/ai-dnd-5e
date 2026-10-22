from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.combat_attack_roll_service import CombatAttackRollError
from services.combat_weapon_profile_service import build_weapon_profile
from services.combat_damage_bonus_service import roll_pending_damage, roll_extra_damage_dice
from services.weapon_grip_service import attack_hand_extras


DERIVED = {'attack_bonus': 5, 'ranged_attack_bonus': 3, 'melee_damage_bonus': 2,
    'ability_modifiers': {'str': 3, 'dex': 1}, 'style_effects': {'reroll_low': True}}


@pytest.mark.parametrize('expr,gwf,crit,expected', [
    ('2d6+3', True, False, 34 / 3), ('1d10+3', True, False, 9.3),
    ('1d6-3', False, False, 1), ('1d6-3', False, True, 145 / 36),
    ('1d6-3', True, False, 4 / 3), ('1', True, True, 1),
])
def test_weapon_preview_mean_includes_rerolls_and_negative_floor(expr, gwf, crit, expected):
    from services.combat_prediction_service import weapon_damage_average
    assert weapon_damage_average(expr, great_weapon_fighting=gwf, critical=crit) == pytest.approx(expected)


@pytest.mark.parametrize('name,grip,ranged,dice,gwf,dueling', [
    ('Longsword', 'one_handed', False, '1d8+3', False, 2),
    ('Longsword', 'two_handed', False, '1d10+3', True, 0),
    ('Quarterstaff', 'two_handed', False, '1d8+3', True, 0),
    ('Spear', 'two_handed', True, '1d6+3', False, 2),
    ('Greatsword', 'one_handed', False, '2d6+3', True, 0),
    ('Longbow', 'two_handed', True, '1d8+1', False, 0),
])
def test_attack_mode_controls_weapon_die_and_both_styles(name, grip, ranged, dice, gwf, dueling):
    weapon = {'name': name, 'equipped': True, 'grip': grip}
    result = build_weapon_profile(DERIVED, weapon, is_ranged=ranged, equipment={'weapons': [weapon]})
    assert (result['dice'], result['great_weapon_fighting'], result['dueling_bonus']) == (dice, gwf, dueling)


@pytest.mark.parametrize('other', [
    {'shield': {}}, {'gear': [{'name': 'Torch', 'held': True}]},
    {'weapons': [{'name': 'Dagger', 'equipped': True}]},
])
def test_two_handed_attack_rejects_other_occupied_hand(other):
    weapon = {'name': 'Longsword', 'equipped': True, 'grip': 'two_handed'}
    equipment = {**other, 'weapons': [weapon, *other.get('weapons', [])]}
    with pytest.raises(CombatAttackRollError, match='双手攻击'):
        build_weapon_profile(DERIVED, weapon, equipment=equipment)
    weapon['grip'] = 'one_handed'
    assert build_weapon_profile(DERIVED, weapon, equipment=equipment)['dice'] == '1d8+3'


def test_stowed_shield_does_not_block_and_magic_modifier_survives_versatile():
    weapon = {'name': 'Longsword', 'damage': '1d8+1', 'equipped': True, 'grip': 'two_handed'}
    assert build_weapon_profile(DERIVED, weapon, equipment={
        'weapons': [weapon, {'name': 'Dagger', 'equipped': False}], 'shield': {'equipped': False},
    })['dice'] == '1d10+4'


@pytest.mark.parametrize('name,grip', [('Rapier', 'two_handed'), ('Longsword', 'invalid')])
def test_invalid_grip_cannot_be_used(name, grip):
    with pytest.raises(CombatAttackRollError):
        build_weapon_profile(DERIVED, {'name': name, 'grip': grip})


async def test_hand_extras_count_active_grapples_and_deduplicate_rescue():
    actor = SimpleNamespace(id='hero', class_resources={'rescue_target': 'enemy'})
    ally = SimpleNamespace(id='ally', conditions=['grappled'],
        condition_durations={'grappled': {'source_id': 'hero'}})
    session = SimpleNamespace(game_state={'enemies': [
        {'id': 'enemy', 'conditions': ['grappled'], 'condition_durations': {'grappled': {'source_id': 'hero'}}},
        {'id': 'expired', 'conditions': [], 'condition_durations': {'grappled': {'source_id': 'hero'}}},
        {'id': 'other', 'conditions': ['grappled'], 'condition_durations': {'grappled': {'source_id': 'other'}}}]})
    combat = SimpleNamespace(turn_order=[{'character_id': 'hero'}, {'character_id': 'ally'}])
    assert await attack_hand_extras(SimpleNamespace(get=AsyncMock(return_value=ally)), session, combat, actor) == 2


def test_gwf_rerolls_weapon_dice_once_even_when_result_stays_low_and_excludes_rider(monkeypatch):
    values = iter([1, 2, 1, 5, 2, 6, 2, 1])
    monkeypatch.setattr('services.dnd_dice.random.randint', lambda *_: next(values))
    result = roll_pending_damage(hit_die=6, dmg_mod=3, damage_dice='2d6+3', is_crit=True, great_weapon_fighting=True)
    assert result.damage == 17  # (1+5)+3 + (2+6), rerolled 1/2 are final.
    assert result.damage_rolls == [1, 5]
    assert result.damage_roll_result['gwf_original_rolls'] == [1, 2]
    assert result.damage_roll_result['critical_rolls'] == [2, 6]
    assert result.damage_roll_result['critical_gwf_rerolls'] == [{'index': 0, 'original': 2, 'result': 2}]
    assert roll_extra_damage_dice('1d6').total == 1


def test_gwf_negative_modifier_is_applied_to_all_critical_dice_before_zero_floor(monkeypatch):
    monkeypatch.setattr('services.dnd_dice.random.randint', lambda *_: 1)
    assert roll_pending_damage(hit_die=6, dmg_mod=-3, damage_dice='1d6-3', is_crit=True, great_weapon_fighting=True).damage == 0


def test_common_direct_resolver_also_clamps_only_after_critical_weapon_dice(monkeypatch):
    from services.combat_attack_service import resolve_melee_attack
    monkeypatch.setattr('services.combat_attack_service.roll_attack', lambda *a, **kw:
        {'hit': True, 'is_crit': True, 'is_fumble': False, 'attack_total': 20, 'target_ac': 10})
    monkeypatch.setattr('services.dnd_dice.random.randint', lambda *_: 1)
    actor = SimpleNamespace(equipment={'weapons': [{'name': 'Quarterstaff', 'equipped': True, 'grip': 'two_handed'}]})
    derived = {**DERIVED, 'ability_modifiers': {'str': -3, 'dex': 1}}
    result = resolve_melee_attack(derived, {'ac': 10}, attacker_entity=actor)
    assert result.damage == 0
    assert result.damage_roll['critical_rolls'] == [1]
    assert result.damage_roll['gwf_rerolls'] == [{'index': 0, 'original': 1, 'result': 1}]


async def test_opportunity_natural_form_does_not_validate_merged_equipment(monkeypatch):
    from services.combat_opportunity_attack_service import _available_character_attack
    derived = {'natural_weapon_damage': '2d6+4', 'style_effects': {'reroll_low': True}}
    monkeypatch.setattr('services.combat_opportunity_attack_service.get_effective_derived', lambda _: derived)
    actor = SimpleNamespace(id='hero', class_resources={}, equipment={
        'weapons': [{'name': 'Greatsword', 'equipped': True}], 'shield': {'equipped': True}})
    result = await _available_character_attack(None, None, None, actor)
    assert result['natural_weapon_damage'] == '2d6+4' and '_weapon_profile' not in result
