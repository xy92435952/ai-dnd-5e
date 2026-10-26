from copy import deepcopy

import pytest

from services.combat_ai_options import build_decision_options, select_decision


@pytest.mark.parametrize('mode,eligible', [('normal', True), ('ranged', True), ('both', True),
    ('source_far', True), ('used', False), ('incapacitated', False), ('dead', False),
    ('unperceived', False), ('other_plane', False), ('target_plane', False),
    ('not_in_combat', False), ('no_dice', False), ('bonus_used', False), ('unknown', False),
    ('no_ammo', False), ('out_of_range', False), ('source_absent', False), ('ally_absent', False), ('target_absent', False)])
def test_commanders_candidates_bind_actual_weapon_and_resources(mode, eligible):
    actor = {'id': 'ai', 'name': 'AI', 'char_class': 'Fighter', 'subclass': 'Battle Master', 'level': 10,
        'hp_current': 40, 'derived': {'hp_max': 40}, 'turn_state': {},
        'equipment': {'weapons': [{'name': 'Longsword', 'equipped': True}]},
        'class_resources': {'superiority_dice_remaining': 2, 'maneuvers_known': ['commanders']}}
    friend = {'id': 'friend', 'name': 'Friend', 'hp_current': 20, 'derived': {'hp_max': 40},
        'equipment': {'weapons': [{'name': 'Longsword', 'equipped': True}]}}
    target = {'id': 'enemy', 'name': 'Enemy', 'hp_current': 100, 'derived': {'hp_max': 100}}
    positions = {'ai': {'x': 5, 'y': 6}, 'friend': {'x': 5, 'y': 5}, 'enemy': {'x': 6, 'y': 5}}
    if mode.endswith('_absent'):
        absent = {'source_absent': actor, 'ally_absent': friend, 'target_absent': target}[mode]
        absent['class_resources'] = {**absent.get('class_resources', {}),
            'banishment': {'combat_id': 'combat', 'cast_id': 'saved-away', 'status': 'active'}}
    if mode in {'ranged', 'both', 'no_ammo'}:
        friend['equipment'] = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 0 if mode == 'no_ammo' else 10}]}
        if mode != 'both': positions['enemy'] = {'x': 9, 'y': 5}
    if mode == 'source_far': positions['ai'] = {'x': 1, 'y': 5}
    if mode == 'used': friend['turn_state'] = {'reaction_used': True}
    if mode == 'incapacitated': friend['conditions'] = [mode]
    if mode == 'dead': friend['hp_current'] = 0
    if mode == 'unperceived': friend['conditions'] = ['blinded', 'deafened']
    if mode == 'other_plane': friend['current_plane'] = 'ethereal'
    if mode == 'target_plane': target['current_plane'] = 'ethereal'
    if mode == 'not_in_combat': friend['in_combat'] = False
    if mode == 'no_dice': actor['class_resources']['superiority_dice_remaining'] = 0
    if mode == 'bonus_used': actor['turn_state']['bonus_action_used'] = True
    if mode == 'unknown': actor['class_resources']['maneuvers_known'] = []
    if mode == 'out_of_range': positions['enemy'] = {'x': 12, 'y': 5}
    before = deepcopy((actor, friend, target))
    plans = build_decision_options(actor=actor, actor_is_enemy=False, all_characters=[actor, friend],
        all_enemies=[target], positions=positions)
    offered = [entry for entry in plans if entry.get('attack_maneuver') == 'commanders']
    assert bool(offered) is eligible
    if offered:
        assert {entry['commanders_is_ranged'] for entry in offered} == ({False, True} if mode == 'both' else {mode == 'ranged'})
        chosen = select_decision(plans, {'option_id': offered[0]['option_id'], 'maneuver_target_id': 'enemy',
            'target_id': 'ai', 'commanders_is_ranged': not offered[0]['commanders_is_ranged'], '_maneuver_spent': True})
        assert chosen['maneuver_target_id'] == 'friend' and chosen['target_id'] == 'enemy'
        assert chosen['commanders_is_ranged'] is offered[0]['commanders_is_ranged'] and '_maneuver_spent' not in chosen
    assert (actor, friend, target) == before
