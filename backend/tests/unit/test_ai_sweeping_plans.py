from copy import deepcopy

import pytest

from services.combat_ai_options import build_decision_options


@pytest.mark.parametrize('mode,expected', [('normal', True), ('approach', True), ('reach', True),
    ('out_of_reach', False), ('not_adjacent', False), ('ranged', False), ('hidden', False),
    ('dead', False), ('blinded', False), ('empty', False), ('other_plane', False)])
def test_sweep_candidate_observes_visible_cluster_and_actual_weapon_reach(mode, expected):
    actor = {'id': 'ally', 'name': 'Ally', 'char_class': 'Fighter', 'subclass': 'Battle Master',
        'level': 10, 'hp_current': 30, 'derived': {'hp_max': 30, 'speed': 30},
        'equipment': {'weapons': [{'name': 'Glaive' if mode == 'reach' else 'Longbow' if mode == 'ranged' else 'Longsword',
            'equipped': True, 'ammo': 10}]},
        'class_resources': {'superiority_dice_remaining': 0 if mode == 'empty' else 3, 'maneuvers_known': ['sweeping']}}
    if mode == 'blinded': actor['conditions'] = ['blinded']
    primary = {'id': 'primary', 'name': 'Primary', 'hp_current': 20}
    second = {'id': 'second', 'name': 'Second', 'hp_current': 0 if mode == 'dead' else 20}
    if mode == 'hidden': second['conditions'] = ['invisible']
    if mode == 'other_plane': second['class_resources'] = {'current_plane': 'ethereal'}
    positions = {'ally': {'x': 2 if mode == 'approach' else 5, 'y': 5},
        'primary': {'x': 6, 'y': 5}, 'second': {'x': 7 if mode in {'reach', 'out_of_reach'} else 6,
            'y': 8 if mode == 'not_adjacent' else 6}}
    data = {'actor': actor, 'actor_is_enemy': False, 'all_characters': [actor],
        'all_enemies': [primary, second], 'positions': positions}
    before = deepcopy(data)
    plans = build_decision_options(**data)
    assert any(plan.get('attack_maneuver') == 'sweeping' and plan['target_id'] == 'primary'
        and plan['maneuver_target_id'] == 'second' for plan in plans) is expected
    assert data == before and len(plans) <= 12
