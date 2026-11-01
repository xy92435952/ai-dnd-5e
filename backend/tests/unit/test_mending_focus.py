from copy import deepcopy
import pytest
from services.spell_material_service import material_error, plan_spell_material
from services.character_creation_service import build_starting_equipment

SPELL={'name':'修复术','name_en':'Mending','level':0,'rules_version':'5e_2014'}
SID='5e_2014:spell:mending'

@pytest.mark.parametrize('cls,focus', [('Cleric','Holy Symbol'),('牧师','圣徽'),('Druid','Yew Wand'),('德鲁伊','紫杉魔杖'),
    ('Druid','Druidic Focus'),('Bard','Lute'),('Bard','Musical Instrument')])
def test_held_own_class_focus_replaces_lodestones_without_consumption(cls,focus):
    # This positive full-hands fixture must actually be proficient with its shield.
    actor={'char_class':cls,'level':3,'subclass':'Valor' if cls=='Bard' else None,
        'cantrips':['修复术'],'equipment':{'gear':[{'name':focus,'held':True}],
        'shield':{'name':'Shield'}}}
    before=deepcopy(actor)
    plan=plan_spell_material(actor,SPELL)
    assert plan.item_name==focus and plan.hand_use=='held' and not plan.requirement['consumed']
    assert actor==before

@pytest.mark.parametrize('cls,focus,source,own,allowed',[
    ('Wizard','Arcane Focus','Druid',False,False),
    ('Cleric','Holy Symbol','Wizard',False,False),
    ('Druid','Yew Wand','Cleric',False,False),
    ('Bard','Lute','Wizard',False,False),
    ('Wizard','Arcane Focus','Wizard',False,True),
    ('Cleric','Holy Symbol','Cleric',False,True),
    ('Druid','Yew Wand','Druid',False,True),
    ('Wizard','Arcane Focus','Druid',True,True),
    ('Fighter','Arcane Focus','Wizard',False,False),
])
def test_feat_learning_does_not_grant_another_classes_focus(cls,focus,source,own,allowed):
    actor={'char_class':cls,'cantrips':['修复术'] if own else [],'feats':[
        {'name':'Magic Initiate','spellcasting_class':source,'cantrips':[SID,'Guidance'],'spell':'Cure Wounds'}],
        'equipment':{'gear':[{'name':focus,'held':True}]}}
    assert (material_error(actor,SPELL) is None) is allowed
    actor['equipment']={'gear':['Component Pouch']}
    assert material_error(actor,SPELL) is None

@pytest.mark.parametrize('cls,focus',[('Cleric','Holy Symbol'),('Druid','Yew Wand'),('Bard','Lute')])
@pytest.mark.parametrize('invalid',['stowed','wrong_class','war_caster_pouch','too_many_hands'])
def test_focus_access_is_real_and_no_material_exemption(cls,focus,invalid):
    actor={'char_class':cls,'level':3,'subclass':'Valor' if cls=='Bard' else None,
        'cantrips':['Mending'],'feats':['War Caster'],
        'equipment':{'gear':[{'name':focus,'held':True}]}}
    if invalid=='stowed': actor['equipment']['gear'][0]['held']=False
    if invalid=='wrong_class': actor['char_class']='Fighter'
    if invalid=='war_caster_pouch': actor['equipment']['gear']=['Component Pouch']
    if invalid in ('war_caster_pouch','too_many_hands'):
        actor['equipment'].update(weapons=[{'name':'Mace','equipped':True}],shield={'name':'Shield'})
    assert material_error(actor,SPELL) is not None

@pytest.mark.parametrize('cls,focus',[('Cleric','Holy Symbol'),('Druid','Yew Wand'),('Bard','Lute')])
@pytest.mark.parametrize('choice',[0,1])
def test_new_starter_loadouts_include_a_real_stowed_focus(cls,focus,choice):
    equipment=build_starting_equipment(cls,choice,background='学者')
    matches=[x for x in equipment['gear'] if x.get('name')==focus]
    assert len(matches)==1 and not matches[0].get('held')

def test_renamed_saved_spell_and_legacy_feat_fields_keep_focus_origin():
    actor={'char_class':'Wizard','cantrips':[],'class_resources':{'spell_identity_record':{
        'version':1,'bindings':{'补物':SID}}},'feats':[
        {'name':'魔法学徒','spell_class':'德鲁伊','learned_cantrips':['补物','Guidance'],'spell':'Cure Wounds'}],
        'equipment':{'gear':[{'name':'Arcane Focus','held':True}]}}
    assert material_error(actor,SPELL) is not None
    actor['cantrips']=['补物']
    assert material_error(actor,SPELL) is None
