"""A capable hostile observer must actually see the adjacent ranged caster."""
import pytest

from services.combat_attack_modifier_service import ranged_close_penalty
from services.dnd_rules import calc_derived


@pytest.mark.parametrize('case,expected', [
    ('visible', True), ('far', False), ('raised', False), ('dead', False), ('incapacitated', False),
    ('unconscious', False), ('blinded', False), ('invisible', False), ('wall', False),
    ('other_plane', False), ('crossbow_expert', False), ('blindsight', True),
])
def test_only_capable_nearby_hostile_observers_impose_penalty(case, expected):
    caster = {'id': 'caster', 'hp_current': 20}
    hostile = {'id': 'foe', 'hp_current': 20}
    positions = {'caster': {'x': 5, 'y': 5}, 'foe': {'x': 6, 'y': 5}}
    grid, derived = {}, {}
    if case == 'far': positions['foe']['x'] = 7
    if case == 'raised': positions['foe']['z'] = 6
    if case == 'dead': hostile['hp_current'] = 0
    if case in {'incapacitated', 'unconscious', 'blinded'}: hostile['conditions'] = [case]
    if case in {'invisible', 'blindsight'}: caster['conditions'] = ['invisible']
    if case == 'blindsight': hostile['derived'] = {'blindsight': 10}
    if case == 'wall': grid['6_5'] = 'wall'
    if case == 'other_plane': hostile['class_resources'] = {'current_plane': 'ethereal'}
    if case == 'crossbow_expert':
        derived = calc_derived('Fighter', 10, {'str': 16, 'dex': 14, 'con': 14, 'int': 12, 'wis': 10, 'cha': 10},
            feats=[{'name': 'Crossbow Expert'}])
    assert ranged_close_penalty(caster, [hostile], positions, grid, derived) is expected
