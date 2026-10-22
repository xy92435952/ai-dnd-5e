from copy import deepcopy

import pytest

from services.combat_ai_options import build_decision_options


@pytest.mark.parametrize('mode,expected', [('normal', True), ('short_route', True), ('hidden', False),
    ('wall', False), ('occupied', False), ('huge', False), ('empty', False), ('unlearned', False)])
def test_pushing_candidate_requires_visible_enemy_and_available_displacement(mode, expected):
    actor = {'id': 'fighter', 'name': 'Fighter', 'char_class': 'Fighter', 'subclass': 'Battle Master',
        'level': 10, 'hp_current': 30, 'derived': {'hp_max': 30, 'speed': 30},
        'equipment': {'weapons': [{'name': 'Longsword', 'equipped': True}]},
        'class_resources': {'superiority_dice_remaining': 0 if mode == 'empty' else 3,
            'maneuvers_known': [] if mode == 'unlearned' else ['pushing']}}
    target = {'id': 'target', 'name': 'Target', 'hp_current': 50,
        'size': 'Huge' if mode == 'huge' else 'Medium', 'conditions': ['hidden'] if mode == 'hidden' else []}
    positions = {'fighter': {'x': 5, 'y': 5}, 'target': {'x': 6, 'y': 5}}
    if mode == 'occupied': positions['blocker'] = {'x': 7, 'y': 5}
    grid = {'7_5': 'wall'} if mode == 'wall' else {'8_5': 'wall'} if mode == 'short_route' else {}
    data = {'actor': actor, 'actor_is_enemy': False, 'all_characters': [actor], 'all_enemies': [target],
        'positions': positions, 'grid_data': grid}
    before = deepcopy(data)
    plans = build_decision_options(**data)
    assert any(plan.get('attack_maneuver') == 'pushing' for plan in plans) is expected
    assert data == before
