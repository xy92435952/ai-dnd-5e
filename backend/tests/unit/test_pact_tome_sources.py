"""Supplementary provenance must never promote effect coverage or other editions."""
from copy import deepcopy
import pytest
from fastapi import HTTPException
from services.spell_component_service import component_definition
from services.spell_identity_service import identity_for_catalog_spell
from services.spell_material_service import plan_spell_material
from services.spell_service import SPELL_REGISTRY, spell_service
from services.character_options_service import build_character_options
from services.pact_tome_service import grant
from types import SimpleNamespace

EXTRA=['Sacred Flame','Eldritch Blast','Thorn Whip','Vicious Mockery','Guidance','Resistance','Spare the Dying','Druidcraft']

@pytest.mark.parametrize('name',EXTRA)
def test_supplement_identity_and_component_boundaries(name):
    local,spell=next((key,value) for key,value in SPELL_REGISTRY.items() if value['name_en']==name)
    before=deepcopy(spell)
    identity=identity_for_catalog_spell(local,spell)
    assert identity['books']==['PHB2014'] and identity['verification']=='official_legacy_cantrip_source_only'
    assert component_definition(spell) is not None if name!='Thorn Whip' else component_definition(spell) is None
    assert identity_for_catalog_spell(local,{**spell,'rules_version':'5e_2024'}) is None
    assert component_definition({**spell,'rules_version':'5e_2024'}) is None
    assert spell==before

def test_learning_options_disclose_unverified_tome_casting():
    rules=build_character_options(spell_service)['pact_tome_rules']
    pending={name for name,s in SPELL_REGISTRY.items() if s['name_en'] in ('Thorn Whip','Toll the Dead')}
    assert len(rules['cantrips'])==21 and set(rules['unavailable'])==pending

def test_resistance_uses_a_warlock_focus_only_with_an_actual_tome_origin():
    caster=SimpleNamespace(id='owner',char_class='Warlock',level=3,equipment={},class_resources={},conditions=[],cantrips=[],feats=[])
    grant(caster,['Resistance','Sacred Flame','Fire Bolt'])
    spell=next(s for s in SPELL_REGISTRY.values() if s['name_en']=='Resistance')
    with pytest.raises(HTTPException,match='缺少施法材料'): plan_spell_material(caster,spell)
    caster.equipment={**caster.equipment,'gear':[*caster.equipment['gear'],{'name':'Arcane Focus','instance_id':'focus','held':True}]}
    plan=plan_spell_material(caster,spell)
    assert plan and plan.item_name=='Arcane Focus' and plan.before==plan.after

def test_new_tome_choice_honors_allowed_books_without_revoking_a_saved_choice():
    from services.pact_tome_service import record
    caster=SimpleNamespace(id='owner',char_class='Warlock',level=3,equipment={},class_resources={})
    with pytest.raises(HTTPException):
        grant(caster,['Toll the Dead','Sacred Flame','Mending'],policy={'allowed_books':['PHB2014']})
    assert caster.equipment=={} and caster.class_resources=={}
    grant(caster,['Toll the Dead','Sacred Flame','Mending'],policy={'allowed_books':['PHB2014','XGE']})
    assert '5e_2014:spell:toll-the-dead' in record(caster).spell_ids
