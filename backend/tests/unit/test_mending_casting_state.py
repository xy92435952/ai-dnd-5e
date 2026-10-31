from types import SimpleNamespace
import pytest
from services.mending_casting_state_service import ignores_mending_components
from services.spell_material_service import material_error

@pytest.mark.parametrize('level,cls,ordinary,feat_source,waived',[
    (19,'Druid',True,None,False),
    (20,'Druid',True,None,True),
    (20,'Wizard',True,None,False),
    (20,'Druid',False,'Wizard',False),
    (20,'Druid',False,'Druid',True),
    (20,'Druid',True,'Wizard',True),
])
def test_archdruid_requires_actual_class_level_and_spell_source(level,cls,ordinary,feat_source,waived):
    c=SimpleNamespace(char_class=cls,level=level,cantrips=['Mending'] if ordinary else [],
        known_spells=[],prepared_spells=[],class_resources={},conditions=['silenced'],equipment={},
        feats=[{'name':'Magic Initiate','spellcasting_class':feat_source,'cantrips':['Mending'],'spell':'Shield'}] if feat_source else [])
    assert ignores_mending_components(c) is waived
    assert (material_error(c,{'name_en':'Mending','level':0}) is None) is waived
    # This narrowly audited exception must not silently waive another spell.
    assert material_error(c,{'name_en':'Mage Armor','level':1}) is not None

@pytest.mark.parametrize('conditions,resources',[(['rage'],{}),(['raging'],{}),([],{'raging':True})])
def test_rage_still_blocks_archdruid_component_exception(conditions,resources):
    c=SimpleNamespace(char_class='Druid',level=20,cantrips=['Mending'],known_spells=[],prepared_spells=[],
        class_resources=resources,conditions=conditions,equipment={},feats=[])
    assert '狂暴' in material_error(c,{'name_en':'Mending','level':0})
