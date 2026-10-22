from copy import deepcopy

from services.combat_ai_options import build_decision_options, public_options, select_decision


def options(*, far=False, remaining=3, ranged=False):
    actor = {'id': 'fighter', 'name': 'Fighter', 'char_class': 'Fighter', 'subclass': 'Battle Master',
        'level': 10, 'hp_current': 40, 'derived': {'hp_max': 40, 'base_speed': 30},
        'equipment': {'weapons': [{'name': 'Longbow' if ranged else 'Longsword', 'equipped': True,
            'type': 'ranged' if ranged else 'melee'}]},
        'class_resources': {'superiority_dice_remaining': remaining,
            'maneuvers_known': ['precision', 'lunging', 'trip', 'goading', 'menacing', 'distracting', 'disarm']}}
    target = {'id': 'enemy', 'name': 'Enemy', 'hp_current': 50, 'derived': {'hp_max': 50},
        'equipment': {'weapons': [{'name': 'Longsword', 'equipped': True}]}}
    before = deepcopy((actor, target))
    plans = build_decision_options(actor=actor, actor_is_enemy=False, all_characters=[actor],
        all_enemies=[target], positions={'fighter': {'x': 5, 'y': 5}, 'enemy': {'x': 7 if far else 6, 'y': 5}})
    assert (actor, target) == before
    return plans


def test_candidate_menu_keeps_plain_attack_and_binds_maneuvers_to_server_data():
    plans = options()
    names = {p.get('attack_maneuver') for p in plans if p['action_type'] == 'attack'}
    assert names == {None, 'precision', 'trip', 'goading', 'menacing', 'distracting', 'disarm'}
    assert len(plans) <= 12
    public = public_options(plans)
    assert all(not key.startswith('_') for p in public for key in p)
    plain = next(p for p in plans if p['action_type'] == 'attack' and not p.get('attack_maneuver'))
    chosen = select_decision(plans, {'option_id': plain['option_id'], 'attack_maneuver': 'lunging', 'target_id': 'other'})
    assert not chosen.get('attack_maneuver') and chosen['target_id'] == 'enemy'


def test_reach_ranged_and_resource_constraints_shape_maneuver_plans():
    assert any(p.get('attack_maneuver') == 'lunging' and not p['move_first'] for p in options(far=True))
    assert all(not p.get('attack_maneuver') for p in options(remaining=0))
    assert all(p.get('attack_maneuver') not in {'lunging', 'trip'} for p in options(far=True, ranged=True))
