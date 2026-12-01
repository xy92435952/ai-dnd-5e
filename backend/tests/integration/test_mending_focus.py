"""Actual starter gear, held-item commands and minute casting share one saved state."""
from copy import deepcopy
from uuid import uuid4
import pytest
from models import Character
from tests.integration.test_third_caster_endpoints import created_knight  # noqa: F401
from tests.integration.test_mending_executor import equip, world_tick
from tests.integration.test_long_casting_player import view, body, post
from services.gameplay_domain import read_gameplay_state
from services.spell_service import spell_service
from services.subclass_spell_service import cleric_domain_choices
from services.spell_reference_service import SpellReferenceIndex

pytestmark = pytest.mark.integration
SID='5e_2014:spell:mending'

async def create_caster(client,db,s,created,cls):
    _,headers,payload=created
    cantrips=[SID]+[x['name'] for x in spell_service.get_cantrips_for_class(cls)
        if x.get('name_en')!='Mending'][:2 if cls=='Cleric' else 1]
    always_prepared = cleric_domain_choices(cls, 'Life', 1, SpellReferenceIndex()) if cls == 'Cleric' else ()
    spells = [x['name'] for x in spell_service.get_for_class(cls, 1)
              if x['level'] == 1 and x['name'] not in always_prepared][:4]
    assert len(spells)==4
    result=await client.post('/characters/create',headers=headers,json={**payload,
        'char_class':cls,'subclass':'Life' if cls=='Cleric' else None,'level':1,'fighting_style':None,
        'cantrips':cantrips,'known_spells':spells,
        'unrestricted_spells':[],'equipment_choice':0,'background':'学者'})
    assert result.status_code==200,result.text
    c=await db.get(Character,result.json()['id'])
    holder=type('Equipment',(),{'ability_scores':c.ability_scores})()
    equip(holder)
    c.equipment={**c.equipment,'gear':[*c.equipment['gear'],deepcopy(holder.equipment['gear'][1])]}
    c.session_id=s.id;s.player_character_id=c.id
    await db.commit()
    return c,headers

async def hold(client,c,headers,category,index,held):
    detail=await client.get(f'/characters/{c.id}',headers=headers)
    assert detail.status_code==200,detail.text
    snapshot=detail.json()
    item=snapshot['equipment']['weapons' if category=='weapon' else 'gear'][index]
    req={**snapshot['command_context'],'request_id':str(uuid4()),'item_category':category,
        'item_name':item if isinstance(item,str) else item['name'],'item_index':index,'item_snapshot':item,'held':held}
    result=await client.post(f'/characters/{c.id}/held-item',headers=headers,json=req)
    assert result.status_code==200,result.text
    # A duplicate holding request must not allocate another object or interaction.
    replay=await client.post(f'/characters/{c.id}/held-item',headers=headers,json=req)
    assert replay.status_code==200 and replay.json()==result.json(),replay.text
    return req,result.json()

@pytest.mark.parametrize('cls,focus',[('Cleric','Holy Symbol'),('Druid','Yew Wand'),('Bard','Lute')])
async def test_starter_focus_draw_then_ten_steps_repair_without_buying_components(client,db_session,
        sample_session,created_knight,cls,focus):
    db,s=db_session,sample_session
    c,headers=await create_caster(client,db,s,created_knight,cls)
    before=deepcopy((c.spell_slots,c.equipment['gold'],c.hp_current))
    state=await view(client,s,c,headers)
    assert state['start_disabled_reason'] and not state['casting']
    req=body(c,state,spell_name=SID,target={'item_id':'key-1','break_id':'split'})
    refused=await client.post(f'/game/sessions/{s.id}/casting/start',headers=headers,json=req)
    assert refused.status_code==400 and world_tick(s)==0,refused.text
    await hold(client,c,headers,'weapon',0,False)
    await db.refresh(c)
    index=next(i for i,x in enumerate(c.equipment['gear']) if x.get('name')==focus)
    _,held=await hold(client,c,headers,'gear',index,True)
    item_id=held['equipment']['gear'][index]['instance_id']
    state=await view(client,s,c,headers)
    assert not state['start_disabled_reason']
    first=await post(client,s,headers,'start',body(c,state,spell_name=SID,target={'item_id':'key-1','break_id':'split'}))
    for _ in range(9):
        state=await view(client,s,c,headers)
        result=await post(client,s,headers,'continue',body(c,state,casting_id=first['casting_id']))
    assert result['phase']=='completed'
    await db.refresh(c);await db.refresh(s)
    assert world_tick(s)==10 and (c.spell_slots,c.equipment['gold'],c.hp_current)==before
    assert next(x for x in c.equipment['gear'] if x.get('instance_id')==item_id)['held']
    assert c.equipment['gear'][-1]['physical_damage']['breaks'][0]['repaired']
    assert not c.equipment['gear'][-1]['physical_damage']['breaks'][1]['repaired']

@pytest.mark.parametrize('change',['stowed_focus','lost_focus','lost_learning','changed_source'])
async def test_lost_focus_or_learning_interrupts_without_more_time_and_fresh_start_can_recover(client,db_session,
        sample_session,created_knight,change):
    db,s=db_session,sample_session
    c,headers=await create_caster(client,db,s,created_knight,'Cleric')
    await hold(client,c,headers,'weapon',0,False)
    await db.refresh(c)
    index=next(i for i,x in enumerate(c.equipment['gear']) if x.get('name')=='Holy Symbol')
    await hold(client,c,headers,'gear',index,True)
    state=await view(client,s,c,headers)
    original=body(c,state,spell_name=SID,target={'item_id':'key-1','break_id':'split'})
    first=await post(client,s,headers,'start',original)
    await db.refresh(c)
    before=deepcopy((c.equipment,c.cantrips,c.feats,c.spell_slots))
    gear=deepcopy(c.equipment['gear'])
    if change=='stowed_focus': gear[index]['held']=False
    if change=='lost_focus': gear.pop(index)
    if change in ('lost_learning','changed_source'): c.cantrips=['Guidance']
    if change=='changed_source': c.feats=[{'name':'Magic Initiate','spellcasting_class':'Wizard','cantrips':['Mending','Fire Bolt'],'spell':'Shield'}]
    c.equipment={**c.equipment,'gear':gear}
    await db.commit()
    state=await view(client,s,c,headers)
    stopped=await post(client,s,headers,'continue',body(c,state,casting_id=first['casting_id']))
    assert stopped['phase']=='interrupted'
    await db.refresh(c);await db.refresh(s)
    assert world_tick(s)==1 and c.concentration is None
    assert not c.equipment['gear'][-1]['physical_damage']['breaks'][0].get('repaired')
    # Restore trusted test state; old request stays terminal, a new start gets a fresh minute.
    c.equipment,c.cantrips,c.feats,c.spell_slots=before
    await db.commit()
    assert (await post(client,s,headers,'start',original))['phase']=='interrupted'
    state=await view(client,s,c,headers)
    fresh=await post(client,s,headers,'start',body(c,state,spell_name=SID,target={'item_id':'key-1','break_id':'split'}))
    assert fresh['phase']=='casting' and fresh['credited_rounds']==1
    await db.refresh(s)
    assert world_tick(s)==2
    ledger=read_gameplay_state(s).adjudication.long_castings
    assert ledger[first['casting_id']].phase=='interrupted' and ledger[fresh['casting_id']].phase=='casting'
