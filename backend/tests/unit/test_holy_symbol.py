from copy import deepcopy
import pytest
from services.spell_material_service import material_error,plan_spell_material
from services.spell_component_service import occupied_casting_hands

SPELL={'name_en':'Mending','level':0,'rules_version':'5e_2014'}
def caster(mode,*,weapon=True,war_caster=False):
    symbol={'name':'Holy Symbol','instance_id':'symbol-1','quantity':1,'held':False}
    gear=[symbol] if mode!='shield' else []
    shield={'name':'Shield','equipped':True}
    if mode=='worn': symbol['worn_visible']=True
    if mode=='shield': shield['holy_symbol']=symbol
    return {'char_class':'Cleric','level':3,'cantrips':['Mending'],'feats':['War Caster'] if war_caster else [],
        'equipment':{'gear':gear,'shield':shield,'weapons':[{'name':'Mace','equipped':weapon}]}}

@pytest.mark.parametrize('mode,weapon,war,allowed',[
    ('shield',True,False,True),('worn',True,False,False),('worn',False,False,True),
    ('worn',True,True,True),('stowed',False,False,False)])
def test_symbol_material_and_somatic_hands(mode,weapon,war,allowed):
    actor=caster(mode,weapon=weapon,war_caster=war);before=deepcopy(actor)
    assert (material_error(actor,SPELL) is None)==allowed
    assert actor==before and occupied_casting_hands(actor)==1+int(weapon)
    if allowed:
        plan=plan_spell_material(actor,SPELL)
        assert plan.before==plan.after==actor['equipment'] and not plan.requirement['consumed']

@pytest.mark.parametrize('mode',['shield','worn'])
@pytest.mark.parametrize('bad',['foreign_class','feat_source','quantity','duplicated','stowed_shield'])
def test_symbol_does_not_bypass_identity_source_or_availability(mode,bad):
    actor=caster(mode,weapon=False)
    symbol=actor['equipment']['shield']['holy_symbol'] if mode=='shield' else actor['equipment']['gear'][0]
    if bad=='foreign_class': actor['char_class']='Wizard'
    if bad=='feat_source':
        actor['cantrips']=[];actor['feats']=[{'name':'Magic Initiate','spellcasting_class':'Wizard','cantrips':['Mending','Fire Bolt'],'spell':'Shield'}]
    if bad=='quantity': symbol['quantity']=0
    if bad=='duplicated': actor['equipment']['gear'].append(deepcopy(symbol))
    if bad=='stowed_shield':
        if mode=='shield': actor['equipment']['shield']['equipped']=False
        else: symbol['worn_visible']=False
    assert material_error(actor,SPELL) is not None

@pytest.mark.parametrize('war',[False,True])
def test_shield_symbol_does_not_waive_nonmaterial_somatic_component(war):
    actor=caster('shield',war_caster=war)
    assert (material_error(actor,{'name_en':'Shield','level':1}) is None)==war

def test_worn_symbol_can_supply_only_material_without_a_free_hand():
    from services.holy_symbol_service import special_holy_symbol
    actor=caster('worn')
    assert special_holy_symbol(actor,['Holy Symbol'],['V','M'],hands=2)[1]=='worn_visible'

def test_shield_transfer_carries_the_same_symbol_and_sale_or_purchase_cannot_destroy_it():
    from services.inventory_service import transfer_item,sell_item,buy_item,InventoryError
    source=caster('shield')['equipment'];source['gold']=100;source['shield']['equipped']=False
    before=deepcopy(source)
    for fn,kwargs in [(sell_item,{}),(buy_item,{'quantity':1})]:
        with pytest.raises(InventoryError): fn(source,item_name='Shield',item_category='armor',**kwargs)
    moved=transfer_item(source,{},item_name='Shield',item_category='shield')
    assert source==before and moved['source_equipment']['shield'] is None
    assert moved['target_equipment']['shield']['holy_symbol']==source['shield']['holy_symbol']

def test_worn_symbol_transfer_does_not_equip_it_on_recipient():
    from services.inventory_service import transfer_item
    source=caster('worn')['equipment']
    moved=transfer_item(source,{},item_name='Holy Symbol',item_category='gear')
    item=moved['target_equipment']['gear'][0]
    assert item['instance_id']=='symbol-1' and not item.get('worn_visible') and not item.get('held')
