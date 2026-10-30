"""2014 Ki-Empowered Strikes affects only unarmed defense classification."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from services.combat_damage_service import apply_damage_with_resistance
from services.combat_weapon_profile_service import build_weapon_profile, character_attack_profile
from services.combat_monk_martial_arts_service import build_martial_arts_attack_derived
from services.combat_enemy_weapon_service import available_enemy_actions, enemy_action_derived
from services.graphs.module_parser_helpers import _fill_monster_defaults
from services.game_combat_setup_service import build_enemy_from_module


def monk(level=6, char_class='Monk'):
    return SimpleNamespace(char_class=char_class, level=level, equipment={},
        derived={'ability_modifiers': {'str': 2, 'dex': 4}, 'proficiency_bonus': 3},
        class_resources={'ki_remaining': 0})


@pytest.mark.parametrize('level,char_class,magical', [(5, 'Monk', False), (6, 'Monk', True),
    (20, 'Monk', True), (6, '武僧', True), (20, 'Fighter', False), (None, 'Monk', False)])
def test_threshold_without_ki_or_equipment_dependency(level, char_class, magical):
    actor = monk(level, char_class)
    actor.equipment = {'armor': {'name': 'Plate', 'equipped': True},
        'shield': {'name': 'Shield', 'equipped': True}}
    resources = deepcopy(actor.class_resources)
    profile = character_attack_profile(actor, actor.derived)['_weapon_profile']
    assert profile['magical'] is magical
    assert profile['dice'] == '3' and profile['unarmed']
    assert actor.class_resources == resources
    assert apply_damage_with_resistance(3, 'bludgeoning', [], ['nonmagical_bludgeoning'],
        magical=profile['magical']) == (3 if magical else 0)


@pytest.mark.parametrize('weapon,expected', [({'name': 'Quarterstaff'}, False),
    ({'name': 'Quarterstaff', 'magical': True}, True),
    ({'name': 'Claw', 'damage': '1d6+3', 'natural': True}, None)])
def test_monk_feature_does_not_enhance_held_or_natural_weapons(weapon, expected):
    actor = monk()
    assert build_weapon_profile(actor.derived, weapon, actor=actor)['magical'] is expected


@pytest.mark.parametrize('level,magical', [(5, False), (6, True)])
def test_martial_arts_snapshots_its_own_damage_and_origin(level, magical):
    actor = monk(level)
    profile = build_martial_arts_attack_derived(actor, actor.derived)['_weapon_profile']
    actor.level, actor.char_class = 20, 'Fighter'
    assert profile['magical'] is magical and profile['dice'] == '1d6+4'
    assert profile['ability'] == 'dex' and profile['attack_bonus'] == 7
    assert profile['unarmed'] and not profile['sneak_attack_eligible']
    assert '_weapon_profile' not in actor.derived


@pytest.mark.parametrize('origin,expected', [(True, True), (False, False), (None, None),
    ('false', None), (0, None)])
def test_authored_natural_attack_origin_survives_import_and_spawn(origin, expected):
    monster = _fill_monster_defaults({'name': 'Magic claw +9', 'hp': 50, 'cr': 2,
        'actions': [{'name': 'Magic claw +9', 'natural': True, 'magical': origin,
            'type': 'melee_attack', 'damage_dice': '1d8+4', 'attack_bonus': 9,
            'damage_type': 'slashing'}]})
    enemy = build_enemy_from_module(monster)
    action = available_enemy_actions(enemy)[0]
    profile = enemy_action_derived(enemy, action)['_weapon_profile']
    assert profile['magical'] is expected
    assert apply_damage_with_resistance(9, 'slashing', ['nonmagical_slashing'], [],
        magical=profile['magical']) == (4 if expected is False else 9)


def test_estimated_legacy_monster_attack_is_not_proven_nonmagical():
    enemy = build_enemy_from_module(_fill_monster_defaults({'name': 'Legacy beast'}))
    profile = enemy_action_derived(enemy, available_enemy_actions(enemy)[0])['_weapon_profile']
    assert profile['magical'] is None
