"""Actual create, level-up, legacy attribution, receipts and casting entries."""
import asyncio
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from models import Character
from services.bard_spell_learning_service import bard_spell_details
from services.magical_secrets_learning_service import KEY, ordinary_capacity, record, sources
from services.spell_reference_service import SpellReferenceIndex
from services.spell_service import spell_service
from tests.integration.test_third_caster_endpoints import created_knight, _prepare_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def bard(client, db, fixture, *, level=6, choices=None, subclass='Lore', **changes):
    _, headers, base = fixture
    details = bard_spell_details(spell_service)
    index = SpellReferenceIndex()
    selected = {index.canonical(v) for values in (choices or {}).values() for v in values}
    capacity = ordinary_capacity(level)
    spells = [s['name'] for s in details if 0 < s['level'] <= min(9, (level+1)//2) and s['name'] not in selected]
    cantrips = [s['name'] for s in details if s['level'] == 0 and s['name'] not in selected]
    payload = {**base, 'name':'奥秘学者', 'char_class':'Bard', 'subclass':subclass, 'level':level,
               'fighting_style':None, 'unrestricted_spells':[],
               'ability_scores':dict(str=10,dex=14,con=14,int=8,wis=10,cha=16),
               'known_spells':spells[:capacity['known_spells']], 'cantrips':cantrips[:capacity['cantrips']],
               **({'magical_secrets':choices} if choices is not None else {}), **changes}
    response = await client.post('/characters/create',headers=headers,json=payload)
    assert response.status_code == 200, response.text
    return await db.get(Character,response.json()['id']), headers, payload


@pytest.mark.parametrize('level,choices', [
    (6,{'lore_6':['Fireball','Magic Missile']}),
    (10,{'lore_6':['Fireball','Magic Missile'],'bard_10':['Fire Bolt','Sacred Flame']}),
    (14,{'lore_6':['Fireball','Magic Missile'],'bard_10':['Fire Bolt','Sacred Flame'],
         'bard_14':['Eldritch Blast','Thorn Whip']}),
    (18,{'lore_6':['Fireball','Magic Missile'],'bard_10':['Fire Bolt','Sacred Flame'],
         'bard_14':['Eldritch Blast','Thorn Whip'],'bard_18':['Ray of Frost','Chill Touch']}),
])
async def test_real_high_level_creation_separates_all_grants(client,db_session,created_knight,level,choices):
    c,h,payload = await bard(client,db_session,created_knight,level=level,choices=choices)
    assert len(c.known_spells) == len(payload['known_spells']) + 2
    assert len(c.cantrips) == len(payload['cantrips']) + sum(2 for k in choices if k != 'lore_6')
    assert set(record(c).grants) == set(choices)
    assert c.prepared_spells == c.known_spells
    old = deepcopy(c.class_resources)
    result = await client.get(f'/characters/{c.id}',headers=h)
    assert result.status_code == 200
    assert result.json()['derived']['magical_secrets']['ordinary_remaining'] == {'known_spells':0,'cantrips':0}
    await db_session.refresh(c)
    assert c.class_resources == old


async def test_creation_and_options_reject_runtime_misty_step_bard_mislabel(client,db_session,created_knight):
    _,h,payload = await bard(client,db_session,created_knight)
    bad = {**payload, 'known_spells':['Misty Step', *payload['known_spells'][1:]]}
    assert (await client.post('/characters/create',headers=h,json=bad)).status_code == 400
    options = (await client.get('/characters/options',headers=h)).json()
    misty = SpellReferenceIndex().canonical('Misty Step')
    assert misty not in options['class_spells']['Bard']
    assert len(options['magical_secrets_rules']['spells']) == 54
    assert options['starting_spell_progression']['Bard']['10']['spells'] == 12


@pytest.mark.parametrize('old,grant',[(5,'lore_6'),(9,'bard_10'),(13,'bard_14'),(17,'bard_18')])
async def test_level_up_grants_share_ordinary_budget_and_replay(client,db_session,created_knight,old,grant):
    c,h,_ = await bard(client,db_session,created_knight,level=old)
    before_known, before_cantrips = len(c.known_spells),len(c.cantrips)
    details = bard_spell_details(spell_service)
    learned = next(s['name'] for s in details if 0 < s['level'] <= (old+2)//2 and s['name'] not in c.known_spells)
    next_cantrip = next(s['name'] for s in details if s['level']==0 and s['name'] not in c.cantrips)
    req = {'request_id':str(uuid4()), 'expected_level':old,
           'magical_secrets':{grant:['Fire Bolt','Sacred Flame']},
           'learned_spells':[learned] if old==5 else [], 'learned_cantrips':[next_cantrip] if old==9 else []}
    url=f'/characters/{c.id}/level-up'
    first=await client.post(url,headers=h,json=req)
    assert first.status_code==200, first.text
    assert (await client.post(url,headers=h,json=req)).json()==first.json()
    await db_session.refresh(c)
    assert c.level==old+1 and len(c.known_spells)==before_known+(1 if old==5 else 0)
    assert len(c.cantrips)==before_cantrips+2+(1 if old==9 else 0)
    assert grant in record(c).grants


async def test_level_ten_cannot_also_take_two_ordinary_spells(client,db_session,created_knight):
    c,h,_=await bard(client,db_session,created_knight,level=9)
    selected=[s['name'] for s in bard_spell_details(spell_service) if 0<s['level']<=5 and s['name'] not in c.known_spells][:2]
    response=await client.post(f'/characters/{c.id}/level-up',headers=h,json={
        'request_id':str(uuid4()),'expected_level':9,'learned_spells':selected,
        'magical_secrets':{'bard_10':['Fire Bolt','Sacred Flame']}})
    assert response.status_code==400,response.text
    await db_session.refresh(c)
    assert c.level==9 and not record(c).grants


@pytest.mark.parametrize('bound',[False,True])
async def test_legacy_selection_parallel_retry_and_changed_payload(client,db_session,created_knight,sample_session,bound):
    c,h,_=await bard(client,db_session,created_knight)
    c.class_resources={k:v for k,v in c.class_resources.items() if k!=KEY}
    if bound:
        c.session_id=sample_session.id; sample_session.player_character_id=c.id
    await db_session.commit()
    req={'request_id':str(uuid4()),'expected_level':6,'magical_secrets':{'lore_6':['Fireball','Magic Missile']},
         **({'expected_session_revision':sample_session.session_revision or 0} if bound else {})}
    url=f'/characters/{c.id}/magical-secrets'
    a,b=await asyncio.gather(*(client.post(url,headers=h,json=req) for _ in range(2)))
    assert a.status_code==b.status_code==200,(a.text,b.text)
    assert a.json()==b.json()
    await db_session.refresh(c)
    saved=deepcopy(c.class_resources)
    assert (await client.post(url,headers=h,json={**req,'adopt_existing':True})).status_code==409
    assert (await client.post(url,headers=h,json={**req,'request_id':str(uuid4())})).status_code==409
    await db_session.refresh(c)
    assert c.class_resources==saved


async def test_legacy_full_table_requires_explicit_attribution_without_removing_spells(client,db_session,created_knight):
    c,h,_=await bard(client,db_session,created_knight,level=10,subclass='Valor')
    c.class_resources={k:v for k,v in c.class_resources.items() if k not in (KEY,'spell_identity_record')}
    details=bard_spell_details(spell_service)
    c.known_spells=[s['name'] for s in details if 0<s['level']<=5][:14]
    await db_session.commit()
    old=deepcopy(c.known_spells)
    index=SpellReferenceIndex()
    adopted=[v for v in old if index.identity_id(v)][:2]
    response=await client.post(f'/characters/{c.id}/magical-secrets',headers=h,json={
        'request_id':str(uuid4()),'expected_level':10,'magical_secrets':{'bard_10':adopted},'adopt_existing':True})
    assert response.status_code==200,response.text
    await db_session.refresh(c)
    assert c.known_spells==old and len(sources(c))==2


@pytest.mark.parametrize('stage',['before','after'])
async def test_learning_commit_fault_recovers_original_selection_once(client,db_session,created_knight,monkeypatch,stage):
    c,h,_=await bard(client,db_session,created_knight)
    request={'request_id':str(uuid4()),'expected_level':6,'magical_secrets':{'lore_6':['Fireball','Magic Missile']}}
    original=AsyncSession.commit
    failed=False
    async def fail(db):
        nonlocal failed
        if not failed:
            failed=True
            if stage=='after': await original(db)
            raise HTTPException(503,'test commit fault')
        return await original(db)
    monkeypatch.setattr(AsyncSession,'commit',fail)
    url=f'/characters/{c.id}/magical-secrets'
    assert (await client.post(url,headers=h,json=request)).status_code==503
    recovered=await client.post(url,headers=h,json=request)
    assert recovered.status_code==200,recovered.text
    assert (await client.post(url,headers=h,json=request)).json()==recovered.json()
    await db_session.refresh(c)
    assert len(c.known_spells)==11 and len(sources(c))==2


@pytest.mark.parametrize('spell,rank',[('Fire Bolt',0),('Sacred Flame',0),('Magic Missile',1),('Fireball',3)])
@pytest.mark.parametrize('multiplayer',[False,True])
async def test_actual_secret_cast_binds_bard_origin_and_costs_once(client,db_session,created_knight,
        sample_session,sample_user,combat_server_dice,spell,rank,multiplayer):
    from services.cantrip_source_service import CAST_KEY
    c,h,_=await bard(client,db_session,created_knight,choices={'lore_6':[spell,'Mending']})
    c.equipment={'gear':[{'name':'Lute','instance_id':'lute-1','held':True}]}
    combat=await _prepare_battle(db_session,c,sample_session,sample_user,multiplayer)
    before=deepcopy(c.spell_slots)
    combat_server_dice(d20=[12]*8,damage=[3]*12)
    url=f'/game/combat/{sample_session.id}'
    pending=await client.post(url+'/spell-roll',headers=h,json={'request_id':str(uuid4()),
        'combat_id':combat.id,'caster_id':c.id,'expected_turn_token':f'1:0:{c.id}',
        'spell_name':spell,'spell_level':rank,'target_id':'target'})
    assert pending.status_code==200,pending.text
    await db_session.refresh(combat)
    bound=combat.turn_states[c.id]['pending_spell'][CAST_KEY]
    assert bound['source']=={'id':'magical_secrets:lore_6:0','spellcasting_class':'Bard','ability':'cha'}
    assert bound['spell_save_dc']==14 and bound['spell_attack_bonus']==6
    confirm={'pending_spell_id':pending.json()['pending_spell_id']}
    done=await client.post(url+'/spell-confirm',headers=h,json=confirm)
    assert done.status_code==200,done.text
    if spell=='Fire Bolt': assert done.json()['dice_detail']['attack_roll']['attack_total']==18
    assert (await client.post(url+'/spell-confirm',headers=h,json=confirm)).json()==done.json()
    await db_session.refresh(c)
    expected=deepcopy(before)
    if rank: expected[{1:'1st',3:'3rd'}[rank]]-=1
    assert c.spell_slots==expected


async def test_unknown_secret_components_reject_before_payment(client,db_session,created_knight,
        sample_session,sample_user):
    c,h,_=await bard(client,db_session,created_knight,choices={'lore_6':['Thorn Whip','Magic Missile']})
    combat=await _prepare_battle(db_session,c,sample_session,sample_user,False)
    before=deepcopy(c.spell_slots)
    denied=await client.post(f'/game/combat/{sample_session.id}/spell-roll',headers=h,json={
        'request_id':str(uuid4()),'combat_id':combat.id,'caster_id':c.id,'expected_turn_token':f'1:0:{c.id}',
        'spell_name':'Thorn Whip','spell_level':0,'target_id':'target'})
    assert denied.status_code==409 and '成分尚未核实' in denied.text,denied.text
    await db_session.refresh(c); await db_session.refresh(combat)
    assert c.spell_slots==before and not combat.turn_states.get(c.id,{}).get('action_used')


async def test_secret_replacement_http_preserves_source_and_shared_budget(client,db_session,created_knight):
    c,h,_=await bard(client,db_session,created_knight,choices={'lore_6':['Fireball','Magic Missile']})
    details=bard_spell_details(spell_service)
    # Choose two reviewed Bard spells outside the current inventory.
    index=SpellReferenceIndex()
    candidates=[s['name'] for s in details if 0<s['level']<=4 and index.identity_id(s['name'])
                and s['name'] not in c.known_spells]
    assert len(candidates)>=2
    req={'request_id':str(uuid4()),'expected_level':6,'learned_spells':[candidates[1]],
         'spell_replacements':[{'old_spell':'Fireball','new_spell':candidates[0]}]}
    url=f'/characters/{c.id}/level-up'
    bad=await client.post(url,headers=h,json={**req,'spell_replacements':[
        {'old_spell':'Fireball','new_spell':'Misty Step'}]})
    assert bad.status_code==400,bad.text
    twice=await client.post(url,headers=h,json={**req,'spell_replacements':[
        *req['spell_replacements'],{'old_spell':'Magic Missile','new_spell':candidates[1]}]})
    assert twice.status_code==400,twice.text
    done=await client.post(url,headers=h,json=req)
    assert done.status_code==200,done.text
    assert (await client.post(url,headers=h,json=req)).json()==done.json()
    await db_session.refresh(c)
    slot=record(c).grants['lore_6'].slots[0]
    assert slot.initial_spell_id==index.identity_id('Fireball')
    assert slot.spell_id==index.identity_id(candidates[0]) and slot.replacements[0].bard_level==7
    assert sources(c)[0]['id']=='magical_secrets:lore_6:0' and len(c.known_spells)==12


from services.cantrip_source_service import CAST_KEY

@pytest.mark.parametrize('spell',['Fire Bolt','Magic Missile'])
async def test_paid_ready_release_retains_charisma_after_source_record_changes(client,db_session,created_knight,
        sample_session,sample_user,combat_server_dice,combat_turn_intent,spell):
    from tests.ready_trigger_helpers import post_with_ready_release
    c,h,_=await bard(client,db_session,created_knight,choices={'lore_6':[spell,'Mending']})
    c.equipment={}
    combat=await _prepare_battle(db_session,c,sample_session,sample_user,False)
    target=Character(id=str(uuid4()),session_id=sample_session.id,user_id=c.user_id,is_player=False,
        name='Moving target',char_class='Fighter',race='Human',level=1,hp_current=100,
        ability_scores={**c.ability_scores,'dex':10},derived={'hp_max':100,'ac':10,'speed':30},
        conditions=[],condition_durations={},class_resources={},equipment={})
    db_session.add(target)
    sample_session.game_state={**sample_session.game_state,'companion_ids':[target.id]}
    combat.turn_order=[combat.turn_order[0],{'character_id':target.id,'name':target.name},combat.turn_order[1]]
    combat.entity_positions={**combat.entity_positions,'target':{'x':20,'y':20},target.id:{'x':7,'y':5}}
    await db_session.commit()
    url=f'/game/combat/{sample_session.id}'
    ready=await client.post(url+'/ready-action',headers=h,json={'entity_id':c.id,'action_type':'spell',
        'target_id':target.id,'trigger':'target_moves','trigger_match':'enters_reach',
        'spell_name':spell,'spell_level':1 if spell=='Magic Missile' else 0,'expected_turn_token':f'1:0:{c.id}'})
    assert ready.status_code==200,ready.text
    assert ready.json()['ready_action'][CAST_KEY]['source']['id']=='magical_secrets:lore_6:0'
    await db_session.refresh(c)
    slots=deepcopy(c.spell_slots)
    c.class_resources={k:v for k,v in c.class_resources.items() if k!=KEY}; c.equipment={}; c.ability_scores={**c.ability_scores,'cha':3}; await db_session.commit()
    ended=await client.post(url+'/end-turn',headers=h,json=await combat_turn_intent(sample_session.id))
    assert ended.status_code==200,ended.text
    combat_server_dice(d20=[8 if spell=='Fire Bolt' else 12],damage=[3])
    req={'entity_id':target.id,'to_x':6,'to_y':5,'combat_id':combat.id,
         'expected_turn_token':f'1:1:{target.id}','request_id':str(uuid4())}
    done=await post_with_ready_release(client,url,'/move',headers=h,json=req)
    assert done.status_code==200,done.text
    await db_session.refresh(target); await db_session.refresh(c)
    assert target.hp_current==(88 if spell=='Magic Missile' else 94) and c.spell_slots==slots,done.text
    assert (await client.post(url+'/move',headers=h,json=req)).json()==done.json()


async def test_formal_ai_control_casts_secret_cantrip_once(client, db_session, created_knight,
        sample_session, sample_user, combat_server_dice, monkeypatch):
    from unittest.mock import AsyncMock
    from services import ai_combat_agent
    from tests.integration.test_long_casting_handoff import control
    c, h, _ = await bard(client, db_session, created_knight, choices={"lore_6":["Fire Bolt","Mending"]})
    c.equipment = {}; combat = await _prepare_battle(db_session, c, sample_session, sample_user, False)
    slots=deepcopy(c.spell_slots)
    await control(client, sample_session, c, h)
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '火焰射线',
        'target_id': 'target', 'reason': 'Tome cantrip', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(d20=[8], damage=[3])
    req = {'combat_id': combat.id, 'expected_turn_token': f'1:0:{c.id}'}
    url = f'/game/combat/{sample_session.id}/ai-turn'
    done = await client.post(url, headers=h, json=req)
    assert done.status_code == 200, done.text
    await db_session.refresh(sample_session); await db_session.refresh(c)
    assert sample_session.game_state['enemies'][0]['hp_current'] == 194, done.text
    assert c.spell_slots == slots
    assert (await client.post(url, headers=h, json=req)).status_code == 409
    await db_session.refresh(sample_session)
    assert sample_session.game_state['enemies'][0]['hp_current'] == 194
    assert decision.await_count == 1


async def test_formal_room_handoff_preserves_learning_receipt_and_pending_origin(client, db_session,
        created_knight, sample_session, sample_user, combat_server_dice):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    c, guest_headers, _ = await bard(client, db_session, created_knight, cantrips=['Light','Mage Hand','Minor Illusion'])
    s = sample_session
    c.session_id = s.id; s.player_character_id = c.id
    host = User(id=str(uuid4()), username='racial-host', password_hash='unused')
    db_session.add(host); await db_session.flush()
    s.is_multiplayer, s.host_user_id, s.room_code = True, host.id, 'RACIAL71'
    db_session.add_all([SessionMember(session_id=s.id, user_id=host.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id, user_id=sample_user.id, character_id=c.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    host_headers = {'Authorization': 'Bearer ' + create_token(host.id, host.username)}
    learning = {'request_id': str(uuid4()), 'expected_level': 6,
                'expected_session_revision': s.session_revision or 0, 'magical_secrets': {'lore_6':['Fire Bolt','Mending']}}
    learning_url = f'/characters/{c.id}/magical-secrets'
    first = await client.post(learning_url, headers=guest_headers, json=learning)
    assert first.status_code == 200, first.text
    await db_session.refresh(c)
    c.equipment = {}
    slots=deepcopy(c.spell_slots)
    combat = await _prepare_battle(db_session, c, s, sample_user, False)
    s.game_state = {**s.game_state, 'multiplayer': {'game_started': True, 'current_speaker_user_id': sample_user.id}}
    await db_session.commit()
    combat_server_dice(d20=[12], damage=[3])
    url = f'/game/combat/{s.id}'
    pending = await client.post(url+'/spell-roll', headers=guest_headers, json={
        'request_id': str(uuid4()), 'combat_id': combat.id, 'caster_id': c.id,
        'expected_turn_token': f'1:0:{c.id}', 'spell_name': 'Fire Bolt', 'spell_level': 0, 'target_id': 'target'})
    assert pending.status_code == 200, pending.text
    assert (await client.post(f'/game/rooms/{s.id}/leave', headers=guest_headers)).status_code == 200
    claimed = await client.post(f'/game/rooms/{s.id}/claim-character', headers=host_headers, json={'character_id': c.id})
    assert claimed.status_code == 200, claimed.text
    assert (await client.post(learning_url, headers=guest_headers, json=learning)).status_code == 403
    assert (await client.post(learning_url, headers=host_headers, json=learning)).json() == first.json()
    confirm = {'pending_spell_id': pending.json()['pending_spell_id']}
    assert (await client.post(url+'/spell-confirm', headers=guest_headers, json=confirm)).status_code == 403
    done = await client.post(url+'/spell-confirm', headers=host_headers, json=confirm)
    assert done.status_code == 200, done.text
    assert done.json()['dice_detail']['attack_roll']['attack_total'] == 18
    assert (await client.post(url+'/spell-confirm', headers=host_headers, json=confirm)).json() == done.json()
    await db_session.refresh(c); await db_session.refresh(s)
    assert len(sources(c)) == 2 and c.spell_slots == slots and len(c.cantrips) == 5
    assert s.game_state['enemies'][0]['hp_current'] == 194


@pytest.mark.parametrize('blocked',['combat','revision','level','stranger'])
async def test_learning_rechecks_current_authority_before_mutating(client,db_session,created_knight,sample_session,blocked):
    from api.auth import create_token
    from models import User
    c,h,_=await bard(client,db_session,created_knight)
    c.session_id=sample_session.id; sample_session.player_character_id=c.id
    req={'request_id':str(uuid4()),'expected_level':6,'magical_secrets':{'lore_6':['Fire Bolt','Mending']},
         'expected_session_revision':sample_session.session_revision or 0}
    if blocked=='combat': sample_session.combat_active=True
    if blocked=='revision': req['expected_session_revision']=999
    if blocked=='level': req['expected_level']=4
    if blocked=='stranger':
        stranger=User(id=str(uuid4()),username='tome-stranger',password_hash='unused'); db_session.add(stranger)
        h={'Authorization':'Bearer '+create_token(stranger.id,stranger.username)}
    await db_session.commit(); before=deepcopy(c.equipment),deepcopy(c.class_resources)
    result=await client.post(f'/characters/{c.id}/magical-secrets',headers=h,json=req)
    assert result.status_code==(403 if blocked=='stranger' else 409),result.text
    await db_session.refresh(c)
    assert (c.equipment,c.class_resources)==before and not c.level_up_receipts


@pytest.mark.parametrize('lose_source',[False,True])
async def test_secret_mending_uses_held_bard_instrument_and_tracks_live_origin(client,db_session,
        created_knight,sample_session,lose_source):
    from tests.integration.test_long_casting_player import view,body,post
    from tests.integration.test_mending_metamagic import finish
    from services.long_casting_clock_service import world_tick
    c,h,_=await bard(client,db_session,created_knight,choices={'lore_6':['Mending','Fire Bolt']})
    s=sample_session
    c.session_id=s.id; s.player_character_id=c.id
    c.equipment={'gear':[{'name':'Lute','instance_id':'lute-1','held':True},
        {'name':'Broken key','instance_id':'key-1','quantity':1,'charges':0,
         'physical_damage':{'version':1,'breaks':[{'id':'split','description':'One split',
         'dimensions_inches':[12,0,0],'parts_present':True}]}}]}
    await db_session.commit()
    state=await view(client,s,c,h)
    request=body(c,state,spell_name='Mending',target={'item_id':'key-1','break_id':'split'},
        learning_source='magical_secrets:lore_6:0')
    first=await post(client,s,h,'start',request)
    if lose_source:
        await db_session.refresh(c)
        # A different valid grant cannot silently substitute for this one.
        c.class_resources={k:v for k,v in c.class_resources.items() if k!=KEY}
        await db_session.commit()
        state=await view(client,s,c,h)
        assert state['casting']['interruption_reason']=='learning_source_lost'
        done=await post(client,s,h,'continue',body(c,state,casting_id=first['casting_id']))
        assert done['phase']=='interrupted'
    else:
        done=await finish(client,s,c,h,first)
        assert done['phase']=='completed'
    await db_session.refresh(c); await db_session.refresh(s)
    assert world_tick(s)==(1 if lose_source else 10)
    assert bool(c.equipment['gear'][1]['physical_damage']['breaks'][0].get('repaired')) is not lose_source
    assert c.equipment['gear'][1]['charges']==0
    assert (await post(client,s,h,'start',request))['phase']==done['phase']


@pytest.mark.parametrize('spell,rank',[('Fire Bolt',0),('Magic Missile',1),('Fireball',3)])
async def test_direct_secret_cast_replay_costs_once(client,db_session,created_knight,sample_session,
        sample_user,combat_server_dice,spell,rank):
    c,h,_=await bard(client,db_session,created_knight,choices={'lore_6':[spell,'Mending']})
    c.equipment={'gear':[{'name':'Lute','instance_id':'lute-1','held':True}]}
    combat=await _prepare_battle(db_session,c,sample_session,sample_user,False)
    before=deepcopy(c.spell_slots)
    combat_server_dice(d20=[12]*8,damage=[3]*12)
    req={'request_id':str(uuid4()),'combat_id':combat.id,'caster_id':c.id,
         'expected_turn_token':f'1:0:{c.id}','spell_name':spell,'spell_level':rank,'target_id':'target'}
    url=f'/game/combat/{sample_session.id}/spell'
    done=await client.post(url,headers=h,json=req)
    if spell=='Fire Bolt':
        assert done.status_code==400 and 'spell-roll' in done.text
        await db_session.refresh(c);await db_session.refresh(combat)
        assert c.spell_slots==before and not combat.turn_states.get(c.id,{}).get('action_used')
        return
    assert done.status_code==200,done.text
    assert (await client.post(url,headers=h,json=req)).json()==done.json()
    await db_session.refresh(c);await db_session.refresh(sample_session)
    if rank: before[{1:'1st',3:'3rd'}[rank]]-=1
    assert c.spell_slots==before and sample_session.game_state['enemies'][0]['hp_current']<200


async def test_secret_counterspell_reaction_uses_charisma_against_higher_slot(client,db_session,
        created_knight,sample_session,sample_user,monkeypatch):
    from services.dnd_rules import calc_derived
    from tests.integration.test_long_casting_counterspell import start_request,begin,prompt,choice,react
    c,h,_=await bard(client,db_session,created_knight,choices={'lore_6':['Counterspell','Mending']})
    c.equipment={'gear':[{'name':'Lute','instance_id':'lute-1','held':True},
        {'name':'Broken key','instance_id':'key-1','quantity':1,
         'physical_damage':{'version':1,'breaks':[{'id':'split','description':'One split',
         'dimensions_inches':[12,0,0],'parts_present':True}]}}]}
    s=sample_session;combat=await _prepare_battle(db_session,c,s,sample_user,False)
    c.derived=calc_derived('Bard',6,c.ability_scores,'Lore')
    enemies=deepcopy(s.game_state['enemies'])
    enemies[0].update(known_spells=['Counterspell'],prepared_spells=['Counterspell'],spell_slots={'4th':1},
        char_class='Wizard',level=7,equipment={},class_resources={},
        derived={'ac':10,'hp_max':200,'spell_ability':'int','ability_modifiers':{'int':3}})
    s.game_state={**s.game_state,'enemies':enemies};await db_session.commit()
    # 11 + CHA 3 succeeds at DC 14; INT -1 would fail.
    monkeypatch.setattr('services.long_casting_counterspell_service.roll_dice',lambda _: {'rolls':[11]})
    first=await begin(db_session,s,start_request(s,c,combat))
    assert first['awaiting_reaction']
    pending=await prompt(client,s,c,h)
    req=choice(c,combat,pending,spell_slot_level=3)
    result=await react(client,s,h,req)
    assert result['phase']=='casting' and not result['awaiting_reaction']
    assert await react(client,s,h,req)==result
    await db_session.refresh(c);assert c.spell_slots['3rd']==2
