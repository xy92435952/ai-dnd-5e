from copy import deepcopy

import pytest
from fastapi import HTTPException

from services.spell_material_service import plan_spell_material, material_error

MAGE = {'name_en':'Mage Armor'}
STONE = {'name_en':'Stoneskin'}


@pytest.mark.parametrize('equipment,allowed', [
    ({'gear':['Component Pouch']},True),
    ({'gear':['Component Pouch'],'shield':{'name':'Shield','equipped':True}},True),
    ({'gear':['Component Pouch'],'weapons':[{'name':'Greatsword','equipped':True,'grip':'two_handed'}]},True),
    ({'gear':['Component Pouch'],'weapons':[{'name':'Sword','equipped':True}], 'shield':{'name':'Shield'}},False),
    ({'gear':[{'name':'Arcane Focus','held':True}],'weapons':[{'name':'Sword','equipped':True}]},True),
    ({'gear':['Arcane Focus'],'weapons':[{'name':'Sword','equipped':True}]},False),
    ({'gear':[{'name':'Arcane Focus','held':True}, {'name':'Torch','held':True}], 'shield':{'name':'Shield'}},False),
    ({'gear':[{'name':'Component Pouch','held':True}],'weapons':[{'name':'Sword','equipped':True}]},False),
    ({'gear':[{'name':'Cured Leather','held':True}],'weapons':[{'name':'Sword','equipped':True}]},True),
    ({'gear':['Arcane Focus','Component Pouch'],'weapons':[{'name':'Sword','equipped':True}]},True),
])
def test_actual_hand_and_material_provider_are_required(equipment,allowed):
    caster = {'char_class':'Wizard','equipment':equipment,'feats':['War Caster']}
    if equipment.get('shield'):
        caster.update(char_class='Fighter', subclass='Eldritch Knight', level=13)
    before = deepcopy(caster)
    assert (material_error(caster,MAGE) is None) is allowed
    assert caster == before


@pytest.mark.parametrize('condition', ['silenced','gagged'])
def test_audited_verbal_components_and_materials_are_independent(condition):
    caster = {'conditions':[condition],'equipment':{'gear':['Component Pouch']}}
    with pytest.raises(HTTPException) as error:
        plan_spell_material(caster,MAGE)
    assert '言语' in error.value.detail


def test_stoneskin_focus_cannot_replace_consumed_material_or_free_hand():
    caster = {'char_class':'Wizard','equipment':{'gear':[
        {'name':'Arcane Focus','held':True},'Diamond Dust (100 gp)'],
        'weapons':[{'name':'Sword','equipped':True}]}}
    assert '空手' in material_error(caster,STONE)
    caster['equipment']['gear'][0] = {'name':'Diamond Dust (100 gp)','held':True}
    assert plan_spell_material(caster,STONE).hand_use == 'held'


@pytest.mark.parametrize('rescue,same_target,expected', [(False,False,False),(True,True,False),(True,False,True)])
def test_grapple_and_rescue_hands_are_not_double_counted(rescue,same_target,expected):
    caster = {'id':'caster','class_resources':{'rescue_target':'target' if same_target else 'second'} if rescue else {},
        'equipment':{'gear':['Component Pouch']}}
    target = {'id':'target','conditions':['grappled'],
        'condition_durations':{'grappled':{'source_id':'caster'}}}
    error = material_error(caster,MAGE,others=[target,target])
    assert bool(error) is expected
    if error: assert '空手' in error
