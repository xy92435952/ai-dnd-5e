from copy import deepcopy

import pytest

from services.combat_enemy_weapon_service import (
    initialize_enemy_weapons, available_enemy_actions, choose_enemy_action,
    enemy_action_derived, enemy_action_reach,
)
from services.game_combat_setup_service import build_enemy_from_module
from services.combat_attack_service import resolve_melee_attack


def warrior(**changes):
    return build_enemy_from_module({'name': 'Knight', 'hp': 40, 'cr': 3,
        'ability_scores': {'str': 16, 'dex': 12}, 'multiattack': 2,
        'actions': [{'name': 'Greatsword', 'type': 'melee_attack', 'attack_bonus': 5,
            'damage_dice': '2d6+3', 'damage_type': 'slashing'},
            {'name': 'Shortbow', 'type': 'ranged_attack', 'attack_bonus': 3,
                'damage_dice': '1d6+1', 'damage_type': 'piercing', 'ammo': 4}], **changes})


def test_known_weapons_are_physical_and_module_data_is_not_mutated():
    source = {'name': 'Raider', 'actions': [{'name': '标枪', 'type': 'ranged_attack', 'quantity': 3,
        'damage_dice': '1d6+3', 'attack_bonus': 5}]}
    before = deepcopy(source)
    enemy = build_enemy_from_module(source)
    assert source == before
    items = enemy['equipment']['weapons']
    assert [(item['quantity'], item['equipped']) for item in items] == [(1, True), (2, False)]
    assert items[0]['instance_id'] and 'instance_id' not in items[1]
    assert enemy['actions'][0]['required_weapon'] == 'Javelin'
    assert initialize_enemy_weapons(enemy) is False


def test_disarmed_weapon_does_not_regenerate_or_retain_cached_damage():
    enemy = warrior()
    enemy['equipment']['weapons'] = []
    assert not initialize_enemy_weapons(enemy)
    assert available_enemy_actions(enemy) == []
    action = choose_enemy_action(enemy)
    assert action['_unarmed_fallback'] and action['damage_dice'] == '4'
    assert enemy_action_derived(enemy, action)['_weapon_profile']['base_dice'] is None


def test_each_spawn_owns_distinct_items_and_rebinds_authored_action_reference():
    template = {'name': 'Guard', 'equipment': {'weapons': [
        {'name': 'Dagger', 'instance_id': 'template-dagger', 'equipped': True}]},
        'actions': [{'name': 'Knife', 'type': 'melee_attack', 'damage_dice': '1d4+1',
            'weapon_instance_id': 'template-dagger'}]}
    enemies = [build_enemy_from_module(template) for _ in range(2)]
    identities = [enemy['equipment']['weapons'][0]['instance_id'] for enemy in enemies]
    assert len(set(identities)) == 2 and 'template-dagger' not in identities
    for enemy, identity in zip(enemies, identities):
        assert choose_enemy_action(enemy)['_physical_weapon']['instance_id'] == identity
        assert initialize_enemy_weapons(enemy) is False
    assert template['equipment']['weapons'][0]['instance_id'] == 'template-dagger'


def test_natural_attacks_and_prose_are_not_disarmable_inventory():
    enemy = warrior(actions=[{'name': 'Claws', 'type': 'melee_attack', 'damage_dice': '2d4+3',
        'description': 'Cuts like a Greatsword.'},
        {'name': 'Club', 'type': 'melee_attack', 'natural': True, 'damage_dice': '1d8+3'}])
    assert enemy['equipment']['weapons'] == []
    assert len(available_enemy_actions(enemy)) == 2


def test_explicit_empty_inventory_is_not_replenished_from_attack_names():
    enemy = warrior(equipment={'weapons': []})
    assert available_enemy_actions(enemy) == []
    assert choose_enemy_action(enemy)['_unarmed_fallback']


@pytest.mark.parametrize('supplied', [False, True])
def test_zero_quantity_never_creates_a_weapon(supplied):
    data = {'actions': [{'name': 'Greatsword', 'type': 'melee_attack', 'quantity': 0,
        'damage_dice': '2d6+3'}]}
    if supplied:
        data['equipment'] = {'weapons': [{'name': 'Greatsword', 'quantity': 0, 'equipped': True}]}
    enemy = warrior(**data)
    assert enemy['equipment']['weapons'] == []
    assert choose_enemy_action(enemy)['_unarmed_fallback']


@pytest.mark.parametrize('weapons', [
    [{'name': 'Greatsword', 'quantity': -1}],
    [{'name': 'Greatsword', 'quantity': 1.5}],
    [{'name': 'Greatsword', 'quantity': True}],
    [{'name': 'Greatsword', 'quantity': 'many'}],
    [{'name': 'Greatsword', 'instance_id': 'same'}, {'name': 'Dagger', 'instance_id': 'same'}],
    [{'name': 'Greatsword', 'instance_id': 'one', 'quantity': 2}],
])
def test_invalid_inventory_is_rejected_without_partial_conversion(weapons):
    from fastapi import HTTPException
    enemy = {'equipment': {'weapons': weapons}, 'actions': []}
    original = deepcopy(enemy)
    with pytest.raises(HTTPException):
        initialize_enemy_weapons(enemy)
    assert enemy == original


def test_nullable_authored_values_and_numeric_strings_are_normalized():
    enemy = warrior(actions=[{'name': 'Javelin', 'type': 'melee_attack', 'quantity': '2',
        'ammo': None, 'attack_bonus': None, 'to_hit': 5, 'damage_dice': '1d6+3'}])
    action = choose_enemy_action(enemy)
    assert len(enemy['equipment']['weapons']) == 2
    assert action['name'] == 'Javelin'
    assert enemy_action_derived(enemy, action)['attack_bonus'] == 5


def test_attack_keeps_current_caller_derived_effects(monkeypatch):
    enemy = warrior()
    captured = {}
    def roll(attacker, *_args, **_kwargs):
        captured.update(attacker['derived'])
        return {'hit': False, 'is_crit': False, 'is_fumble': False, 'attack_total': 10, 'target_ac': 30}
    monkeypatch.setattr('services.combat_attack_service.roll_attack', roll)
    resolve_melee_attack({**enemy['derived'], 'crit_threshold': 18}, {'ac': 30}, attacker_entity=enemy)
    assert captured['crit_threshold'] == 18
    assert captured['_weapon_profile']['dice'] == '2d6+3'


def test_enemy_authored_damage_and_hit_bonus_are_not_ability_modified_twice(monkeypatch):
    enemy = warrior()
    action = choose_enemy_action(enemy, distance=1)
    stats = enemy_action_derived(enemy, action)
    assert stats['attack_bonus'] == 5 and stats['_weapon_profile']['dice'] == '2d6+3'
    monkeypatch.setattr('services.combat_attack_service.roll_attack', lambda *a, **kw:
        {'hit': True, 'is_crit': True, 'attack_total': 25, 'target_ac': 10})
    calls = []
    def roll(expression):
        calls.append(expression)
        return {'rolls': [2, 2], 'total': 7 if expression == '2d6+3' else 4}
    monkeypatch.setattr('services.combat_attack_service.roll_dice', roll)
    attack = resolve_melee_attack(stats, {'ac': 10}, attacker_entity=enemy)
    assert attack.damage == 11 and attack.damage_type == 'slashing'
    assert calls == ['2d6+3', '2d6']


def test_multiattack_uses_authored_sequence_and_each_actions_reach():
    enemy = warrior(actions=[{'name': 'Bite', 'type': 'melee_attack', 'damage_dice': '1d6+3', 'reach': 5},
        {'name': 'Tail', 'type': 'melee_attack', 'damage_dice': '2d8+3', 'reach': 10}],
        multiattack_sequence=['Bite', 'Tail'])
    actions = [choose_enemy_action(enemy, distance=1, index=index, count=2) for index in range(2)]
    assert [action['name'] for action in actions] == ['Bite', 'Tail']
    assert [enemy_action_reach(action) for action in actions] == [5, 10]


def test_missing_weapon_does_not_change_a_named_multiattack_into_more_bites():
    enemy = warrior(actions=[{'name': 'Bite', 'type': 'melee_attack', 'damage_dice': '1d6+3'},
        {'name': 'Greatsword', 'type': 'melee_attack', 'damage_dice': '2d6+3'}],
        multiattack_sequence=['Bite', 'Greatsword'])
    enemy['equipment']['weapons'] = []
    assert choose_enemy_action(enemy, index=0, count=2)['name'] == 'Bite'
    assert choose_enemy_action(enemy, index=1, count=2)['_unavailable_multiattack']


def test_thrown_range_never_extends_melee_reach_and_catalogue_reach_is_preserved():
    enemy = warrior(actions=[{'name': 'Javelin', 'type': 'melee_attack', 'damage_dice': '1d6+3'}])
    assert enemy_action_reach(choose_enemy_action(enemy)) == 5
    enemy = warrior(actions=[{'name': 'Glaive', 'type': 'melee_attack', 'damage_dice': '1d10+3'}])
    assert enemy_action_reach(choose_enemy_action(enemy)) == 10


def test_shield_blocks_two_handed_bow_but_not_one_handed_attack():
    enemy = warrior(equipment={'shield': {'name': 'Shield', 'equipped': True}, 'weapons': [
        {'name': 'Greatsword', 'equipped': True}, {'name': 'Shortbow', 'equipped': False}]})
    assert available_enemy_actions(enemy, include_stowed=True) == []
    assert choose_enemy_action(enemy, include_stowed=True)['_unarmed_fallback']


@pytest.mark.parametrize('cr,bonus', [('1/2', 5), ('1/8', 5), (5, 6), (17, 9)])
def test_disarmed_monster_unarmed_proficiency_uses_challenge_rating(cr, bonus):
    enemy = warrior(cr=cr, equipment={'weapons': []})
    assert choose_enemy_action(enemy)['attack_bonus'] == bonus


@pytest.mark.parametrize('damage', ['2d6 fire plus 1d8 poison', '0d6', '2d0', 'unknown'])
def test_unsupported_damage_never_falls_back_to_hit_die(damage):
    from services.combat_attack_roll_service import CombatAttackRollError
    enemy = warrior()
    with pytest.raises(CombatAttackRollError):
        enemy_action_derived(enemy, {'damage_dice': damage})
