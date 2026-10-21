from types import SimpleNamespace

import pytest

from services.combat_ammunition_service import choose_attack_weapon, consume_attack_weapon_resource
from services.combat_attack_roll_service import CombatAttackRollError
from services.combat_attack_service import resolve_melee_attack
from services.combat_damage_bonus_service import roll_pending_damage
from services.combat_weapon_profile_service import build_weapon_profile, with_weapon_profile


def derived(strength=3, dexterity=1):
    return {'hit_die': 12, 'proficiency_bonus': 2, 'attack_bonus': 2 + strength,
        'ranged_attack_bonus': 2 + dexterity, 'ability_modifiers': {'str': strength, 'dex': dexterity}}


@pytest.mark.parametrize('weapon,ranged,strength,dexterity,dice,bonus,ability', [
    ('Greatsword', False, 3, 1, '2d6+3', 5, 'str'),
    ('Dagger', False, 1, 4, '1d4+4', 6, 'dex'),
    ('Rapier', False, 4, 1, '1d8+4', 6, 'str'),
    ('Javelin', True, 4, 1, '1d6+4', 6, 'str'),
    ('Dagger', True, 1, 4, '1d4+4', 6, 'dex'),
    ('Dart', True, 4, 1, '1d4+4', 6, 'str'),
    ('Longbow', True, 4, 1, '1d8+1', 3, 'dex'),
    ('匕首', False, 1, 4, '1d4+4', 6, 'dex'),
])
def test_real_weapon_dice_and_correct_ability(weapon, ranged, strength, dexterity, dice, bonus, ability):
    stats = derived(strength, dexterity)
    profile = build_weapon_profile(stats, {'name': weapon}, is_ranged=ranged)
    assert (profile['dice'], profile['attack_bonus'], profile['ability']) == (dice, bonus, ability)
    assert stats['hit_die'] == 12


@pytest.mark.parametrize('strength,expected', [(3, 4), (0, 1), (-3, 0)])
def test_unarmed_has_flat_damage_and_no_critical_damage_dice(strength, expected, monkeypatch):
    stats = derived(strength)
    profile = build_weapon_profile(stats, None)
    assert profile['dice'] == str(expected) and profile['damage_type'] == 'bludgeoning'
    monkeypatch.setattr('services.combat_attack_service.roll_attack', lambda *a, **kw:
        {'hit': True, 'is_crit': True, 'attack_total': 25, 'target_ac': 10})
    monkeypatch.setattr('services.combat_attack_service.roll_dice', lambda *a: pytest.fail('unarmed damage must not roll'))
    actor = SimpleNamespace(equipment={'weapons': [{'name': 'Greatsword', 'equipped': False}]})
    result = resolve_melee_attack(stats, {'ac': 10}, attacker_entity=actor)
    assert result.damage == expected and result.damage_roll['rolls'] == []
    pending = roll_pending_damage(hit_die=0, dmg_mod=expected, is_crit=True, damage_dice=profile['dice'])
    assert pending.damage == expected and pending.crit_extra == 0 and pending.damage_rolls == []


def test_actual_greatsword_critical_rolls_all_four_dice_once(monkeypatch):
    monkeypatch.setattr('services.combat_attack_service.roll_attack', lambda *a, **kw:
        {'hit': True, 'is_crit': True, 'attack_total': 25, 'target_ac': 10})
    calls = []
    def dice(notation):
        calls.append(notation)
        return {'rolls': [2, 2], 'total': 7 if notation == '2d6+3' else 4}
    monkeypatch.setattr('services.combat_attack_service.roll_dice', dice)
    actor = SimpleNamespace(equipment={'weapons': [{'name': 'Greatsword', 'equipped': True}]})
    result = resolve_melee_attack(derived(), {'ac': 10}, attacker_entity=actor)
    assert calls == ['2d6+3', '2d6'] and result.damage == 11
    assert result.damage_type == 'slashing'


@pytest.mark.parametrize('strength,expected', [(3, '1d4+0'), (-2, '1d4-2')])
def test_offhand_omits_positive_ability_but_keeps_penalty(strength, expected):
    profile = build_weapon_profile(derived(strength, strength), {'name': 'Dagger'}, is_offhand=True)
    assert profile['dice'] == expected
    profile = build_weapon_profile({**derived(), 'two_weapon_fighting': True}, {'name': 'Dagger'}, is_offhand=True)
    assert profile['dice'] == '1d4+3'


def test_thrown_melee_does_not_receive_archery_but_dart_does():
    stats = {**derived(), 'ranged_attack_bonus': 5, 'style_effects': {'ranged_attack_bonus': 2}}
    assert build_weapon_profile(stats, {'name': 'Javelin'}, is_ranged=True)['attack_bonus'] == 5
    assert build_weapon_profile(stats, {'name': 'Dart'}, is_ranged=True)['attack_bonus'] == 7


def test_selected_weapon_snapshot_survives_throw_and_does_not_autodraw_next_copy():
    actor = SimpleNamespace(equipment={'weapons': [{'name': 'Dagger', 'equipped': True,
        'instance_id': 'physical-dagger', 'quantity': 2}]})
    thrown = consume_attack_weapon_resource(actor, is_ranged=True, weapon_name='Dagger')
    assert thrown.weapon['quantity'] == 2 and actor.equipment['weapons'][0]['quantity'] == 1
    assert not actor.equipment['weapons'][0]['equipped']
    assert 'instance_id' not in actor.equipment['weapons'][0]
    assert thrown.recoverable_weapon['instance_id'] == 'physical-dagger'
    assert choose_attack_weapon(actor.equipment, is_ranged=True) is None
    assert with_weapon_profile(derived(), thrown.weapon, is_ranged=True)['_weapon_profile']['dice'] == '1d4+3'
    with pytest.raises(CombatAttackRollError):
        consume_attack_weapon_resource(actor, is_ranged=True, weapon_name='Dagger')


def test_named_stowed_weapon_never_falls_back_to_another_held_weapon():
    actor = SimpleNamespace(equipment={'weapons': [{'name': 'Longsword', 'equipped': True},
        {'name': 'Rapier', 'equipped': False}]})
    assert choose_attack_weapon(actor.equipment, is_ranged=False, weapon_name='Rapier') is None
    with pytest.raises(CombatAttackRollError):
        consume_attack_weapon_resource(actor, is_ranged=False, weapon_name='Rapier')


def test_magic_flat_damage_and_natural_damage_are_not_counted_twice():
    assert build_weapon_profile(derived(), {'name': 'Magic Sword', 'damage': '2d6+1'})['dice'] == '2d6+4'
    assert build_weapon_profile(derived(), {'name': 'Claw', 'damage': '2d4+3', 'natural': True})['dice'] == '2d4+3'
