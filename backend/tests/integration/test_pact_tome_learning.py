"""Formal 2014 Tome learning, independent book identity, and paid spell origins."""
import asyncio
from copy import deepcopy
from uuid import uuid4
import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from models import Character
from services.pact_tome_service import grant, record, has_book, names
from services.cantrip_source_service import CAST_KEY
from services.spell_service import SPELL_REGISTRY
from tests.integration.test_third_caster_endpoints import created_knight, _prepare_battle  # noqa: F401
from tests.integration.test_long_casting_player import player_cast, view, body, post  # noqa: F401
from tests.integration.test_mending_metamagic import finish

pytestmark = pytest.mark.integration
CANTRIPS = [s['name_en'] for s in SPELL_REGISTRY.values() if s.get('level') == 0]


async def warlock(client, db, fixture, choices=None, **overrides):
    _, headers, base = fixture
    payload = {**base, 'name':'书契学徒', 'race':'Human', 'char_class':'Warlock',
        'subclass':None, 'fighting_style':None, 'level':3,
        'ability_scores':dict(str=10,dex=14,con=14,int=8,wis=10,cha=16),
        'cantrips':['Eldritch Blast','Chill Touch'],
        'known_spells':[name for name,s in SPELL_REGISTRY.items() if s.get('name_en') in
                        ['Hex','Armor of Agathys','Hellish Rebuke','Misty Step']], 'unrestricted_spells':[],
        **({'tome_cantrips':choices} if choices is not None else {}), **overrides}
    response = await client.post('/characters/create', headers=headers, json=payload)
    assert response.status_code == 200, response.text
    return await db.get(Character, response.json()['id']), headers, payload


@pytest.mark.parametrize('spell', CANTRIPS)
async def test_create_any_registered_class_cantrip_without_using_class_quota(client, db_session, created_knight, spell):
    others = [name for name in ['Fire Bolt','Sacred Flame','Mending'] if name != spell][:2]
    c, h, _ = await warlock(client, db_session, created_knight, [spell,*others])
    row = record(c)
    assert row and has_book(c) and len(row.spell_ids) == 3
    assert c.cantrips == [name for spell in ['Eldritch Blast','Chill Touch'] for name,s in SPELL_REGISTRY.items()
                          if s.get('name_en')==spell] and len(c.known_spells) == 4
    assert len([i for i in c.equipment['gear'] if isinstance(i,dict) and i.get('instance_id')==row.book_id]) == 1
    data = (await client.get(f'/characters/{c.id}',headers=h)).json()
    assert data['derived']['pact_tome']['book_present']
    if spell not in ['Eldritch Blast','Chill Touch']:
        preview = next(v for n,v in data['derived']['cantrip_casting'].items() if v['learning_source'].startswith('pact:tome:'))
        assert preview['spell_ability']=='cha' and preview['spell_save_dc']==13 and preview['spell_attack_bonus']==5


@pytest.mark.parametrize('choices', [['Fire Bolt','fire bolt','Mending'],['Fire Bolt','Magic Missile','Light'],
    ['invented','Light','Mending'],['5e_2024:spell:fire-bolt','Light','Mending']])
async def test_invalid_tome_choices_do_not_create_character(client, db_session, created_knight, choices):
    _, h, payload = await warlock(client, db_session, created_knight)
    response = await client.post('/characters/create',headers=h,json={**payload,'tome_cantrips':choices})
    assert response.status_code == 400, response.text


@pytest.mark.parametrize('bound',[False,True])
async def test_legacy_learning_is_one_time_and_replays_exact_command(client, db_session, created_knight, sample_session, bound):
    c,h,_ = await warlock(client, db_session, created_knight)
    if bound:
        c.session_id=sample_session.id; sample_session.player_character_id=c.id
        await db_session.commit()
    before=deepcopy(c.class_resources)
    assert not (await client.get(f'/characters/{c.id}',headers=h)).json()['derived']['pact_tome']['selected']
    await db_session.refresh(c); assert c.class_resources==before
    req={'request_id':str(uuid4()),'expected_level':3,'tome_cantrips':['Fire Bolt','Sacred Flame','Mending'],
         **({'expected_session_revision':sample_session.session_revision or 0} if bound else {})}
    url=f'/characters/{c.id}/pact-tome'
    a,b=await asyncio.gather(*(client.post(url,headers=h,json=req) for _ in range(2)))
    assert a.status_code==b.status_code==200,(a.text,b.text)
    assert a.json()==b.json()
    await db_session.refresh(c); saved=deepcopy(c.equipment)
    assert (await client.post(url,headers=h,json={**req,'tome_cantrips':['Light','Sacred Flame','Mending']})).status_code==409
    assert (await client.post(url,headers=h,json={**req,'request_id':str(uuid4())})).status_code==409
    await db_session.refresh(c); assert c.equipment==saved


@pytest.mark.parametrize('stage',['before','after'])
async def test_failed_learning_commit_retries_without_second_book(client,db_session,created_knight,monkeypatch,stage):
    c,h,_=await warlock(client,db_session,created_knight)
    req={'request_id':str(uuid4()),'expected_level':3,'tome_cantrips':['Fire Bolt','Sacred Flame','Mending']}
    original=AsyncSession.commit; faulted=False
    from fastapi import HTTPException
    async def fail(db):
        nonlocal faulted
        if not faulted:
            faulted=True
            if stage=='after': await original(db)
            raise HTTPException(503,'acceptance commit fault')
        return await original(db)
    monkeypatch.setattr(AsyncSession,'commit',fail)
    url=f'/characters/{c.id}/pact-tome'
    assert (await client.post(url,headers=h,json=req)).status_code==503
    done=await client.post(url,headers=h,json=req)
    assert done.status_code==200,done.text
    await db_session.refresh(c)
    assert sum(isinstance(i,dict) and 'pact_tome_owner' in i for i in c.equipment['gear'])==1


@pytest.mark.parametrize('spell',['Fire Bolt','Sacred Flame'])
@pytest.mark.parametrize('multiplayer',[False,True])
async def test_actual_cast_uses_charisma_and_no_slot(client,db_session,created_knight,sample_session,sample_user,
        combat_server_dice,spell,multiplayer):
    c,h,_=await warlock(client,db_session,created_knight,['Fire Bolt','Sacred Flame','Mending'])
    c.equipment={'gear':[i for i in c.equipment['gear'] if isinstance(i,dict) and i.get('pact_tome_owner')]}
    combat=await _prepare_battle(db_session,c,sample_session,sample_user,multiplayer)
    slots=deepcopy(c.spell_slots); combat_server_dice(d20=[12],damage=[3])
    url=f'/game/combat/{sample_session.id}'
    pending=await client.post(url+'/spell-roll',headers=h,json={'request_id':str(uuid4()),'combat_id':combat.id,
        'expected_turn_token':f'1:0:{c.id}','caster_id':c.id,'spell_name':spell,'spell_level':0,'target_id':'target'})
    assert pending.status_code==200,pending.text
    if spell=='Sacred Flame': assert pending.json()['save_dc']==13
    await db_session.refresh(combat)
    assert combat.turn_states[c.id]['pending_spell'][CAST_KEY]['source']['id']=='pact:tome:'+record(c).book_id
    req={'pending_spell_id':pending.json()['pending_spell_id']}
    done=await client.post(url+'/spell-confirm',headers=h,json=req)
    assert done.status_code==200,done.text
    if spell=='Fire Bolt': assert done.json()['dice_detail']['attack_roll']['attack_total']==17
    assert (await client.post(url+'/spell-confirm',headers=h,json=req)).json()==done.json()
    await db_session.refresh(c); assert c.spell_slots==slots


async def test_missing_book_denies_new_cast_and_cancels_unpaid_origin(client,db_session,created_knight,
        sample_session,sample_user):
    c,h,_=await warlock(client,db_session,created_knight,['Fire Bolt','Sacred Flame','Mending'])
    combat=await _prepare_battle(db_session,c,sample_session,sample_user,False)
    url=f'/game/combat/{sample_session.id}'
    req={'request_id':str(uuid4()),'combat_id':combat.id,'caster_id':c.id,
         'expected_turn_token':f'1:0:{c.id}','spell_name':'Fire Bolt','spell_level':0,'target_id':'target'}
    pending=await client.post(url+'/spell-roll',headers=h,json=req)
    assert pending.status_code==200,pending.text
    c.equipment={}; await db_session.commit()
    assert names(c)==[]
    done=await client.post(url+'/spell-confirm',headers=h,json={'pending_spell_id':pending.json()['pending_spell_id']})
    assert done.status_code==200 and done.json()['cancelled'],done.text
    denied=await client.post(url+'/spell-roll',headers=h,json={**req,'request_id':str(uuid4())})
    assert denied.status_code==400,denied.text
    await db_session.refresh(combat); assert not combat.turn_states[c.id].get('action_used')


async def test_mending_tome_is_warlock_spell_and_allows_arcane_focus(client,db_session,player_cast):
    from services.dnd_rules import calc_derived
    from services.mending_source_service import resolve_source
    from tests.integration.test_mending_executor import broken,world_tick
    s,c,h=player_cast
    c.char_class='Warlock'; c.level=3; c.cantrips=[]; c.feats=[]; c.class_resources={}
    c.derived=calc_derived('Warlock',3,c.ability_scores)
    c.equipment={**c.equipment,'weapons':[], 'shield':None,
        'gear':[i for i in c.equipment.get('gear',[]) if not isinstance(i,dict) or i.get('name')!='Lodestone']}
    c.equipment['gear'].append({'name':'Arcane Focus','instance_id':'focus-1','held':True})
    grant(c,['Mending','Sacred Flame','Fire Bolt']); await db_session.commit()
    source=resolve_source(c); assert source.id.startswith('pact:tome:') and source.ability=='cha'
    state=await view(client,s,c,h)
    req=body(c,state,spell_name='Mending',target={'item_id':'key-1','break_id':'split'},learning_source=source.id)
    started=await post(client,s,h,'start',req)
    done=await finish(client,s,c,h,started)
    assert done['phase']=='completed'
    await db_session.refresh(c); await db_session.refresh(s)
    key=next(i for i in c.equipment['gear'] if isinstance(i,dict) and i.get('instance_id')=='key-1')
    assert key['physical_damage']['breaks'][0]['repaired'] and world_tick(s)==10 and has_book(c)


async def test_book_transfer_uses_same_physical_identity_and_cannot_grant_recipient_spells(client,db_session,
        created_knight,sample_session,sample_user):
    from tests.integration.test_inventory_endpoints import _command_request
    c,h,_=await warlock(client,db_session,created_knight,['Fire Bolt','Sacred Flame','Mending'])
    c.session_id=sample_session.id; sample_session.player_character_id=c.id
    target=Character(id=str(uuid4()),session_id=sample_session.id,user_id=sample_user.id,is_player=False,
        name='Book keeper',race='Human',char_class='Warlock',level=3,hp_current=10,
        ability_scores=c.ability_scores,derived={'hp_max':10,'ac':10},equipment={'gear':[]},class_resources={})
    sample_session.game_state={**(sample_session.game_state or {}),'companion_ids':[target.id]}
    db_session.add(target); await db_session.commit()
    book_id=record(c).book_id
    async def transfer(a,b):
        return await _command_request(client,'post',f'/characters/{a.id}/transfer-item',headers=h,
            json={'target_character_id':b.id,'item_name':'影之书','item_category':'gear','item_index':0})
    sent=await transfer(c,target); assert sent.status_code==200,sent.text
    await db_session.refresh(c); await db_session.refresh(target)
    assert not has_book(c) and names(c)==[] and names(target)==[]
    assert target.equipment['gear'][0]['instance_id']==book_id
    returned=await transfer(target,c); assert returned.status_code==200,returned.text
    await db_session.refresh(c); assert has_book(c) and record(c).book_id==book_id


async def test_level_two_to_three_can_choose_tome_without_altering_class_learning(client,db_session,created_knight):
    spells=[name for name,s in SPELL_REGISTRY.items() if s.get('name_en') in ['Hex','Armor of Agathys','Hellish Rebuke']]
    c,h,_=await warlock(client,db_session,created_knight,level=2,known_spells=spells)
    req={'request_id':str(uuid4()),'expected_level':2,'learned_spells':['Misty Step'],
         'tome_cantrips':['Fire Bolt','Sacred Flame','Mending']}
    url=f'/characters/{c.id}/level-up'
    done=await client.post(url,headers=h,json=req)
    assert done.status_code==200,done.text
    assert (await client.post(url,headers=h,json=req)).json()==done.json()
    await db_session.refresh(c)
    assert c.level==3 and len(c.cantrips)==2 and len(c.known_spells)==4 and has_book(c)
    from services.subclass_choice_service import preserve_learned_resources
    assert preserve_learned_resources(c,{})['pact_tome']==c.class_resources['pact_tome']


@pytest.mark.parametrize('problem',['level','class','other_boon','source_policy'])
async def test_invalid_grant_cannot_write_book_or_resources(client,db_session,created_knight,problem):
    from fastapi import HTTPException
    c,_,_=await warlock(client,db_session,created_knight)
    if problem=='level': c.level=2
    if problem=='class': c.char_class='Wizard'
    if problem=='other_boon': c.class_resources={**c.class_resources,'pact_boon':'chain'}
    before=deepcopy(c.class_resources),deepcopy(c.equipment)
    from pydantic import ValidationError
    with pytest.raises(ValidationError if problem == 'source_policy' else HTTPException):
        grant(c,['Fire Bolt','Sacred Flame','Mending'],policy={'allowed_books':['XGE']} if problem=='source_policy' else None)
    assert (c.class_resources,c.equipment)==before


async def test_unverified_tome_material_stays_closed_without_cost(client,db_session,created_knight,sample_session,sample_user):
    c,h,_=await warlock(client,db_session,created_knight,['Thorn Whip','Sacred Flame','Mending'])
    combat=await _prepare_battle(db_session,c,sample_session,sample_user,False)
    slots=deepcopy(c.spell_slots)
    result=await client.post(f'/game/combat/{sample_session.id}/spell-roll',headers=h,json={
        'request_id':str(uuid4()),'combat_id':combat.id,'caster_id':c.id,'expected_turn_token':f'1:0:{c.id}',
        'spell_name':'Thorn Whip','spell_level':0,'target_id':'target'})
    assert result.status_code==409 and '成分尚未核实' in result.text,result.text
    await db_session.refresh(c); await db_session.refresh(combat)
    assert c.spell_slots==slots and not combat.turn_states.get(c.id,{}).get('action_used')


@pytest.mark.parametrize('spell',['Fire Bolt','Sacred Flame'])
async def test_paid_ready_release_retains_charisma_after_book_is_lost(client,db_session,created_knight,
        sample_session,sample_user,combat_server_dice,combat_turn_intent,spell):
    from tests.ready_trigger_helpers import post_with_ready_release
    c,h,_=await warlock(client,db_session,created_knight,['Fire Bolt','Sacred Flame','Mending'])
    c.equipment={'gear':[i for i in c.equipment['gear'] if isinstance(i,dict) and i.get('pact_tome_owner')]}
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
        'spell_name':spell,'spell_level':0,'expected_turn_token':f'1:0:{c.id}'})
    assert ready.status_code==200,ready.text
    assert ready.json()['ready_action'][CAST_KEY]['source']['id']=='pact:tome:'+record(c).book_id
    await db_session.refresh(c)
    slots=deepcopy(c.spell_slots)
    c.equipment={}; c.ability_scores={**c.ability_scores,'cha':3}; await db_session.commit()
    ended=await client.post(url+'/end-turn',headers=h,json=await combat_turn_intent(sample_session.id))
    assert ended.status_code==200,ended.text
    combat_server_dice(d20=[8 if spell=='Fire Bolt' else 12],damage=[3])
    req={'entity_id':target.id,'to_x':6,'to_y':5,'combat_id':combat.id,
         'expected_turn_token':f'1:1:{target.id}','request_id':str(uuid4())}
    done=await post_with_ready_release(client,url,'/move',headers=h,json=req)
    assert done.status_code==200,done.text
    await db_session.refresh(target); await db_session.refresh(c)
    assert target.hp_current==97 and c.spell_slots==slots,done.text
    assert (await client.post(url+'/move',headers=h,json=req)).json()==done.json()


async def test_missing_book_interrupts_mending_without_an_extra_time_step(client,db_session,player_cast):
    from services.dnd_rules import calc_derived
    from tests.integration.test_mending_executor import world_tick, broken
    s,c,h=player_cast
    c.char_class='Warlock'; c.level=3; c.cantrips=[]; c.feats=[]; c.class_resources={}
    c.derived=calc_derived('Warlock',3,c.ability_scores)
    grant(c,['Mending','Sacred Flame','Fire Bolt']); await db_session.commit()
    state=await view(client,s,c,h)
    req=body(c,state,spell_name='Mending',target={'item_id':'key-1','break_id':'split'},
             learning_source='pact:tome:'+record(c).book_id)
    started=await post(client,s,h,'start',req)
    await db_session.refresh(c)
    c.equipment={**c.equipment,'gear':[i for i in c.equipment['gear'] if not isinstance(i,dict) or not i.get('pact_tome_owner')]}
    await db_session.commit()
    state=await view(client,s,c,h)
    assert state['casting']['interruption_reason']=='learning_source_lost'
    done=await post(client,s,h,'continue',body(c,state,casting_id=started['casting_id']))
    assert done['phase']=='interrupted' and done['credited_rounds']==1
    await db_session.refresh(s); await db_session.refresh(c)
    assert world_tick(s)==1 and not c.concentration and not broken(c)[0].get('repaired')
    assert (await post(client,s,h,'start',req))['phase']=='interrupted'


@pytest.mark.parametrize('false_book',['name_only','wrong_id','wrong_owner','destroyed','stacked'])
async def test_book_name_cannot_forge_a_casting_origin(client,db_session,created_knight,false_book):
    c,_,_=await warlock(client,db_session,created_knight,['Mending','Sacred Flame','Fire Bolt'])
    book=deepcopy(next(i for i in c.equipment['gear'] if isinstance(i,dict) and i.get('pact_tome_owner')))
    if false_book=='name_only': book={'name':'影之书'}
    if false_book=='wrong_id': book['instance_id']='another-book'
    if false_book=='wrong_owner': book['pact_tome_owner']='another-character'
    if false_book=='destroyed': book['destroyed']=True
    if false_book=='stacked': book['quantity']=2
    c.equipment={'gear':[book]}
    assert not has_book(c) and names(c)==[]


async def test_independent_sources_remain_usable_without_tome(client,db_session,created_knight):
    from services.cantrip_source_service import source_options, bind_spell
    from services.spell_service import spell_service
    from services.racial_cantrip_service import learn
    c,_,_=await warlock(client,db_session,created_knight,['Eldritch Blast','Mending','Fire Bolt'])
    assert source_options(c,'Eldritch Blast')[0]['id']=='class:Warlock'
    c.race='Elf'; c.feats=[{'name':'Magic Initiate','spellcasting_class':'Cleric','cantrips':['Mending','Light'],'spell':'Bless'}]
    c.class_resources={**c.class_resources,'racial_cantrip':learn('Elf','Fire Bolt')}
    assert [row['id'] for row in source_options(c,'Mending')]==['magic_initiate:Cleric','pact:tome:'+record(c).book_id]
    c.equipment={}
    assert source_options(c,'Mending')[0]['id']=='magic_initiate:Cleric'
    bound=bind_spell(c,spell_service.get('火焰射线'),spell_name='Fire Bolt')
    assert bound[CAST_KEY]['source']['id']=='racial:high_elf' and bound[CAST_KEY]['spell_attack_bonus']==1


async def test_formal_ai_control_casts_tome_cantrip_once(client, db_session, created_knight,
        sample_session, sample_user, combat_server_dice, monkeypatch):
    from unittest.mock import AsyncMock
    from services import ai_combat_agent
    from tests.integration.test_long_casting_handoff import control
    c, h, _ = await warlock(client, db_session, created_knight, ["Fire Bolt","Sacred Flame","Mending"])
    c.equipment = {'gear':[i for i in c.equipment['gear'] if isinstance(i,dict) and i.get('pact_tome_owner')]}; combat = await _prepare_battle(db_session, c, sample_session, sample_user, False)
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
    assert sample_session.game_state['enemies'][0]['hp_current'] == 197, done.text
    assert c.spell_slots == slots
    assert (await client.post(url, headers=h, json=req)).status_code == 409
    await db_session.refresh(sample_session)
    assert sample_session.game_state['enemies'][0]['hp_current'] == 197
    assert decision.await_count == 1


async def test_formal_room_handoff_preserves_learning_receipt_and_pending_origin(client, db_session,
        created_knight, sample_session, sample_user, combat_server_dice):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    c, guest_headers, _ = await warlock(client, db_session, created_knight)
    s = sample_session
    c.session_id = s.id; s.player_character_id = c.id
    host = User(id=str(uuid4()), username='racial-host', password_hash='unused')
    db_session.add(host); await db_session.flush()
    s.is_multiplayer, s.host_user_id, s.room_code = True, host.id, 'RACIAL71'
    db_session.add_all([SessionMember(session_id=s.id, user_id=host.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id, user_id=sample_user.id, character_id=c.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    host_headers = {'Authorization': 'Bearer ' + create_token(host.id, host.username)}
    learning = {'request_id': str(uuid4()), 'expected_level': 3,
                'expected_session_revision': s.session_revision or 0, 'tome_cantrips': ['Fire Bolt','Sacred Flame','Mending']}
    learning_url = f'/characters/{c.id}/pact-tome'
    first = await client.post(learning_url, headers=guest_headers, json=learning)
    assert first.status_code == 200, first.text
    await db_session.refresh(c)
    c.equipment = {'gear':[i for i in c.equipment['gear'] if isinstance(i,dict) and i.get('pact_tome_owner')]}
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
    assert done.json()['dice_detail']['attack_roll']['attack_total'] == 17
    assert (await client.post(url+'/spell-confirm', headers=host_headers, json=confirm)).json() == done.json()
    await db_session.refresh(c); await db_session.refresh(s)
    assert has_book(c) and c.spell_slots == slots and len(c.cantrips) == 2
    assert s.game_state['enemies'][0]['hp_current'] == 197


@pytest.mark.parametrize('blocked',['combat','revision','level','stranger'])
async def test_learning_rechecks_current_authority_before_mutating(client,db_session,created_knight,sample_session,blocked):
    from api.auth import create_token
    from models import User
    c,h,_=await warlock(client,db_session,created_knight)
    c.session_id=sample_session.id; sample_session.player_character_id=c.id
    req={'request_id':str(uuid4()),'expected_level':3,'tome_cantrips':['Fire Bolt','Sacred Flame','Mending'],
         'expected_session_revision':sample_session.session_revision or 0}
    if blocked=='combat': sample_session.combat_active=True
    if blocked=='revision': req['expected_session_revision']=999
    if blocked=='level': req['expected_level']=4
    if blocked=='stranger':
        stranger=User(id=str(uuid4()),username='tome-stranger',password_hash='unused'); db_session.add(stranger)
        h={'Authorization':'Bearer '+create_token(stranger.id,stranger.username)}
    await db_session.commit(); before=deepcopy(c.equipment),deepcopy(c.class_resources)
    result=await client.post(f'/characters/{c.id}/pact-tome',headers=h,json=req)
    assert result.status_code==(403 if blocked=='stranger' else 409),result.text
    await db_session.refresh(c)
    assert (c.equipment,c.class_resources)==before and not c.level_up_receipts
