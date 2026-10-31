from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from services.spell_material_service import (plan_spell_material, pay_spell_material,
    material_requirement, material_receipt, material_error)
from services.spell_service import SPELL_REGISTRY
from services.rule_support_service import with_spell_support, spell_admission_error

MAGE = {'name_en': 'Mage Armor'}
STONE = {'name_en': 'Stoneskin'}


@pytest.mark.parametrize('cls,item,allowed', [
    ('Fighter', 'Component Pouch', True), ('Rogue', '材料包', True),
    ('Fighter', 'Arcane Focus', False), ('Rogue', '奥术法器', False),
    ('Wizard', 'Arcane Focus', False), ('法师', '奥术法器', False),
    ('术士', {'name':'Arcane Focus','held':True}, True), ('Fighter', '鞣制皮革', True),
    ('Wizard', 'Leather', False), ('Fighter', 'Cured Leather', True),
])
def test_ordinary_material_substitution_is_class_bound_and_read_only(cls, item, allowed):
    caster = {'char_class': cls, 'equipment': {'gear': [item], 'gold': 100}}
    before = deepcopy(caster)
    assert (material_error(caster, MAGE) is None) is allowed
    if allowed:
        plan = plan_spell_material(caster, MAGE)
        pay_spell_material(caster, plan)
        assert material_receipt(plan)['consumed'] is False
    assert caster == before


@pytest.mark.parametrize('quantity', [0, -1, True, '1', None])
def test_invalid_quantity_is_not_a_component(quantity):
    caster = {'equipment': {'gear': [{'name': 'Component Pouch', 'quantity': quantity}]}}
    assert '材料' in material_error(caster, MAGE)


@pytest.mark.parametrize('equipment', [{'gear': 'Component Pouch'}, ['Component Pouch']])
def test_malformed_inventory_is_a_recoverable_error(equipment):
    with pytest.raises(HTTPException) as exc:
        plan_spell_material({'equipment': equipment}, MAGE)
    assert exc.value.status_code == 409


@pytest.mark.parametrize('gear', [[], ['Component Pouch'], ['Arcane Focus'], ['Diamond'],
    [{'name': 'Diamond Dust (100 gp)', 'quantity': 0}]])
def test_priced_material_never_auto_buys_or_accepts_a_focus(gear):
    caster = {'char_class': 'Wizard', 'equipment': {'gear': gear, 'gold': 9999}}
    before = deepcopy(caster)
    assert '金币、材料包与法器不能替代' in material_error(caster, STONE)
    assert caster == before


@pytest.mark.parametrize('object_caster', [False, True])
@pytest.mark.parametrize('item,remaining', [
    ('Diamond Dust (100 gp)', []),
    ({'name': 'Diamond Dust (100 gp)', 'quantity': 1}, []),
    ({'name': 'Diamond Dust (100 gp)', 'quantity': 3, 'note': 'sealed'},
     [{'name': 'Diamond Dust (100 gp)', 'quantity': 2, 'note': 'sealed'}])])
def test_cost_plan_only_consumes_one_unit_when_applied(object_caster, item, remaining):
    equipment = {'gear': [deepcopy(item), 'Rope'], 'gold': 77}
    caster = SimpleNamespace(equipment=equipment) if object_caster else {'equipment': equipment}
    plan = plan_spell_material(caster, STONE)
    assert equipment['gear'][0] == item  # planning does not reserve or write
    pay_spell_material(caster, plan)
    actual = caster.equipment if object_caster else caster['equipment']
    assert actual == {'gear': [*remaining, 'Rope'], 'gold': 77}
    assert material_receipt(plan)['cost_gp'] == 100
    with pytest.raises(HTTPException) as exc:
        pay_spell_material(caster, plan)
    assert exc.value.status_code == 409


def test_stale_plan_cannot_spend_a_changed_inventory():
    caster = {'equipment': {'gear': ['Diamond Dust (100 gp)']}}
    plan = plan_spell_material(caster, STONE)
    caster['equipment']['gear'].append('Rope')
    before = deepcopy(caster)
    with pytest.raises(HTTPException):
        pay_spell_material(caster, plan)
    assert caster == before


def test_metadata_is_independent_and_does_not_enable_an_unsupported_spell():
    assert material_requirement({'name_en': 'Unknown'}) is None
    assert with_spell_support('火球术', {'name_en': 'Fireball'})['material_component']['version'] == 2
    stone = next((name, spell) for name, spell in SPELL_REGISTRY.items()
                 if spell.get('name_en') == 'Stoneskin')
    assert spell_admission_error(*stone)
    exported = with_spell_support(*stone)
    assert exported['material_component']['cost_gp'] == 100
    exported['material_component']['items'].clear()
    assert material_requirement(STONE)['items']
