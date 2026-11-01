from copy import deepcopy

import pytest

from services.spell_material_definitions import ORDINARY_MATERIALS, item
from services.spell_material_provider_service import select_material_items
from services.spell_material_service import material_error, material_requirement, plan_spell_material, pay_spell_material


@pytest.mark.parametrize('name', ORDINARY_MATERIALS)
@pytest.mark.parametrize('provider', ['pouch', 'focus', 'actual'])
def test_complete_nonconsumed_providers_are_read_only_and_reusable(name, provider):
    requirement = material_requirement({'name_en': name})
    gear = ['Component Pouch'] if provider == 'pouch' else [{'name': 'Arcane Focus', 'held': True}]
    if provider == 'actual':
        gear = ([{'name': 'Unwelcome Token', 'distasteful_to': ['target']}]
                if requirement.get('targeted_material') else
                [{'name': group['names'][0], 'quantity': group['quantity']}
                 for group in requirement['item_sets'][0]])
    actor = {'char_class': 'Wizard', 'equipment': {'gear': gear, 'gold': 37}}
    if name == 'Resistance' and provider == 'focus':
        actor.update(char_class='Cleric', level=1)
        actor['equipment']['gear'] = [{'name': 'Holy Symbol', 'held': True}]
    before = deepcopy(actor)
    for _ in range(2):
        plan = plan_spell_material(actor, {'name_en': name}, target_ids=['target'])
        assert plan.requirement['consumed'] is False
        pay_spell_material(actor, plan)
    assert actor == before


@pytest.mark.parametrize('name', ORDINARY_MATERIALS)
def test_material_pouch_still_needs_access_even_with_war_caster(name):
    actor = {'char_class': 'Fighter', 'subclass': 'Eldritch Knight', 'level': 13, 'feats': ['War Caster'], 'equipment': {
        'weapons': [{'name': 'Dagger', 'equipped': True}], 'shield': {'name': 'Shield'}, 'gear': ['Component Pouch']}}
    assert '空手' in material_error(actor, {'name_en': name})


@pytest.mark.parametrize('gear,allowed', [
    (['Fur'], False), (['Glass Rod'], False), (['Arcane Focus'], False),
    (['Fur', 'Crystal Rod'], True), (['毛皮', '玻璃棒'], True), (['Fur', 'Amber Rod'], True),
    (['Fur', {'name': 'Glass Rod', 'quantity': 0}], False),
    (['Fur', {'name': 'Glass Rod', 'quantity': '1'}], False),
    (['Fur', {'name': 'Glass Rod', 'quantity': True}], False),
])
def test_lightning_needs_fur_and_one_of_three_rods(gear, allowed):
    assert (material_error({'char_class': 'Wizard', 'equipment': {'gear': gear}}, {'name_en': 'Lightning Bolt'}) is None) is allowed


@pytest.mark.parametrize('all_held', [False, True])
def test_holding_only_one_component_does_not_supply_the_other_with_full_hands(all_held):
    gear = [{'name': 'Fur', 'held': True}, {'name': 'Glass Rod', 'held': all_held}]
    actor = {'char_class': 'Fighter', 'level': 13,
        'equipment': {'gear': gear, **({} if all_held else {'shield': {'name': 'Shield'}})}}
    assert (material_error(actor, {'name_en': 'Lightning Bolt'}) is None) is all_held


@pytest.mark.parametrize('cls,name,focus,allowed', [
    ('Bard', 'Invisibility', 'Musical Instrument', True),
    ('Bard', 'Invisibility', 'Arcane Focus', False),
    ('Bard', 'Fireball', 'Musical Instrument', False),
    ('Warlock', 'Fly', 'Arcane Focus', True),
    ('Warlock', 'Fireball', 'Arcane Focus', False),
    ('Fighter', 'Fireball', 'Arcane Focus', False),
    ('Rogue', 'Invisibility', 'Arcane Focus', False),
    ('Sorcerer', 'Slow', 'Arcane Focus', True),
])
def test_focus_is_bound_to_reviewed_class_spell_pair(cls, name, focus, allowed):
    actor = {'char_class': cls, 'equipment': {'gear': [{'name': focus, 'held': True},
        {'name': 'Torch', 'held': True}]}}
    assert (material_error(actor, {'name_en': name}) is None) is allowed


def test_complete_sets_allocate_quantity_without_reusing_units_or_greedy_conflicts():
    # A two-piece requirement can span stacks; a single piece cannot count twice.
    sets = [[item('Lodestone', quantity=2)]]
    assert select_material_items(['Lodestone'], sets, hands=0) is None
    assert select_material_items(['Lodestone', 'Lodestone'], sets, hands=0) == [(0, 1), (1, 1)]
    assert select_material_items([{'name': 'Lodestone', 'quantity': 3}], sets, hands=0) == [(0, 2)]
    sets = [[item('Fur', 'Glass Rod'), item('Fur')]]
    assert select_material_items(['Fur'], sets, hands=0) is None
    assert select_material_items(['Fur', 'Glass Rod'], sets, hands=0) == [(0, 1), (1, 1)]


@pytest.mark.parametrize('gear', [
    [{'name': 'Fur', 'instance_id': 'one'}, {'name': 'Glass Rod', 'instance_id': 'one'}],
    [{'name': 'Fur', 'instance_id': 'one', 'quantity': 2}, 'Glass Rod'],
])
def test_duplicate_or_stacked_individual_id_cannot_satisfy_materials(gear):
    assert '施法物品' in material_error({'equipment': {'gear': gear}}, {'name_en': 'Lightning Bolt'})


def test_source_version_or_header_mismatch_is_never_silently_used(monkeypatch):
    assert material_requirement({'name_en': 'Fireball', 'rules_version': '5e_2024'}) is None
    assert material_requirement({'name_en': 'Fireball', 'level': 2}) is None
    monkeypatch.setitem(ORDINARY_MATERIALS['Fireball'], 'material_text', 'unreviewed')
    assert '来源不一致' in material_error({'equipment': {'gear': ['Component Pouch']}}, {'name_en': 'Fireball'})
