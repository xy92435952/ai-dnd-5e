from copy import deepcopy

import pytest

from services.combat_ai_options import build_decision_options, select_decision


@pytest.mark.parametrize('mode,expected', [('available', True), ('healthy', False),
    ('temporary', False), ('unconscious', False), ('unaware', False), ('empty', False),
    ('unknown', False), ('bonus_used', False)])
def test_rally_candidates_preserve_action_and_do_not_mutate_resources(mode, expected):
    actor = {'id': 'fighter', 'name': 'Fighter', 'char_class': 'Fighter', 'subclass': 'Battle Master',
        'level': 10, 'hp_current': 40, 'derived': {'hp_max': 40, 'base_speed': 30},
        'equipment': {'weapons': [{'name': 'Longsword', 'equipped': True}]},
        'class_resources': {'superiority_dice_remaining': 0 if mode == 'empty' else 3,
            'maneuvers_known': [] if mode == 'unknown' else ['rally']},
        'turn_state': {'bonus_action_used': mode == 'bonus_used'}}
    friend = {'id': 'ally', 'name': 'Ally', 'hp_current': 30 if mode == 'healthy' else 0 if mode == 'unconscious' else 10,
        'hp_max': 30, 'conditions': ['blinded', 'deafened'] if mode == 'unaware' else [],
        'temporary_hp': 4 if mode == 'temporary' else 0}
    target = {'id': 'enemy', 'name': 'Enemy', 'hp_current': 50}
    before = deepcopy((actor, friend, target))
    plans = build_decision_options(actor=actor, actor_is_enemy=False, all_characters=[actor, friend],
        all_enemies=[target], positions={'fighter': {'x': 5, 'y': 5},
            'ally': {'x': 5, 'y': 6}, 'enemy': {'x': 6, 'y': 5}})
    assert (actor, friend, target) == before
    rally = [plan for plan in plans if plan.get('bonus_maneuver') == 'rally']
    assert bool(rally) == expected
    assert any(plan['action_type'] == 'attack' and not plan.get('bonus_maneuver') for plan in plans)
    assert len(plans) <= 12
    if rally:
        assert {'attack', 'dodge'} <= {plan['action_type'] for plan in rally}
        selected = select_decision(plans, {'option_id': rally[0]['option_id'], 'bonus_target_id': 'enemy'})
        assert selected['bonus_target_id'] == 'ally'


@pytest.mark.parametrize('distance,bonus_used,allowed', [(1, False, True), (2, False, False), (1, True, False)])
def test_feint_candidates_require_five_feet_and_unused_bonus(distance, bonus_used, allowed):
    from services.combat_ai_maneuver_service import attack_plan_options
    actor = {'id': 'fighter', 'char_class': 'Fighter', 'subclass': 'Battle Master', 'level': 10,
        'class_resources': {'superiority_dice_remaining': 3, 'maneuvers_known': ['feinting']},
        'turn_state': {'bonus_action_used': bonus_used}}
    plans = attack_plan_options(actor, {'id': 'enemy'}, is_ranged=False, distance=distance)
    assert bool(plans) == allowed
