"""Actual create/upgrade/fill commands and their private retry ledger."""
from copy import deepcopy
from uuid import uuid4
import pytest
from fastapi import HTTPException
from models import Character
from tests.integration.test_third_caster_endpoints import created_knight  # noqa: F401
from tests.integration.test_access_boundaries import _register, _h
from tests.integration.test_character_controllers import room, auth  # noqa: F401

pytestmark=pytest.mark.integration

async def sorcerer(client,db,fixture,level=3,choices=None):
    from services.dnd_rules import get_cantrips_count
    _,h,base=fixture
    payload={**base,'name':'超魔学徒','char_class':'Sorcerer','subclass':'Draconic Bloodline',
        'fighting_style':None,'level':level,'unrestricted_spells':[],
        'known_spells':['Magic Missile','Shield'],
        'cantrips':['Mending','Fire Bolt','Mage Hand','Light','Ray of Frost','Shocking Grasp'][:get_cantrips_count('Sorcerer',level)]}
    if choices is not None: payload['metamagic_choices']=choices
    response=await client.post('/characters/create',headers=h,json=payload)
    assert response.status_code==200,response.text
    return await db.get(Character,response.json()['id']),h,payload

def command(hero,choices,session=None):
    return {'request_id':str(uuid4()),'expected_level':hero.level,'metamagic_choices':choices,
        **({'expected_session_revision':session.session_revision or 0} if session else {})}

@pytest.mark.parametrize('level,choices',[(3,['distant','subtle']),
    (10,['subtle','extended','careful']),(17,['distant','subtle','quickened','twinned'])])
async def test_real_creation_saves_all_choices_and_support_is_explicit(client,db_session,created_knight,level,choices):
    hero,h,_=await sorcerer(client,db_session,created_knight,level,choices)
    assert hero.class_resources['metamagic_known']==choices
    assert hero.class_resources['sorcery_points']==level
    snapshot=await client.get(f'/characters/{hero.id}',headers=h)
    assert snapshot.json()['class_resources']['metamagic_known']==choices
    options=(await client.get('/characters/options',headers=h)).json()['metamagic_options']
    assert len(options)==8 and '待接入' in options['distant']['support']

@pytest.mark.parametrize('old,new,previous,selected',[
    (2,3,None,['subtle','distant']),
    (9,10,['subtle','distant'],['subtle','distant','extended']),
    (16,17,['subtle','distant','extended'],['subtle','distant','extended','quickened'])])
async def test_actual_advancement_preserves_spent_points_and_private_replay(client,db_session,created_knight,old,new,previous,selected):
    hero,h,_=await sorcerer(client,db_session,created_knight,old,previous)
    hero.class_resources={**hero.class_resources,'sorcery_points':0};await db_session.commit()
    req={'request_id':str(uuid4()),'expected_level':old,'metamagic_choices':selected}
    url=f'/characters/{hero.id}/level-up'
    result=await client.post(url,headers=h,json=req)
    assert result.status_code==200,result.text
    again=await client.post(url,headers=h,json=req)
    assert again.status_code==200 and again.json()==result.json()
    await db_session.refresh(hero)
    assert hero.level==new and hero.class_resources['metamagic_known']==selected
    assert hero.class_resources['sorcery_points']==1
    denied=await client.post(url,headers=h,json={**req,'metamagic_choices':list(reversed(selected))})
    assert denied.status_code==409

@pytest.mark.parametrize('wrong',[['subtle','subtle'],['subtle'],['invented','distant'],['subtle','distant','extended']])
async def test_invalid_creation_is_rejected(client,db_session,created_knight,wrong):
    hero,h,payload=await sorcerer(client,db_session,created_knight)
    response=await client.post('/characters/create',headers=h,json={**payload,'metamagic_choices':wrong})
    assert response.status_code==400,response.text

@pytest.mark.parametrize('bound',[False,True])
async def test_legacy_capstone_fill_is_free_immutable_private_and_replayable(client,db_session,created_knight,sample_session,bound):
    hero,h,_=await sorcerer(client,db_session,created_knight,20)
    hero.class_resources={key:value for key,value in hero.class_resources.items() if key!='metamagic_known'}
    hero.class_resources={**hero.class_resources,'sorcery_points':0}
    s=sample_session if bound else None
    if s: hero.session_id=s.id;s.player_character_id=hero.id
    await db_session.commit()
    before=deepcopy((hero.hp_current,hero.spell_slots,hero.equipment))
    req=command(hero,['quickened','extended','distant','subtle'],s)
    url=f'/characters/{hero.id}/metamagic'
    result=await client.post(url,headers=h,json=req)
    assert result.status_code==200,result.text
    for item in [hero,*([s] if s else [])]: await db_session.refresh(item)
    assert hero.class_resources['metamagic_known']==req['metamagic_choices']
    assert hero.class_resources['sorcery_points']==0 and (hero.hp_current,hero.spell_slots,hero.equipment)==before
    revision=s.session_revision if s else None
    replay=await client.post(url,headers=h,json=req)
    assert replay.status_code==200 and replay.json()==result.json()
    if s:
        await db_session.refresh(s);assert s.session_revision==revision
    conflict=await client.post(url,headers=h,json={**req,'metamagic_choices':['quickened','extended','careful','subtle']})
    assert conflict.status_code==409
    replace=await client.post(url,headers=h,json=command(hero,['quickened','extended','careful','subtle'],s))
    assert replace.status_code==400
    outsider=await _register(client,'metamagic-outsider-'+str(uuid4())[:8])
    denied=await client.post(url,headers=_h(outsider['token']),json=req)
    assert denied.status_code==403
    assert 'level_up_receipts' not in (await client.get(f'/characters/{hero.id}',headers=h)).text

@pytest.mark.parametrize('fault',['before','after'])
async def test_fill_recovers_both_sides_of_commit_and_after_campaign_binding(client,db_session,created_knight,sample_session,monkeypatch,fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    hero,h,_=await sorcerer(client,db_session,created_knight,10)
    req=command(hero,['quickened','extended','subtle'])
    url=f'/characters/{hero.id}/metamagic'
    original=AsyncSession.commit
    fired=False
    async def commit(db):
        nonlocal fired
        if not fired:
            fired=True
            if fault=='after': await original(db)
            raise HTTPException(503,'metamagic test fault')
        await original(db)
    monkeypatch.setattr(AsyncSession,'commit',commit)
    failed=await client.post(url,headers=h,json=req)
    assert failed.status_code==503,failed.text
    monkeypatch.setattr(AsyncSession,'commit',original)
    recovered=await client.post(url,headers=h,json=req)
    assert recovered.status_code==200,recovered.text
    await db_session.refresh(hero)
    hero.session_id=sample_session.id;sample_session.player_character_id=hero.id;sample_session.combat_active=True
    await db_session.commit()
    again=await client.post(url,headers=h,json=req)
    assert again.status_code==200 and again.json()==recovered.json()
    await db_session.refresh(hero)
    assert len(hero.level_up_receipts['entries'])==1

async def test_old_upgrade_receipt_payload_without_new_field_remains_valid(client,db_session,created_knight):
    hero,h,_=await sorcerer(client,db_session,created_knight,2)
    req={'request_id':str(uuid4()),'expected_level':2}
    url=f'/characters/{hero.id}/level-up'
    first=await client.post(url,headers=h,json=req);assert first.status_code==200,first.text
    await db_session.refresh(hero)
    saved=hero.level_up_receipts['entries'][req['request_id']]
    assert 'metamagic_choices' not in saved['payload']
    assert (await client.post(url,headers=h,json={**req,'metamagic_choices':None})).json()==first.json()

async def test_fill_refuses_combat_stale_version_and_changed_level(client,db_session,created_knight,sample_session):
    hero,h,_=await sorcerer(client,db_session,created_knight,10)
    s=sample_session;hero.session_id=s.id;s.player_character_id=hero.id;await db_session.commit()
    req=command(hero,['quickened','extended','subtle'],s)
    url=f'/characters/{hero.id}/metamagic'
    for overrides in ({'expected_level':9},{'expected_session_revision':999}):
        response=await client.post(url,headers=h,json={**req,**overrides})
        assert response.status_code==409,response.text
    s.combat_active=True;await db_session.commit()
    response=await client.post(url,headers=h,json=req)
    assert response.status_code==409,response.text
    await db_session.refresh(hero);assert hero.class_resources['metamagic_known']==['quickened','extended']

@pytest.mark.parametrize('known',[False,True])
async def test_actual_quickened_cast_checks_learning_and_pays_once(client,db_session,created_knight,sample_session,sample_user,known):
    from tests.integration.test_third_caster_endpoints import _prepare_battle
    choices=['quickened','subtle'] if known else ['distant','subtle']
    hero,h,_=await sorcerer(client,db_session,created_knight,3,choices)
    combat=await _prepare_battle(db_session,hero,sample_session,sample_user,False)
    req={'request_id':str(uuid4()),'combat_id':combat.id,'caster_id':hero.id,'expected_turn_token':f'1:0:{hero.id}',
        'spell_name':'Magic Missile','spell_level':1,'target_id':'target','metamagic':'quickened'}
    url=f'/game/combat/{sample_session.id}'
    result=await client.post(url+'/spell-roll',headers=h,json=req)
    if not known:
        assert result.status_code==400 and '尚未学习' in result.text
        await db_session.refresh(hero);await db_session.refresh(combat)
        assert hero.class_resources['sorcery_points']==3 and not combat.turn_states.get(hero.id,{}).get('bonus_action_used')
        return
    assert result.status_code==200,result.text
    confirm={'pending_spell_id':result.json()['pending_spell_id']}
    done=await client.post(url+'/spell-confirm',headers=h,json=confirm)
    assert done.status_code==200,done.text
    replay=await client.post(url+'/spell-confirm',headers=h,json=confirm)
    assert replay.status_code==200 and replay.json()==done.json()
    await db_session.refresh(hero);await db_session.refresh(combat)
    assert hero.class_resources['sorcery_points']==1 and combat.turn_states[hero.id]['bonus_action_used']

async def test_two_users_and_ai_handoff_recheck_current_operator_before_replay(client,db_session,room):
    from services.character_control_service import set_character_control
    s,host,hero,guest,_,*_=room
    hero.char_class='Sorcerer';hero.level=20;hero.class_resources={'sorcery_points':0}
    await db_session.commit()
    req=command(hero,['quickened','extended','distant','subtle'],s)
    url=f'/characters/{hero.id}/metamagic'
    first=await client.post(url,headers=auth(host),json=req)
    assert first.status_code==200,first.text
    for row in (s,hero): await db_session.refresh(row)
    set_character_control(s,hero,user_id=guest.id);await db_session.commit()
    assert (await client.post(url,headers=auth(host),json=req)).status_code==403
    recovered=await client.post(url,headers=auth(guest),json=req)
    assert recovered.status_code==200 and recovered.json()==first.json()
    for row in (s,hero): await db_session.refresh(row)
    set_character_control(s,hero,user_id=None);await db_session.commit()
    assert (await client.post(url,headers=auth(guest),json=req)).status_code==403
    # The host operates delegated AI characters; learning is never selected by a model.
    host_replay=await client.post(url,headers=auth(host),json=req)
    assert host_replay.status_code==200 and host_replay.json()==first.json()
    await db_session.refresh(hero)
    assert hero.class_resources['sorcery_points']==0 and hero.class_resources['metamagic_known']==req['metamagic_choices']
