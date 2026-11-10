from copy import deepcopy
import pytest
from fastapi import HTTPException
from services.spell_material_service import material_error, material_receipt, material_requirement, plan_spell_material, pay_spell_material
from services.spell_priced_material_definitions import PRICED_MATERIALS
from services.spell_priced_material_service import descriptor


def material(kind, cp, **fields):
    return {'name': '已鉴定材料', 'material_kind': kind, 'material_value_cp': cp, **fields}


def caster(*gear, **fields):
    return {'char_class': 'Wizard', 'equipment': {'gear': list(gear), 'gold': 777}, **fields}


def spell(name, **fields):
    return {'name_en': name, **fields}


CONSUMED = [(name, row['priced_groups'][0]['kind'], row['cost_gp'] * 100)
            for name, row in PRICED_MATERIALS.items() if row['consumed']]


@pytest.mark.parametrize('name,kind,cp', CONSUMED)
def test_consumed_value_can_span_lots_and_only_exact_amount_is_paid(name, kind, cp):
    actor = caster(material(kind, cp - 1), material(kind, cp + 1), 'Rope')
    original = deepcopy(actor)
    plan = plan_spell_material(actor, spell(name))
    assert actor == original
    assert sum(x['value_cp'] for x in material_receipt(plan)['items'] if x['consumed']) == cp
    pay_spell_material(actor, plan)
    assert actor['equipment']['gold'] == 777
    left, rope = actor['equipment']['gear']
    assert rope == 'Rope' and descriptor(left) == (kind, cp)
    with pytest.raises(HTTPException):
        pay_spell_material(actor, plan)


@pytest.mark.parametrize('name,kind,cp', CONSUMED)
@pytest.mark.parametrize('mode', ['short', 'gold', 'pouch', 'focus', 'market_price'])
def test_priced_deductions_require_actual_intrinsic_value(name, kind, cp, mode):
    gear = {'short': [material(kind, cp - 1)], 'gold': [], 'pouch': ['Component Pouch'],
            'focus': [{'name': 'Arcane Focus', 'held': True}],
            'market_price': [material(kind, 0, cost=999999)]}[mode]
    actor = caster(*gear)
    before = deepcopy(actor)
    assert '材料' in material_error(actor, spell(name))
    assert actor == before


def test_partial_stack_preserves_units_metadata_and_exact_value():
    actor = caster(material('diamond_dust', 7500, quantity=3, note='treasure'), 'Rope')
    plan = plan_spell_material(actor, spell('Stoneskin'))
    pay_spell_material(actor, plan)
    full, partial, rope = actor['equipment']['gear']
    assert full == material('diamond_dust', 7500, quantity=1, note='treasure')
    assert partial['material_value_cp'] == 5000 and partial['quantity'] == 1
    assert partial['name'] == 'Diamond Dust (50 gp)' and partial['cost'] == 50
    assert partial['note'] == 'treasure' and rope == 'Rope'
    assert sum(descriptor(i)[1] * i.get('quantity', 1) for i in (full, partial)) == 12500


def test_partial_held_instance_retains_identity_and_remains_usable():
    actor = caster(material('diamond_dust', 12500, held=True, instance_id='powder-1'),
                   char_class='Fighter', subclass='Eldritch Knight', level=19,
                   equipment={'gear': [material('diamond_dust', 12500, held=True, instance_id='powder-1')],
                              'shield': {'name': 'Shield', 'equipped': True}, 'gold': 777})
    plan = plan_spell_material(actor, spell('Stoneskin'))
    assert plan.hand_use == 'held'
    pay_spell_material(actor, plan)
    left = actor['equipment']['gear'][0]
    assert left['instance_id'] == 'powder-1' and left['held'] is True
    assert descriptor(left) == ('diamond_dust', 2500)
    assert material_error(actor, spell('Nondetection')) is None


def test_full_hands_cannot_access_an_unheld_part_of_the_value():
    actor = caster(char_class='Fighter', subclass='Eldritch Knight', level=19)
    actor['equipment'].update(gear=[material('diamond_dust', 5000, held=True), material('diamond_dust', 5000)],
                              shield={'name': 'Shield', 'equipped': True})
    assert '空手' in material_error(actor, spell('Stoneskin'))


@pytest.mark.parametrize('value', [True, -1, 10000.0, '10000', None, float('nan'), 2**53])
def test_invalid_saved_values_fail_without_mutation(value):
    actor = caster(material('diamond_dust', value))
    with pytest.raises(HTTPException) as error:
        plan_spell_material(actor, spell('Stoneskin'))
    assert error.value.status_code == 409


def test_labels_do_not_parse_prices_or_override_conflicting_material_identity():
    assert '材料' in material_error(caster('Diamond Dust (99999 gp)'), spell('Stoneskin'))
    actor = caster({'name': 'Pearl (100 gp)', 'material_kind': 'diamond_dust', 'material_value_cp': 10000})
    with pytest.raises(HTTPException) as error:
        plan_spell_material(actor, spell('Stoneskin'))
    assert error.value.status_code == 409


@pytest.mark.parametrize('pearl', [material('pearl', 5000, quantity=2), material('pearl', 9999)])
def test_identify_requires_one_valuable_pearl_not_a_sum_of_cheap_ones(pearl):
    assert '价值不足' in material_error(caster(pearl, 'Owl Feather'), spell('Identify'))


@pytest.mark.parametrize('feather,cls,allowed', [
    ('Owl Feather', 'Fighter', True), ('猫头鹰羽毛', 'Wizard', True),
    ('Component Pouch', 'Fighter', True), ('材料包', 'Wizard', True),
    ({'name': 'Arcane Focus', 'held': True}, 'Wizard', True),
    ({'name': 'Musical Instrument', 'held': True}, 'Bard', True),
    ({'name': 'Arcane Focus', 'held': True}, 'Fighter', False),
    ('Arcane Focus', 'Wizard', False),
])
def test_identify_substitution_only_replaces_unpriced_feather(feather, cls, allowed):
    actor = caster(material('pearl', 15000), feather, char_class=cls)
    before = deepcopy(actor)
    assert (material_error(actor, spell('Identify')) is None) == allowed
    if allowed:
        plan = plan_spell_material(actor, spell('Identify'))
        pay_spell_material(actor, plan)
        assert not material_receipt(plan)['consumed']
    assert actor == before
    assert material_error(caster(feather, char_class=cls), spell('Identify'))


@pytest.mark.parametrize('mode,kind', [('hearing', 'jeweled_horn'), ('seeing', 'glass_eye')])
def test_clairvoyance_binds_the_required_focus_to_chosen_sense(mode, kind):
    actor = caster(material(kind, 12000))
    before = deepcopy(actor)
    assert material_error(actor, spell('Clairvoyance'))
    plan = plan_spell_material(actor, spell('Clairvoyance', material_mode=mode))
    pay_spell_material(actor, plan)
    assert actor == before
    other = 'seeing' if mode == 'hearing' else 'hearing'
    assert material_error(actor, spell('Clairvoyance', material_mode=other))


def test_consumption_survives_transfer_and_sale_without_minting_original_value():
    from services.inventory_trade_service import transfer_item, sell_item
    actor = caster(material('diamond_dust', 12500, cost=999))
    pay_spell_material(actor, plan_spell_material(actor, spell('Stoneskin')))
    left = actor['equipment']['gear'][0]
    moved = transfer_item(actor['equipment'], {'gear': [], 'gold': 0},
        item_name=left['name'], item_category='gear', item_index=0)
    assert moved['target_equipment']['gear'][0] == left
    result = sell_item(moved['target_equipment'], item_name=left['name'], item_category='gear')
    assert result['sell_price'] <= 25 and result['equipment']['gear'] == []


def test_partial_portion_does_not_keep_an_obsolete_translated_price_label():
    actor = caster(material('diamond_dust', 12500, zh='价值125金币的钻石粉', label='125 gp package'))
    pay_spell_material(actor, plan_spell_material(actor, spell('Stoneskin')))
    left = actor['equipment']['gear'][0]
    assert left['name'] == 'Diamond Dust (25 gp)' and 'zh' not in left and 'label' not in left


@pytest.mark.parametrize('cp,count,expected', [(7500, 3, 112), (0, 2, 0)])
def test_sale_values_the_entire_material_entry_without_using_acquisition_price(cp, count, expected):
    from services.inventory_trade_service import sell_item
    actor = caster(material('diamond_dust', cp, quantity=count, cost=999))
    sold = sell_item(actor['equipment'], item_name='已鉴定材料', item_category='gear')
    assert sold['sell_price'] == expected
    assert sold['equipment'] == {'gear': [], 'gold': 777 + expected}


@pytest.mark.parametrize('name', list(PRICED_MATERIALS))
def test_cost_metadata_retains_identity_source_and_no_catalog_unlock(name):
    from services.spell_component_service import component_definition
    from services.spell_service import SPELL_REGISTRY
    req = material_requirement(spell(name))
    assert req['material_text'] == component_definition(spell(name))['material_text']
    assert req['version'] == 3 and req['cost_gp'] > 0
    if name not in {'Stoneskin', 'Chromatic Orb'}:
        assert not any(s.get('name_en') == name for s in SPELL_REGISTRY.values())
    assert material_requirement(spell(name, rules_version='5e_2024')) is None


@pytest.mark.parametrize('name', ['Pearl', 'Owl Feather'])
def test_unvalued_legacy_items_keep_ordinary_sale_price_without_enabling_priced_casts(name):
    from services.inventory_trade_service import sell_item
    actor = caster({'name': name, 'cost': 20})
    assert material_error(actor, spell('Identify'))
    sold = sell_item(actor['equipment'], item_name=name, item_category='gear')
    assert sold['sell_price'] == 10
