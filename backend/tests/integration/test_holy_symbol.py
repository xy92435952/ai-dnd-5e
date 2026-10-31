import asyncio
from copy import deepcopy
from uuid import uuid4
import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from api.auth import create_token
from models import User,SessionMember
from services.gameplay_domain import read_gameplay_state
from services.spell_material_service import material_error
from tests.integration.test_third_caster_endpoints import created_knight  # noqa: F401
from tests.integration.test_mending_focus import create_caster,hold,SID
from tests.integration.test_long_casting_player import view,body,post
from tests.integration.test_mending_executor import world_tick
from tests.integration.test_held_item_persistence import ground_weapon  # noqa: F401
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark=pytest.mark.integration

async def command(client,c,headers,placement,source='gear'):
    r=await client.get(f'/characters/{c.id}',headers=headers);assert r.status_code==200,r.text
    snap=r.json();equipment=snap['equipment'];shield=equipment.get('shield')
    index=next((i for i,x in enumerate(equipment.get('gear',[])) if (x if isinstance(x,str) else x.get('name'))=='Holy Symbol'),0)
    return {**snap['command_context'],'request_id':str(uuid4()),'source':source,'item_index':index,
        'item_snapshot':shield['holy_symbol'] if source=='shield' else equipment['gear'][index],
        'shield_snapshot':shield,'placement':placement}

async def send(client,c,headers,req):
    response=await client.post(f'/characters/{c.id}/holy-symbol',headers=headers,json=req)
    assert response.status_code==200,response.text
    return response.json()

@pytest.mark.parametrize('mode',['shield','worn_visible'])
async def test_real_starter_symbol_placement_ten_steps_and_terminal_replay(client,db_session,sample_session,created_knight,mode):
    db,s=db_session,sample_session
    c,h=await create_caster(client,db,s,created_knight,'Cleric')
    await hold(client,c,h,'weapon',0,False)
    req=await command(client,c,h,mode)
    first=await send(client,c,h,req)
    assert (await send(client,c,h,req))==first
    if mode=='shield': await hold(client,c,h,'weapon',0,True)
    state=await view(client,s,c,h);assert not state['start_disabled_reason']
    result=await post(client,s,h,'start',body(c,state,spell_name=SID,target={'item_id':'key-1','break_id':'split'}))
    for _ in range(9):
        state=await view(client,s,c,h)
        result=await post(client,s,h,'continue',body(c,state,casting_id=result['casting_id']))
    assert result['phase']=='completed'
    await db.refresh(c);await db.refresh(s)
    before=deepcopy(c.equipment)
    assert world_tick(s)==10 and c.spell_slots=={'1st':2}
    assert (await send(client,c,h,req))==first
    await db.refresh(c);await db.refresh(s)
    assert c.equipment==before and world_tick(s)==10

async def test_doffing_actual_shield_interrupts_original_cast_and_does_not_revive_it(client,db_session,sample_session,created_knight):
    db,s=db_session,sample_session;c,h=await create_caster(client,db,s,created_knight,'Cleric')
    await hold(client,c,h,'weapon',0,False)
    await send(client,c,h,await command(client,c,h,'shield'))
    state=await view(client,s,c,h)
    original=body(c,state,spell_name=SID,target={'item_id':'key-1','break_id':'split'})
    first=await post(client,s,h,'start',original)
    snap=(await client.get(f'/characters/{c.id}',headers=h)).json()
    doff=await client.patch(f'/characters/{c.id}/equipment',headers=h,json={**snap['command_context'],
        'request_id':str(uuid4()),'item_name':'Shield','item_category':'shield','equip':False})
    assert doff.status_code==200,doff.text
    state=await view(client,s,c,h)
    result=await post(client,s,h,'continue',body(c,state,casting_id=first['casting_id']))
    assert result['phase']=='interrupted'
    await db.refresh(s);await db.refresh(c)
    assert world_tick(s)==1 and not c.concentration
    assert read_gameplay_state(s).adjudication.long_castings[first['casting_id']].phase=='interrupted'
    assert (await post(client,s,h,'start',original))['phase']=='interrupted'

async def setup_battle(db,fixture):
    c,s,b,_,h=fixture
    c.equipment={**c.equipment,'gear':[{'name':'Holy Symbol','quantity':2}], 'shield':{'name':'Shield','equipped':True}}
    await db.commit()
    return c,s,b,h

@pytest.mark.parametrize('multiplayer',[False,True])
async def test_wear_split_cost_concurrent_retry_then_stow_with_explicit_action(client,db_session,ground_weapon,multiplayer):
    c,s,b,h=await setup_battle(db_session,ground_weapon)
    if multiplayer:
        s.is_multiplayer=True;s.host_user_id=c.user_id
        db_session.add(SessionMember(session_id=s.id,user_id=c.user_id,character_id=c.id,role='host'))
        await db_session.commit()
    req=await command(client,c,h,'worn_visible')
    both=await asyncio.gather(*(send(client,c,h,req) for _ in range(2)))
    assert both[0]==both[1] and both[0]['cost']=='object_interaction'
    gear=both[0]['equipment']['gear'];assert len(gear)==2 and sum(x['quantity'] for x in gear)==2
    assert sum(bool(x.get('worn_visible')) for x in gear)==1
    stow=await command(client,c,h,'stowed')
    rejected=await client.post(f'/characters/{c.id}/holy-symbol',headers=h,json=stow)
    assert rejected.status_code==400 and '明确选择消耗动作' in rejected.text
    stow['allow_action']=True
    result=await send(client,c,h,stow);assert result['cost']=='action'
    await db_session.refresh(b);await db_session.refresh(s)
    assert b.turn_states[c.id]['action_used'] and s.session_revision==2
    assert await send(client,c,h,req)==both[0]

@pytest.mark.parametrize('cause',['snapshot','index','turn','hands','foreign_user','shield_in_combat'])
async def test_invalid_symbol_command_leaves_equipment_cost_and_revision_unchanged(client,db_session,ground_weapon,cause):
    c,s,b,h=await setup_battle(db_session,ground_weapon)
    req=await command(client,c,h,'worn_visible')
    if cause=='snapshot': req['item_snapshot']={**req['item_snapshot'],'quantity':99}
    if cause=='index': req['item_index']=19
    if cause=='turn': req['expected_turn_token']='old'
    if cause=='shield_in_combat': req['placement']='shield'
    if cause=='hands': c.equipment={**c.equipment,'weapons':[{'name':'Mace','equipped':True}]}
    if cause=='foreign_user':
        user=User(username='unrelated-holy',password_hash='unused');db_session.add(user);await db_session.flush()
        h={'Authorization':'Bearer '+create_token(user.id,user.username)}
    await db_session.commit();before=deepcopy(c.equipment)
    response=await client.post(f'/characters/{c.id}/holy-symbol',headers=h,json=req)
    assert response.status_code in (400,403,409),response.text
    for row in (c,s,b): await db_session.refresh(row)
    assert c.equipment==before and not b.turn_states and s.session_revision==0

@pytest.mark.parametrize('after_commit',[False,True])
async def test_holy_symbol_fault_before_or_after_commit_preserves_one_item_and_cost(client,db_session,ground_weapon,monkeypatch,after_commit):
    c,s,b,h=await setup_battle(db_session,ground_weapon)
    req=await command(client,c,h,'worn_visible')
    original=AsyncSession.commit;fail=True
    async def faulty(db):
        nonlocal fail
        if fail and db.info.get('character_mutation_deferred_commit'):
            fail=False
            if after_commit: await original(db)
            raise RuntimeError('holy boundary fault')
        await original(db)
    monkeypatch.setattr(AsyncSession,'commit',faulty)
    with pytest.raises(RuntimeError,match='holy boundary fault'): await send(client,c,h,req)
    result=await send(client,c,h,req)
    assert await send(client,c,h,req)==result
    for row in (c,s,b): await db_session.refresh(row)
    assert sum(x['quantity'] for x in c.equipment['gear'])==2
    assert sum(bool(x.get('worn_visible')) for x in c.equipment['gear'])==1
    assert s.session_revision==1 and b.turn_states[c.id]['object_interaction_used']

async def test_detach_reuses_actual_item_identity_and_old_mount_receipt_cannot_reinstall_it(client,db_session,sample_session,created_knight):
    c,h=await create_caster(client,db_session,sample_session,created_knight,'Cleric')
    await hold(client,c,h,'weapon',0,False)
    original=await command(client,c,h,'shield');mounted=await send(client,c,h,original)
    uid=mounted['item_id']
    detached=await send(client,c,h,await command(client,c,h,'stowed',source='shield'))
    assert detached['item_id']==uid and 'holy_symbol' not in detached['equipment']['shield']
    assert sum(x.get('instance_id')==uid for x in detached['equipment']['gear'])==1
    assert await send(client,c,h,original)==mounted
    await db_session.refresh(c)
    assert 'holy_symbol' not in c.equipment['shield']
    assert material_error(c,{'name_en':'Mending'}) is not None

async def test_ai_continues_saved_shield_symbol_cast_with_mace_and_human_reclaims_receipt(client,db_session,fighter_battle,monkeypatch):
    from tests.integration.test_mending_executor import equip,broken
    from tests.integration.test_long_casting_player import start
    from tests.integration.test_ai_long_casting import ai,mock_enemy_turn
    from tests.integration.test_long_casting_handoff import control,reload
    from services.long_casting_clock_service import enter_combat_clock
    s,c,b,h=fighter_battle;equip(c);c.char_class='Cleric'
    # Trusted authored loadout; the saved intent and all turns use real endpoints.
    c.equipment={**c.equipment,'gear':c.equipment['gear'][1:],
        'weapons':[{'name':'Mace','equipped':True}],
        'shield':{'name':'Shield','equipped':True,'holy_symbol':{'name':'Holy Symbol','instance_id':'ai-symbol','quantity':1}}}
    enter_combat_clock(s,b);await db_session.commit()
    decision=mock_enemy_turn(monkeypatch,c.id)
    original,first=await start(client,s,c,h)
    await control(client,s,c,h)
    for n in range(1,11):
        req,result=await ai(client,db_session,s,b,h)
        assert result['spell_result']['credited_rounds']==n
        assert (await ai(client,db_session,s,b,h,req))[1]==result
        await ai(client,db_session,s,b,h)
    await reload(db_session,s,c,b)
    assert world_tick(s)==10 and decision.await_count==10 and result['spell_result']['phase']=='completed'
    key=next(x for x in c.equipment['gear'] if x.get('instance_id')=='key-1')
    assert key['physical_damage']['breaks'][0]['repaired'] and not key['physical_damage']['breaks'][1]['repaired']
    assert c.equipment['shield']['holy_symbol']['instance_id']=='ai-symbol'
    await control(client,s,c,h,'human')
    assert (await post(client,s,h,'start',original))['phase']=='completed'
