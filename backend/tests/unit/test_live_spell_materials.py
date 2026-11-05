from copy import deepcopy

import pytest
from fastapi import HTTPException

from services.spell_material_service import material_error, plan_spell_material, pay_spell_material
from services.feather_fall_service import (
    FeatherFallError, build_feather_fall_reaction_option, resolve_feather_fall_reaction,
)
from tests.unit.test_feather_fall_service import _caster


BANISH = {'name_en': 'Banishment', 'level': 4}
FALL = {'damage_type': 'fall', 'damage': 11}


@pytest.mark.parametrize('links,targets,allowed', [
    (['one'], ['one'], True), (['one'], ['two'], False),
    (['one'], ['one', 'two'], False), (['one', 'two'], ['one', 'two'], True),
    (['one'], [], False), ([], ['one'], False),
    ('one', ['one'], False), ([None], ['one'], False),
])
def test_banishment_material_requires_authored_links_to_every_actual_target(links, targets, allowed):
    caster = {'equipment': {'gear': [{'name': 'Rejected Emblem', 'distasteful_to': links}]}}
    before = deepcopy(caster)
    assert (material_error(caster, BANISH, target_ids=targets) is None) is allowed
    if allowed:
        pay_spell_material(caster, plan_spell_material(caster, BANISH, target_ids=targets))
    assert caster == before


def test_banishment_catalog_preview_does_not_grant_an_unrelated_target():
    caster = {'equipment': {'gear': [{'name': 'Rejected Emblem', 'distasteful_to': ['one']}]}}
    assert material_error(caster, BANISH) is None
    assert material_error(caster, BANISH, target_ids=['two']) is not None
    with pytest.raises(HTTPException, match='目标'):
        plan_spell_material(caster, BANISH)
    caster['equipment']['gear'] = ['an item distasteful to the target']
    assert material_error(caster, BANISH, target_ids=['one']) is not None


@pytest.mark.parametrize('all_held', [False, True])
def test_banishment_multiple_objects_with_full_hands_need_each_object_held(all_held):
    gear = [{'name': 'A', 'distasteful_to': ['one'], 'held': True},
            {'name': 'B', 'distasteful_to': ['two'], 'held': all_held}]
    caster = {'equipment': {'gear': gear, **({} if all_held else {'shield': {'name': 'Shield'}})}}
    assert (material_error(caster, BANISH, target_ids=['one', 'two']) is None) is all_held


@pytest.mark.parametrize('gear', [['Component Pouch'], [{'name': 'Arcane Focus', 'held': True}]])
def test_banishment_generic_provider_can_replace_unpriced_target_object(gear):
    caster = {'char_class': 'Wizard', 'equipment': {'gear': gear}}
    assert material_error(caster, BANISH, target_ids=['one', 'two']) is None


@pytest.mark.parametrize('name,partial,complete', [
    ('Ice Storm', ['Dust'], ['Dust', 'Water']),
    ('Animate Dead', ['Blood', 'Flesh'], ['Blood', 'Flesh', 'Bone Dust']),
    ('Spider Climb', ['Spider'], ['Bitumen', 'Spider']),
    ('Confusion', [{'name': 'Nut Shell', 'quantity': 2}], [{'name': 'Nut Shell', 'quantity': 3}]),
])
def test_each_ordinary_physical_component_is_required(name, partial, complete):
    caster = {'equipment': {'gear': partial}}
    assert material_error(caster, {'name_en': name}) is not None
    caster['equipment']['gear'] = complete
    before = deepcopy(caster)
    plan = plan_spell_material(caster, {'name_en': name})
    pay_spell_material(caster, plan)
    assert caster == before


@pytest.mark.parametrize('cause', ['missing', 'silenced', 'full_hands', 'grapple'])
def test_feather_fall_revalidates_after_prompt_without_spending(cause):
    # This case tests materials/hands; Valor supplies the separate shield grant.
    caster = _caster(level=3, subclass='Valor')
    assert build_feather_fall_reaction_option(caster, FALL)
    others = []
    if cause == 'missing':
        caster.equipment = {'gear': []}
    elif cause == 'silenced':
        caster.conditions = ['silenced']
    elif cause == 'full_hands':
        caster.feats = ['War Caster']
        caster.equipment = {'gear': ['Small Feather'], 'shield': {'name': 'Shield'},
            'weapons': [{'name': 'Sword', 'equipped': True}]}
    else:
        caster.equipment['shield'] = {'name': 'Shield'}
        others = [{'id': 'held-target', 'conditions': ['grappled'],
                   'condition_durations': {'grappled': {'source_id': caster.id}}}]
    before, reaction = deepcopy(vars(caster)), {}
    assert build_feather_fall_reaction_option(caster, FALL, component_others=others) is None
    with pytest.raises(FeatherFallError, match='未消耗反应或法术位') as error:
        resolve_feather_fall_reaction(caster=caster, fall_event=FALL,
            reaction_state=reaction, component_others=others)
    assert {'missing': '缺少施法材料', 'silenced': '言语',
            'full_hands': '空手', 'grapple': '空手'}[cause] in str(error.value)
    assert vars(caster) == before and reaction == {}


@pytest.mark.parametrize('gear', [['Down'], ['绒羽'], ['Component Pouch'],
    [{'name': 'Small Feather', 'held': True}], [{'name': 'Musical Instrument', 'held': True}]])
def test_feather_fall_keeps_reusable_material_and_records_receipt(gear):
    caster = _caster(level=3, subclass='Valor',
        equipment={'gear': gear, 'shield': {'name': 'Shield'}, 'gold': 37})
    before, reaction = deepcopy(caster.equipment), {}
    result = resolve_feather_fall_reaction(caster=caster, fall_event=FALL, reaction_state=reaction)
    assert caster.spell_slots == {'1st': 0, '2nd': 1} and reaction['reaction_used']
    assert caster.equipment == before and result['damage_after'] == 0
    assert result['material_cost']['consumed'] is False
    assert result['material_cost']['spell_id'] == '5e_2014:spell:feather-fall'
    assert 'material_cost' not in reaction['feather_fall']
