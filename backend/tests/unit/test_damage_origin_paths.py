"""Authored provenance reaches terrain and special abilities without guessing."""
from copy import deepcopy

import pytest

from services.combat_damage_origin_service import damage_origin_fields
from services.combat_hazard_service import describe_movement_hazard, apply_hazard_damage_to_enemy
from services.combat_recharge_service import normalize_recharge_abilities
from services.encounter_template_service import _hazard_dict


@pytest.mark.parametrize('origin', [False, True, None, 'false', 0])
def test_authored_hazard_and_recharge_keep_only_boolean_origin(origin):
    authored = {'name': 'Physical-sounding magic spikes', 'damage_dice': '1d10',
        'damage_type': 'piercing', 'magical': origin, 'threshold': 5}
    hazard = _hazard_dict(authored)
    actual = describe_movement_hazard({'2_2': {'type': 'hazard', **hazard}}, {'x': 2, 'y': 2})
    ability = normalize_recharge_abilities({'actions': [authored]})[0]
    expected = {'magical': origin} if isinstance(origin, bool) else {}
    assert damage_origin_fields(actual) == damage_origin_fields(ability) == expected
    assert ('magical' in actual) == isinstance(origin, bool)


@pytest.mark.parametrize('cell,count,expected', [
    ('hazard', 1, False), ('hazard', 2, None),
    ({'type': 'hazard'}, 1, None), ({'type': 'hazard', 'magical': True}, 1, True),
])
def test_unrelated_template_cannot_classify_authored_cell(cell, count, expected):
    template = {'name': 'Spikes', 'damage_type': 'piercing', 'magical': False}
    result = describe_movement_hazard({'2_2': cell,
        '_encounter_template': {'hazards': [deepcopy(template) for _ in range(count)]}}, {'x': 2, 'y': 2})
    assert result.get('magical') is expected


@pytest.mark.parametrize('origin,expected', [(False, 4), (True, 9), (None, 9)])
def test_enemy_condition_resistance_applies_to_hazard(origin, expected):
    enemy = {'id': 'stone', 'name': 'Stone', 'hp_current': 30, 'conditions': ['stoneskin'],
        'derived': {'hp_max': 30}}
    result = apply_hazard_damage_to_enemy(enemy, {'triggered': True, 'rolled_damage': 9,
        'damage_type': 'piercing', **damage_origin_fields({'magical': origin})})
    assert result['final_damage'] == expected and enemy['hp_current'] == 30 - expected
    assert bool(result.get('damage_resolution_components')) is (origin is None)
