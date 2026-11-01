from copy import deepcopy
import pytest
from fastapi import HTTPException

from services.spell_compound_material_definitions import COMPOUND_MATERIALS
from services.spell_material_service import material_error, material_requirement, material_receipt, plan_spell_material, pay_spell_material
from services.spell_priced_material_service import descriptor
from services.spell_material_provider_service import quantity
from tests.unit.test_priced_spell_materials import caster, material, spell


def chest_pair():
    return [material('exquisite_chest', 500000, instance_id='large-chest', exquisite=True,
                     dimensions_ft=[3, 2, 2], rare_materials=['gold', 'ivory']),
            material('chest_replica', 5000, instance_id='small-chest', replica_of='large-chest',
                     size='Tiny', rare_materials=['ivory', 'gold'])]


def recipe(name):
    return {
        'Find Familiar': [material('charcoal', 350), material('incense', 400), material('herbs', 500),
                          material('brass_brazier', 1000, burning=True, instance_id='brazier')],
        'Glyph of Warding': [material('incense', 25, quantity=2), material('diamond_dust', 22000)],
        'Magic Circle': [material('silver_dust', 4000), material('iron_dust', 8000)],
        'Magic Mouth': [material('honeycomb', 2, quantity=2), material('jade_dust', 1250)],
        'Protection from Evil and Good': [material('silver_dust', 0, quantity=3), material('iron_dust', 0, quantity=2)],
        'Secret Chest': chest_pair(),
    }[name]


def value(gear, kinds):
    return sum(descriptor(item)[1] * quantity(item) for item in gear if descriptor(item)[0] in kinds)


@pytest.mark.parametrize('name', list(COMPOUND_MATERIALS))
def test_complete_recipe_preview_is_pure_payment_preserves_gold_and_sources(name):
    actor = caster(*recipe(name), 'Rope')
    before = deepcopy(actor)
    plan = plan_spell_material(actor, spell(name))
    assert actor == before
    receipt = material_receipt(plan)
    assert receipt['version'] == 2 and 'index' not in str(receipt)
    assert plan.requirement['version'] == 4
    pay_spell_material(actor, plan)
    assert actor['equipment']['gold'] == 777 and 'Rope' in actor['equipment']['gear']
    if name == 'Secret Chest':
        assert actor == before
        assert [x['instance_id'] for x in receipt['items']] == ['large-chest', 'small-chest']
        assert not any(x['consumed'] for x in receipt['items'])
    else:
        assert actor != before
        with pytest.raises(HTTPException):
            pay_spell_material(actor, plan)


@pytest.mark.parametrize('name', list(COMPOUND_MATERIALS))
@pytest.mark.parametrize('substitute', ['Component Pouch', {'name': 'Arcane Focus', 'held': True}, None])
def test_generic_provider_or_gold_does_not_replace_consumed_or_priced_recipe(name, substitute):
    actor = caster(*([substitute] if substitute else []))
    actor['equipment']['gold'] = 999999
    before = deepcopy(actor)
    assert material_error(actor, spell(name))
    assert actor == before


@pytest.mark.parametrize('name', list(COMPOUND_MATERIALS))
def test_missing_any_mandatory_physical_part_does_not_mutate_equipment(name):
    for index in range(len(recipe(name))):
        gear = recipe(name)
        gear.pop(index)
        actor = caster(*gear)
        before = deepcopy(actor)
        assert material_error(actor, spell(name)), (name, index)
        assert actor == before


@pytest.mark.parametrize('name', list(COMPOUND_MATERIALS))
def test_full_hands_cannot_take_unheld_parts_even_with_war_caster(name):
    actor = caster(*recipe(name), feats=[{'name': 'War Caster'}],
        char_class='Fighter', subclass='Eldritch Knight', level=19)
    actor['equipment']['weapons'] = [{'name': 'Longsword', 'equipped': True}]
    actor['equipment']['shield'] = {'name': 'Shield', 'equipped': True}
    assert '空手' in material_error(actor, spell(name))


def test_find_familiar_pool_spends_exact_combined_value_and_preserves_burning_brazier():
    actor = caster(*recipe('Find Familiar'))
    brazier = deepcopy(actor['equipment']['gear'][-1])
    plan = plan_spell_material(actor, spell('Find Familiar'))
    pay_spell_material(actor, plan)
    assert value(actor['equipment']['gear'], ['charcoal', 'incense', 'herbs']) == 250
    assert actor['equipment']['gear'][-1] == brazier
    receipt = material_receipt(plan)
    assert receipt['procedure'] == 'burn_in_brass_brazier'
    assert sum(x['value_cp'] for x in receipt['items'] if x['consumed']) == 1000
    assert {x['kind'] for x in receipt['items'] if x['consumed']} == {'charcoal', 'incense', 'herbs'}


@pytest.mark.parametrize('burning', [False, None, 1, 'true'])
def test_fire_must_be_explicit_true_on_an_actual_brass_brazier(burning):
    gear = recipe('Find Familiar')
    gear[-1]['burning'] = burning
    assert material_error(caster(*gear), spell('Find Familiar'))


def test_find_familiar_wrong_container_and_missing_free_component_are_not_money_substitutes():
    gear = recipe('Find Familiar')
    gear[-1]['material_kind'] = 'exquisite_chest'
    assert material_error(caster(*gear), spell('Find Familiar'))
    gear = recipe('Find Familiar')
    gear[0]['material_value_cp'] = 100000
    gear.pop(1)
    assert material_error(caster(*gear), spell('Find Familiar'))


def test_fire_extinguished_after_preview_cannot_commit_burning_cost():
    actor = caster(*recipe('Find Familiar'))
    plan = plan_spell_material(actor, spell('Find Familiar'))
    actor['equipment']['gear'][-1]['burning'] = False
    before = deepcopy(actor)
    with pytest.raises(HTTPException):
        pay_spell_material(actor, plan)
    assert actor == before
    assert material_error(actor, spell('Find Familiar'))


@pytest.mark.parametrize('name,kind,cp,ordinary', [
    ('Glyph of Warding', 'diamond_dust', 20000, 'incense'),
    ('Magic Mouth', 'jade_dust', 1000, 'honeycomb'),
])
def test_named_priced_powder_and_consumed_unpriced_part_are_both_required(name, kind, cp, ordinary):
    actor = caster(material(ordinary, cp * 10), material(kind, cp - 1))
    assert material_error(actor, spell(name))
    actor = caster(material(ordinary, 0, quantity=2), material(kind, cp + 123))
    pay_spell_material(actor, plan_spell_material(actor, spell(name)))
    assert value(actor['equipment']['gear'], [kind]) == 123
    assert quantity(actor['equipment']['gear'][0]) == 1


def test_magic_circle_tries_holy_water_then_complete_metal_alternative_without_partial_payment():
    actor = caster(material('holy_water', 9999), *recipe('Magic Circle'))
    water = deepcopy(actor['equipment']['gear'][0])
    pay_spell_material(actor, plan_spell_material(actor, spell('Magic Circle')))
    assert actor['equipment']['gear'][0] == water
    assert value(actor['equipment']['gear'], ['silver_dust', 'iron_dust']) == 2000
    actor = caster(material('holy_water', 2500, quantity=5))
    pay_spell_material(actor, plan_spell_material(actor, spell('Magic Circle')))
    assert actor['equipment']['gear'][0]['quantity'] == 1


def test_pool_preserves_zero_value_ingredient_presence_and_measured_positive_portions():
    actor = caster(material('silver_dust', 12000), material('iron_dust', 0, quantity=3))
    pay_spell_material(actor, plan_spell_material(actor, spell('Magic Circle')))
    assert value(actor['equipment']['gear'], ['silver_dust']) == 2000
    assert next(x for x in actor['equipment']['gear'] if x['material_kind'] == 'iron_dust')['quantity'] == 2


@pytest.mark.parametrize('metal', [False, True])
def test_protection_consumes_real_portions_without_inventing_25gp_cost(metal):
    gear = recipe('Protection from Evil and Good') if metal else [material('holy_water', 0, quantity=3)]
    actor = caster(*gear)
    plan = plan_spell_material(actor, spell('Protection from Evil and Good'))
    assert plan.requirement['cost_gp'] == 0
    pay_spell_material(actor, plan)
    assert [x['quantity'] for x in actor['equipment']['gear']] == ([2, 1] if metal else [2])


@pytest.mark.parametrize('index,key,bad', [
    (0, 'dimensions_ft', [3, 2, 3]), (0, 'dimensions_ft', [True, 2, 3]),
    (0, 'exquisite', False), (0, 'rare_materials', []), (0, 'rare_materials', ['gold', 'gold']),
    (1, 'size', 'Small'), (1, 'replica_of', 'another-chest'), (1, 'rare_materials', ['silver']),
    (0, 'material_value_cp', 499999), (1, 'material_value_cp', 4999),
    (0, 'instance_id', None), (1, 'instance_id', None),
])
def test_secret_chest_requires_corresponding_rare_materials_dimensions_quality_and_separate_prices(index,key,bad):
    gear = chest_pair()
    gear[index][key] = bad
    assert material_error(caster(*gear), spell('Secret Chest'))


def test_secret_chest_searches_past_wrong_or_insufficient_pair_without_using_cheaper_objects_together():
    poor = chest_pair()
    poor[0].update(instance_id='poor-chest', material_value_cp=499999)
    poor[1].update(instance_id='poor-replica', replica_of='poor-chest')
    actor = caster(*poor, *chest_pair())
    plan = plan_spell_material(actor, spell('Secret Chest'))
    assert [x['instance_id'] for x in material_receipt(plan)['items']] == ['large-chest','small-chest']


@pytest.mark.parametrize('name', list(COMPOUND_MATERIALS))
def test_source_header_and_catalog_gates_are_preserved(name):
    from services.spell_component_service import component_definition
    from services.spell_service import SPELL_REGISTRY
    assert material_requirement(spell(name))['material_text'] == component_definition(spell(name))['material_text']
    assert material_requirement(spell(name, rules_version='5e_2024')) is None
    assert not any(x.get('name_en') == name for x in SPELL_REGISTRY.values())
