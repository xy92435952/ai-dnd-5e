from copy import deepcopy

import pytest

from services.combat_ai_weapon_range_service import character_attack_range, weapon_ranges
from services.combat_ai_options import build_decision_options


@pytest.mark.parametrize('weapon,normal,maximum', [('Dagger', 20, 60), ('匕首', 20, 60),
    ('Handaxe', 20, 60), ('Javelin', 30, 120), ('Spear', 20, 60), ('Dart', 20, 60),
    ('Shortbow', 80, 320), ('Longbow', 150, 600), ('Light Crossbow', 80, 320)])
def test_weapon_ranges_follow_catalog(weapon, normal, maximum):
    assert weapon_ranges({'name': weapon}) == (normal, maximum)


@pytest.mark.parametrize('distance,ranged,in_range,penalty', [(1, False, True, False),
    (4, True, True, False), (5, True, True, True), (12, True, True, True), (13, True, False, True)])
def test_dagger_mode_changes_with_distance_without_spending(distance, ranged, in_range, penalty):
    actor = {'equipment': {'weapons': [{'name': 'Dagger', 'equipped': True, 'quantity': 1}]}}
    original = deepcopy(actor)
    result = character_attack_range(actor, distance)
    assert (result['is_ranged'], result['in_range'], result['long_range_disadvantage']) == (ranged, in_range, penalty)
    assert actor == original


@pytest.mark.parametrize('mode', ['stowed', 'empty', 'sharpshooter', 'natural', 'lunge', 'dart'])
def test_weapon_mode_boundaries(mode):
    weapon = {'name': 'Dart' if mode == 'dart' else 'Dagger', 'equipped': mode != 'stowed',
        'quantity': 0 if mode == 'empty' else 1}
    actor = {'equipment': {'weapons': [weapon]}, 'feats': ['Sharpshooter'] if mode == 'sharpshooter' else [],
        'class_resources': {'wild_shape_active': 'Wolf'} if mode == 'natural' else {}}
    result = character_attack_range(actor, 1 if mode == 'dart' else 5, prefer_melee=mode == 'lunge')
    assert result['is_ranged'] is (mode in {'sharpshooter', 'dart'})
    assert not result['long_range_disadvantage']
    if mode == 'sharpshooter':
        assert not character_attack_range(actor, 13)['in_range']


@pytest.mark.parametrize('distance,can_attack', [(4, True), (12, True), (13, False)])
def test_immobile_ai_candidates_use_actual_thrown_maximum(distance, can_attack):
    actor = {'id': 'ally', 'name': 'Ally', 'hp_current': 20, 'conditions': ['grappled'],
        'equipment': {'weapons': [{'name': 'Dagger', 'equipped': True, 'quantity': 1}]}}
    enemy = {'id': 'enemy', 'name': 'Enemy', 'hp_current': 20}
    original = deepcopy(actor)
    options = build_decision_options(actor=actor, actor_is_enemy=False, all_characters=[actor], all_enemies=[enemy],
        positions={'ally': {'x': 0, 'y': 0}, 'enemy': {'x': distance, 'y': 0}})
    assert any(row['action_type'] == 'attack' for row in options) is can_attack
    assert actor == original


def test_two_targets_do_not_share_the_last_targets_weapon_mode():
    actor = {'id': 'ally', 'name': 'Ally', 'hp_current': 20, 'conditions': ['grappled'],
        'equipment': {'weapons': [{'name': 'Dagger', 'equipped': True, 'quantity': 1}]}}
    enemies = [{'id': name, 'name': name, 'hp_current': 20} for name in ('close', 'far', 'outside')]
    options = build_decision_options(actor=actor, actor_is_enemy=False, all_characters=[actor], all_enemies=enemies,
        positions={'ally': {'x': 0, 'y': 0}, 'close': {'x': 1, 'y': 0}, 'far': {'x': 8, 'y': 0}, 'outside': {'x': 13, 'y': 0}})
    assert {row['target_id'] for row in options if row['action_type'] == 'attack'} == {'close', 'far'}
