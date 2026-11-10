"""Poison damage, poisoned immunity and ingested antitoxin remain distinct."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from services.combat_condition_immunity_service import is_condition_immune
from services.item_effects import apply_item_effect


def actor(**updates):
    values = dict(id='poison-actor', race='Human', hp_current=20, conditions=[],
                  condition_durations={}, class_resources={}, derived={})
    values.update(updates)
    return SimpleNamespace(**values)


def drink(target):
    return apply_item_effect(actor=target, item_name='Antitoxin',
        item_data={'consumable': True, 'effect': 'antitoxin'})


@pytest.mark.parametrize('immunities,condition_immunities,expected', [
    (['poison'], [], False),
    (['poisoned'], [], True),
    (['poison'], ['poisoned'], True),
    ([], ['poison'], True),
])
def test_poison_damage_immunity_is_not_poisoned_immunity(immunities, condition_immunities, expected):
    assert is_condition_immune({'immunities': immunities,
        'condition_immunities': condition_immunities}, 'poisoned') is expected


def test_antitoxin_does_not_cure_existing_poison_and_has_real_duration():
    target = actor(conditions=['poisoned'], condition_durations={'poisoned': 3})
    result = drink(target)
    assert 'poisoned' in target.conditions
    assert target.condition_durations['poisoned'] == 3
    assert 'removed_condition' not in result
    from services.poison_save_advantage_service import poison_save_advantage_sources
    assert poison_save_advantage_sources(target) == ['antitoxin']
    assert target.condition_durations['antitoxin']['rounds'] == 600
    assert target.condition_durations['antitoxin']['source_type'] == 'item'


@pytest.mark.parametrize('creature_type', ['undead', 'construct'])
def test_antitoxin_has_no_benefit_to_undead_or_construct(creature_type):
    target = actor(creature_type=creature_type, conditions=['poisoned'])
    result = drink(target)
    assert target.conditions == ['poisoned']
    assert result['benefit_applied'] is False
    assert 'antitoxin' not in target.condition_durations


@pytest.mark.parametrize('race,expected', [
    ('Dwarf', ['dwarven_resilience']),
    ('山地矮人', ['dwarven_resilience']),
    ('Stout Halfling', ['stout_resilience']),
    ('Halfling', []),
    ('Human', []),
])
def test_poison_save_advantage_uses_real_race_not_derived(race, expected):
    from services.poison_save_advantage_service import poison_save_advantage_sources
    target = actor(race=race, derived={'race':'Dwarf', 'poison_save_advantage':True,
        'traits':['Dwarven Resilience'], 'resistances':['poison']})
    before = deepcopy(vars(target))
    assert poison_save_advantage_sources(target) == expected
    assert vars(target) == before


def test_antitoxin_real_elapsed_time_expires_and_cannot_be_restored_by_label():
    from services.combat_condition_duration_service import tick_character_conditions
    from services.poison_save_advantage_service import poison_save_advantage_sources
    target = actor()
    drink(target)
    tick_character_conditions(target, elapsed_rounds=599, turn_end=False)
    assert target.condition_durations['antitoxin']['rounds'] == 1
    assert poison_save_advantage_sources(target) == ['antitoxin']
    tick_character_conditions(target, elapsed_rounds=1, turn_end=False)
    assert poison_save_advantage_sources(target) == []
    target.conditions.append('antitoxin')
    target.condition_durations['antitoxin'] = 600
    assert poison_save_advantage_sources(target) == []


def test_antitoxin_turn_and_final_boundary_share_one_period():
    from services.combat_condition_duration_service import tick_character_conditions
    from services.poison_save_advantage_service import advance_antitoxin_boundary
    target = actor()
    drink(target)
    tick_character_conditions(target, period='combat:one:1')
    assert target.condition_durations['antitoxin']['rounds'] == 599
    advance_antitoxin_boundary(target, elapsed_rounds=1, period='combat:one:1')
    assert target.condition_durations['antitoxin']['rounds'] == 599
    advance_antitoxin_boundary(target, elapsed_rounds=1, period='combat:one:2')
    assert target.condition_durations['antitoxin']['rounds'] == 598
    advance_antitoxin_boundary(target, elapsed_rounds=1, period='combat:one:2')
    assert target.condition_durations['antitoxin']['rounds'] == 598
