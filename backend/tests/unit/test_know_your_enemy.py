from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from schemas.gameplay import CreatureStatistics
from services.know_your_enemy_service import values_for


def test_monster_hit_dice_are_not_class_levels_and_temporary_hp_is_excluded():
    monster = {'ability_scores': {'str': 19}, 'hp_current': 25, 'level': 8, 'derived': {'ac': 15},
        'class_resources': {'temporary_hp': 20}}
    values = values_for({'actor': monster})
    assert values['class_levels'] == values['fighter_levels'] == 0
    assert values['hp_current'] == 25 and values['str'] == 19
    assert values['dex'] is None


def test_wild_shape_physical_statistics_use_current_form_but_retain_class_levels():
    actor = SimpleNamespace(char_class='Druid', level=8, hp_current=40,
        ability_scores={'str': 8, 'dex': 12, 'con': 12}, derived={'ac': 12},
        class_resources={'wild_shape_active': 'Bear', 'wild_shape_hp': 9}, conditions=[])
    values = values_for({'actor': actor})
    assert values == {'str': 19, 'dex': 10, 'con': 16, 'hp_current': 9, 'ac': 11,
        'class_levels': 8, 'fighter_levels': 0}


def test_unrecorded_npc_class_levels_differ_from_authored_zero():
    assert values_for({'actor': None, 'statistics': {}})['class_levels'] is None
    assert values_for({'actor': None, 'statistics': {'class_levels': {}}})['class_levels'] == 0


def test_incomplete_legacy_enemy_data_remains_unknown_instead_of_inventing_values():
    values = values_for({'actor': {'ability_scores': {'str': 'large'}, 'derived': {'ac': None},
        'class_levels': {'Fighter': None}, 'hp_current': False}})
    assert all(value is None for value in values.values())


@pytest.mark.parametrize('subclass', ['Battle Master', '战斗大师', '战争大师'])
@pytest.mark.parametrize('level,enabled', [(6, False), (7, True), (20, True)])
def test_observation_feature_unlocks_at_seventh_fighter_level(subclass, level, enabled):
    from services.dnd_rules import calc_derived
    derived = calc_derived('Fighter', level, dict(str=16, dex=14, con=12, int=10, wis=10, cha=10), subclass)
    assert derived['subclass_effects']['know_your_enemy'] is enabled


@pytest.mark.parametrize('data', [{'ability_scores': {'str': 31}}, {'ac': -1}, {'hp_current': -1},
    {'class_levels': {'Fighter': -1}}, {'class_levels': {'Wizard': 21}}])
def test_authored_statistics_validate_ranges(data):
    with pytest.raises(ValidationError): CreatureStatistics.model_validate(data)
