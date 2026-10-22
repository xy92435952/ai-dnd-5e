from copy import deepcopy

import pytest

from services.combat_ai_options import build_decision_options, select_decision


@pytest.mark.parametrize('mode,eligible', [('normal', True), ('used', False), ('zero_speed', False),
    ('restrained', False), ('incapacitated', False), ('dead', False), ('unperceived', False),
    ('other_plane', False), ('not_in_combat', False), ('no_dice', False), ('unknown', False)])
def test_ai_candidates_bind_legal_beneficiary_and_ignore_model_fields(mode, eligible):
    actor = {'id': 'ai', 'name': 'AI', 'char_class': 'Fighter', 'subclass': 'Battle Master', 'level': 10,
        'hp_current': 40, 'derived': {'hp_max': 40}, 'turn_state': {'reaction_used': True},
        'equipment': {'weapons': [{'name': 'Longsword', 'equipped': True}]},
        'class_resources': {'superiority_dice_remaining': 2, 'maneuvers_known': ['maneuvering']}}
    friend = {'id': 'friend', 'name': 'Friend', 'hp_current': 20, 'derived': {'hp_max': 40, 'base_speed': 30}}
    target = {'id': 'enemy', 'name': 'Enemy', 'hp_current': 100, 'derived': {'hp_max': 100}}
    if mode == 'used': friend['turn_state'] = {'reaction_used': True}
    if mode == 'zero_speed': friend['derived']['base_speed'] = 0
    if mode in {'restrained', 'incapacitated'}: friend['conditions'] = [mode]
    if mode == 'dead': friend['hp_current'] = 0
    if mode == 'unperceived': friend['conditions'] = ['blinded', 'deafened']
    if mode == 'other_plane': friend['current_plane'] = 'ethereal'
    if mode == 'not_in_combat': friend['in_combat'] = False
    if mode == 'no_dice': actor['class_resources']['superiority_dice_remaining'] = 0
    if mode == 'unknown': actor['class_resources']['maneuvers_known'] = []
    before = deepcopy((actor, friend, target))
    plans = build_decision_options(actor=actor, actor_is_enemy=False, all_characters=[actor, friend],
        all_enemies=[target], positions={'ai': {'x': 5, 'y': 5}, 'friend': {'x': 4, 'y': 5}, 'enemy': {'x': 6, 'y': 5}})
    offered = [entry for entry in plans if entry.get('attack_maneuver') == 'maneuvering']
    assert bool(offered) is eligible
    if offered:
        assert offered[0]['maneuver_target_id'] == 'friend'
        chosen = select_decision(plans, {'option_id': offered[0]['option_id'], 'maneuver_target_id': 'enemy',
            '_last_attack': True, '_maneuver_spent': True, 'maneuver_move_path': [{'x': 99, 'y': 99}]})
        assert chosen['maneuver_target_id'] == 'friend' and '_last_attack' not in chosen
        assert '_maneuver_spent' not in chosen and 'maneuver_move_path' not in chosen
    assert (actor, friend, target) == before
