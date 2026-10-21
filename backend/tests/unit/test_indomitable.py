from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from services.indomitable_service import indomitable_remaining, can_reroll_save, reroll_failed_save
from services.dnd_rules import get_class_resource_defaults
from services.character_leveling_service import _advance_class_resources


@pytest.mark.parametrize('level,maximum', [(8, 0), (9, 1), (12, 1), (13, 2), (16, 2), (17, 3), (20, 3)])
def test_indomitable_capacity_and_legacy_defaults(level, maximum):
    hero = SimpleNamespace(char_class='Fighter', level=level, class_resources={})
    assert indomitable_remaining(hero) == maximum
    assert get_class_resource_defaults('Fighter', level).get('indomitable_remaining', 0) == maximum
    hero.class_resources = {'indomitable_remaining': 999}
    assert indomitable_remaining(hero) == maximum
    hero.char_class = 'Wizard'
    assert indomitable_remaining(hero) == 0


def test_level_up_only_adds_new_capacity_without_refilling_spent_uses():
    value = _advance_class_resources(current_resources={'indomitable_remaining': 0},
        old_defaults=get_class_resource_defaults('Fighter', 12), new_defaults=get_class_resource_defaults('Fighter', 13))
    assert value['indomitable_remaining'] == 1


@pytest.mark.parametrize('advantage,disadvantage,rolls,chosen', [(False, False, [1], 1),
    (True, False, [19], 19), (False, True, [19], 9), (True, True, [6], 6)])
def test_reroll_keeps_modifiers_and_uses_new_result_even_if_worse(advantage, disadvantage, rolls, chosen):
    hero = SimpleNamespace(char_class='Fighter', level=13, class_resources={'indomitable_remaining': 2})
    values = iter(rolls)
    initial = {'d20': 8, 'other_roll': 2 if advantage else 9, 'total': 13, 'dc': 16,
        'success': False, 'advantage': advantage, 'disadvantage': disadvantage}
    result = reroll_failed_save(hero, initial, roller=lambda _: {'total': next(values)})
    assert result['d20'] == chosen and result['total'] == chosen + 5
    assert result['success'] == (chosen + 5 >= 16)
    assert hero.class_resources['indomitable_remaining'] == 1
    assert not can_reroll_save(hero, result)
    assert initial['d20'] == 8 and 'indomitable' not in initial


def test_auto_failure_and_success_cannot_consume_a_charge():
    hero = SimpleNamespace(char_class='Fighter', level=9, class_resources={})
    for save in ({'d20': 2, 'total': 2, 'success': False, 'auto_fail': True}, {'d20': 17, 'total': 17, 'success': True}):
        with pytest.raises(HTTPException):
            reroll_failed_save(hero, save)
        assert hero.class_resources == {}


def test_death_save_natural_one_remains_failure_even_when_bardic_bonus_reaches_ten():
    hero = SimpleNamespace(char_class='Fighter', level=9, class_resources={})
    initial = {'d20': 1, 'total': 11, 'success': True, 'bardic_inspiration': {'roll': 10}}
    assert can_reroll_save(hero, initial, death_save=True)
    result = reroll_failed_save(hero, initial, death_save=True, roller=lambda _: {'total': 20})
    assert result['success'] and result['d20'] == 20
    assert result['bardic_inspiration']['total_before'] == 20
