from copy import deepcopy

import pytest

from services.combat_ai_options import build_decision_options, select_decision


def options(second=None, *, second_point=None, conditions=None):
    caster = {'id': 'caster', 'name': 'Caster', 'hp_current': 20, 'hp_max': 20,
        'char_class': 'Wizard', 'level': 5, 'cantrips': ['Acid Splash'],
        'conditions': conditions or [], 'derived': {'speed': 30}, 'spell_slots': {}}
    target = {'id': 'one', 'hp_current': 20, 'conditions': []}
    other = {'id': 'two', 'hp_current': 20, 'conditions': [], **(second or {})}
    rows = build_decision_options(actor=caster, actor_is_enemy=True,
        all_characters=[target, other], all_enemies=[caster],
        positions={'caster': {'x': 0, 'y': 0}, 'one': {'x': 12, 'y': 0},
                   'two': second_point or {'x': 12, 'y': 1}})
    return [row for row in rows if row['action_type'] == 'spell']


def test_ai_pair_uses_two_visible_adjacent_targets_and_model_cannot_replace_them():
    rows = options()
    assert len(rows) == 2
    assert all(set(row['_acid_targets']) == {'one', 'two'} for row in rows)
    saved = deepcopy(rows[0])
    choice = select_decision(rows, {'option_id': rows[0]['option_id'],
                                  '_acid_targets': ['invented'], 'target_id': 'invented'})
    assert choice['_acid_targets'] == saved['_acid_targets']
    assert choice['target_id'] == saved['target_id']


@pytest.mark.parametrize('second,point', [
    ({'conditions': ['invisible']}, None),
    ({'hp_current': 0}, None),
    ({'class_resources': {'banishment': {'status': 'active', 'combat_id': 'battle', 'cast_id': 'cast'}}}, None),
    ({'class_resources': {'current_plane': 'other'}}, None),
    ({}, {'x': 13, 'y': 0}),
    ({}, {'x': 12, 'y': 3}),
])
def test_ai_keeps_one_target_when_second_is_ineligible(second, point):
    rows = options(second, second_point=point)
    first = next(row for row in rows if row['target_id'] == 'one')
    assert first['_acid_targets'] == ['one']
    if second or point['x'] > 12:
        assert len(rows) == 1


def test_blinded_ai_has_no_acid_candidate():
    assert options(conditions=['blinded']) == []
