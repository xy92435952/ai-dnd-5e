from types import SimpleNamespace
import pytest
from services.battle_master_service import initial_maneuvers, known_maneuvers, maneuver_capacity
from services.character_leveling_service import _advance_maneuver_choices, CharacterLevelingError
from services.dnd_data import BATTLE_MASTER_MANEUVERS
from services.subclass_choice_service import preserve_learned_resources


@pytest.mark.parametrize('level,count', [(3, 3), (6, 3), (7, 5), (10, 7), (15, 9), (20, 9)])
def test_all_sixteen_choices_and_exact_starting_capacity(level, count):
    assert len(BATTLE_MASTER_MANEUVERS) == 16
    assert maneuver_capacity(level) == count
    selected = list(BATTLE_MASTER_MANEUVERS)[-count:]
    assert initial_maneuvers('Fighter', 'Battle Master', level, selected) == selected
    assert len(initial_maneuvers('Fighter', 'Battle Master', level)) == count
    for invalid in [[], selected[:-1], [selected[0]] * count, [*selected[:-1], 'unknown']]:
        with pytest.raises(ValueError):
            initial_maneuvers('Fighter', 'Battle Master', level, invalid)


def test_legacy_fallback_is_a_limited_known_list_and_empty_is_not_all_maneuvers():
    actor = {'char_class': 'Fighter', 'subclass': 'Battle Master', 'level': 3, 'class_resources': {}}
    assert known_maneuvers(actor) == ['precision', 'trip', 'disarm']
    actor['class_resources'] = {'maneuvers_known': [], 'maneuvers': ['rally']}
    assert known_maneuvers(actor) == []
    actor['class_resources'] = {'maneuvers': ['rally', 'feinting', 'lunging']}
    assert known_maneuvers(actor) == ['rally', 'feinting', 'lunging']
    assert preserve_learned_resources(SimpleNamespace(class_resources=actor['class_resources']), {})['maneuvers_known'] == known_maneuvers(actor)
    actor['char_class'] = 'Wizard'
    assert known_maneuvers(actor) == []


@pytest.mark.parametrize('next_level', [7, 10, 15])
def test_learning_two_and_replacing_one_does_not_reset_other_choices(next_level):
    prior = list(BATTLE_MASTER_MANEUVERS)[:maneuver_capacity(next_level - 1)]
    resources = {'superiority_dice_remaining': 2, 'maneuvers_known': prior, 'feature_choices': {'student_of_war_tool': 'weaver'}}
    result = _advance_maneuver_choices(cls_key='Fighter', subclass='Battle Master', old_level=next_level - 1,
        new_level=next_level, current_resources=resources, maneuver_choices=['rally', 'maneuvering'],
        replacement={'old_maneuver': 'trip', 'new_maneuver': 'feinting'})['class_resources']
    assert result['maneuvers_known'] == [*['feinting' if name == 'trip' else name for name in prior], 'rally', 'maneuvering']
    assert len(result['maneuvers_known']) == maneuver_capacity(next_level)
    assert resources['maneuvers_known'] == prior and result['superiority_dice_remaining'] == 2


@pytest.mark.parametrize('level,old,new,learn', [(4, 'trip', 'rally', []), (8, 'trip', 'rally', []),
    (7, 'unknown', 'rally', ['feinting', 'lunging']), (7, 'trip', 'precision', ['feinting', 'lunging']),
    (7, 'trip', 'rally', ['rally', 'lunging']), (7, 'trip', 'unknown', ['feinting', 'lunging']),
    (7, 'trip', 'rally', ['feinting', 'feinting'])])
def test_replacement_rejects_wrong_level_or_unknown_duplicate_choices(level, old, new, learn):
    with pytest.raises(CharacterLevelingError):
        _advance_maneuver_choices(cls_key='Fighter', subclass='Battle Master', old_level=level - 1,
            new_level=level, current_resources={'maneuvers_known': ['precision', 'trip', 'disarm']},
            maneuver_choices=learn, replacement={'old_maneuver': old, 'new_maneuver': new})
