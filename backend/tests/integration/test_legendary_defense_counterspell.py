"""A paid legendary hit, defense and nested counters retain one boss receipt."""
import asyncio
from copy import deepcopy

import pytest

from services.character_control_service import set_character_control
from services.combat_legendary_continuation_service import FRAME
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_protection_style import protection_battle,choice as guard_choice  # noqa: F401
from tests.integration.test_legendary_protection import battle,start  # noqa: F401
from tests.integration.test_movement_defense_counterspell import arm_counters
from tests.integration.test_long_casting_counterspell import choice,prompt,react
from tests.integration.test_movement_incoming_reactions import choice as defense_choice

pytestmark=pytest.mark.integration


async def prepare_hit(client,db,fixture,boss_window_intent,dice,*,guarded=True):
    s,guard,combat,headers,_,ward=fixture
    set_character_control(s,ward,user_id=guard.user_id)
    ward.user_id=guard.user_id
    ward.known_spells=ward.prepared_spells=['Shield','Absorb Elements']
    ward.spell_slots={'1st':3}
    if not guarded: guard.equipment={}
    enemy=deepcopy(s.game_state['enemies'][0])
    enemy['legendary_actions'][0]['damage_type']='fire'
    s.game_state={**s.game_state,'enemies':[enemy]}
    await db.commit()
    dice(d20=[12,12],damage=[6])
    root,first=await start(client,fixture,boss_window_intent)
    guard_body=None
    if guarded:
        guard_body=guard_choice(guard,combat,first['reaction_prompt'])
        first=await react(client,s,headers,guard_body)
    assert first['pending_save'] and first['reaction_prompt']['resolution_stage']=='before_damage'
    peer=await arm_counters(db,s,combat,ward)
    return root,guard_body,peer


async def begin(client,db,fixture,boss_window_intent,dice,*,kind='shield',guarded=True):
    s,_,combat,headers,_,ward=fixture
    root,guard_body,peer=await prepare_hit(client,db,fixture,boss_window_intent,dice,guarded=guarded)
    defense=defense_choice(ward,combat,combat.turn_states[ward.id]['pending_attack_reaction'],kind)
    waiting=await react(client,s,headers,defense)
    assert waiting['pending_counterspell'] and waiting['pending_save'],waiting
    if waiting['reaction_prompt']['caster_id']==ward.id:
        await react(client,s,headers,choice(peer,combat,await prompt(client,s,peer,headers),'decline'))
    return root,guard_body,defense,peer


@pytest.mark.parametrize('kind',['shield','absorb_elements'])
@pytest.mark.parametrize('reply',['counterspell','decline'])
@pytest.mark.parametrize('guarded',[False,True])
async def test_boss_defense_counter_resumes_same_roll_and_paid_action(client,db_session,battle,
        boss_window_intent,combat_server_dice,kind,reply,guarded):
    s,_,combat,headers,decision,ward=battle
    root,guard_body,defense,peer=await begin(client,db_session,battle,boss_window_intent,combat_server_dice,
        kind=kind,guarded=guarded)
    url=f'/game/combat/{s.id}'
    pending=(await client.post(url+'/legendary-action',headers=headers,json=root)).json()
    assert pending['pending_save'] and pending['pending_counterspell']
    attack=deepcopy(pending['dice_result']['attack'])
    for obj in (s,combat,ward): await db_session.refresh(obj)
    assert ward.hp_current==30 and ward.spell_slots['1st']==2
    assert s.game_state['enemies'][0]['legendary_action_uses_remaining']==2
    assert 'shield_spell' not in ward.conditions and 'absorb_elements' not in ward.class_resources
    counter=choice(peer,combat,await prompt(client,s,peer,headers),reply,
        spell_slot_level=4 if reply=='counterspell' else None)
    a,b=await asyncio.gather(*(client.post(url+'/reaction',headers=headers,json=counter) for _ in range(2)))
    assert a.status_code==b.status_code==200 and a.json()==b.json(),(a.text,b.text)
    done=a.json()
    assert not done['pending_save'] and not done['pending_counterspell'] and not done['reaction_prompt']
    expected=6 if reply=='decline' else 0 if kind=='shield' else 3
    final=(await client.post(url+'/legendary-action',headers=headers,json=root)).json()
    assert final['total_damage']==expected and final['dice_result']['attack']==attack
    assert final['target_new_hp']==30-expected and not final['pending_save']
    assert not final['pending_counterspell']
    for obj in (s,combat,ward,peer): await db_session.refresh(obj)
    assert ward.hp_current==30-expected and ward.spell_slots['1st']==2
    assert peer.spell_slots['4th']==int(reply!='counterspell')
    assert s.game_state['enemies'][0]['legendary_action_uses_remaining']==2
    assert FRAME not in combat.turn_states['enemy']
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    for request in (guard_body,defense,counter):
        if request:
            replay=await react(client,s,headers,request)
            assert not replay['pending_save'] and not replay['pending_counterspell']
            assert replay['legendary_action']==final['dice_result']
    assert decision.await_count==0


@pytest.mark.parametrize('fault',['effect','before_commit','after_commit'])
async def test_counter_and_boss_parent_commit_together(client,db_session,battle,boss_window_intent,
        combat_server_dice,monkeypatch,fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import defense_counterspell_service as service
    s,_,combat,headers,_,ward=battle
    root,guard_body,defense,peer=await begin(client,db_session,battle,boss_window_intent,combat_server_dice)
    counter=choice(peer,combat,await prompt(client,s,peer,headers),spell_slot_level=4)
    settle,commit=service.settle_incoming_hit,AsyncSession.commit
    async def fail_effect(*a,**kw):
        await settle(*a,**kw)
        raise RuntimeError('Legendary counter fault')
    async def fail_commit(db):
        if fault=='after_commit': await commit(db)
        raise RuntimeError('Legendary counter fault')
    monkeypatch.setattr(service,'settle_incoming_hit',fail_effect if fault=='effect' else settle)
    monkeypatch.setattr(AsyncSession,'commit',fail_commit if fault!='effect' else commit)
    with pytest.raises(RuntimeError,match='Legendary counter fault'):
        await react(client,s,headers,counter)
    monkeypatch.setattr(service,'settle_incoming_hit',settle)
    monkeypatch.setattr(AsyncSession,'commit',commit)
    if fault!='after_commit':
        for obj in (ward,peer,combat): await db_session.refresh(obj)
        assert peer.spell_slots['4th']==1 and FRAME in combat.turn_states['enemy']
    done=await react(client,s,headers,counter)
    assert not done['pending_save'] and not done['pending_counterspell']
    for obj in (s,ward,peer): await db_session.refresh(obj)
    assert ward.hp_current==30 and ward.spell_slots['1st']==2 and peer.spell_slots['4th']==0
    assert s.game_state['enemies'][0]['legendary_action_uses_remaining']==2
    for request in (guard_body,defense): assert not (await react(client,s,headers,request))['pending_save']
    assert not (await client.post(f'/game/combat/{s.id}/legendary-action',headers=headers,json=root)).json()['pending_save']


@pytest.mark.parametrize('fault',['payment','before_commit','after_commit'])
async def test_initial_defense_payment_and_boss_wait_are_atomic(client,db_session,battle,boss_window_intent,
        combat_server_dice,monkeypatch,fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import defense_counterspell_service as service
    s,_,combat,headers,_,ward=battle
    root,guard_body,peer=await prepare_hit(client,db_session,battle,boss_window_intent,combat_server_dice)
    defense=defense_choice(ward,combat,combat.turn_states[ward.id]['pending_attack_reaction'],'shield')
    pay,commit=service.pay_defense_spell,AsyncSession.commit
    async def fail_payment(*a,**kw):
        await pay(*a,**kw)
        raise RuntimeError('Legendary initial payment fault')
    async def fail_commit(db):
        if fault=='after_commit': await commit(db)
        raise RuntimeError('Legendary initial payment fault')
    monkeypatch.setattr(service,'pay_defense_spell',fail_payment if fault=='payment' else pay)
    monkeypatch.setattr(AsyncSession,'commit',fail_commit if fault!='payment' else commit)
    with pytest.raises(RuntimeError,match='Legendary initial payment fault'):
        await react(client,s,headers,defense)
    monkeypatch.setattr(service,'pay_defense_spell',pay)
    monkeypatch.setattr(AsyncSession,'commit',commit)
    for obj in (s,ward,combat): await db_session.refresh(obj)
    assert ward.hp_current==30 and ward.spell_slots['1st']==(2 if fault=='after_commit' else 3)
    assert len(read_gameplay_state(s).adjudication.instant_counter_windows)==int(fault=='after_commit')
    assert (await react(client,s,headers,defense))['pending_counterspell']
    await react(client,s,headers,choice(peer,combat,await prompt(client,s,peer,headers),'decline'))
    done=await react(client,s,headers,choice(peer,combat,await prompt(client,s,peer,headers),spell_slot_level=4))
    assert not done['pending_save'] and not done['pending_counterspell']
    for obj in (s,ward): await db_session.refresh(obj)
    assert ward.hp_current==30 and ward.spell_slots['1st']==2
    assert s.game_state['enemies'][0]['legendary_action_uses_remaining']==2
    assert not (await react(client,s,headers,guard_body))['pending_save']
    assert not (await client.post(f'/game/combat/{s.id}/legendary-action',headers=headers,json=root)).json()['pending_save']


@pytest.mark.parametrize('never',[False,True])
async def test_ai_takeover_resumes_original_boss_without_model(client,db_session,battle,boss_window_intent,
        combat_server_dice,never):
    from services.character_control_service import reconcile_control_change
    s,_,combat,headers,decision,ward=battle
    root,guard_body,defense,peer=await begin(client,db_session,battle,boss_window_intent,combat_server_dice)
    for obj in (s,combat,ward,peer): await db_session.refresh(obj)
    if never: peer.class_resources={'counterspell_policy':'never'}
    set_character_control(s,peer,user_id=None)
    assert await reconcile_control_change(db_session,s)
    await db_session.commit()
    for obj in (ward,peer,combat): await db_session.refresh(obj)
    assert ward.hp_current==(24 if never else 30) and peer.spell_slots['4th']==int(never)
    assert FRAME not in combat.turn_states['enemy']
    for request in (guard_body,defense): assert not (await react(client,s,headers,request))['pending_save']
    assert not (await client.post(f'/game/combat/{s.id}/legendary-action',headers=headers,json=root)).json()['pending_save']
    assert decision.await_count==0


async def test_defense_then_concentration_keeps_all_boss_receipts_current(client,db_session,battle,
        boss_window_intent,combat_server_dice):
    from tests.integration.test_ray_concentration import configure_ward
    s,_,combat,headers,_,ward=battle
    root,guard_body,defense,peer=await begin(client,db_session,battle,boss_window_intent,combat_server_dice,
        kind='absorb_elements')
    await db_session.refresh(ward)
    await configure_ward(db_session,ward)
    combat_server_dice(d20=[1],damage=[6])
    counter=choice(peer,combat,await prompt(client,s,peer,headers),spell_slot_level=4)
    waiting=await react(client,s,headers,counter)
    assert waiting['pending_save'] and not waiting['pending_counterspell']
    assert waiting['reaction_prompt']['trigger']=='failed_saving_throw'
    combat_server_dice(d20=[20],damage=[6])
    save=defense_choice(ward,combat,waiting['reaction_prompt'],'indomitable')
    done=await react(client,s,headers,save)
    assert not done['pending_save']
    for request in (guard_body,defense,counter,save):
        replay=await react(client,s,headers,request)
        assert not replay['pending_save'] and not replay['pending_counterspell']
    final=(await client.post(f'/game/combat/{s.id}/legendary-action',headers=headers,json=root)).json()
    assert final['total_damage']==3 and final['target_new_hp']==27 and not final['pending_save']
    for obj in (ward,combat): await db_session.refresh(obj)
    assert ward.hp_current==27 and ward.concentration=='Bless'
    assert ward.class_resources['indomitable_remaining']==2 and ward.spell_slots['1st']==2
    assert FRAME not in combat.turn_states['enemy']


@pytest.mark.parametrize('change',['parent','return_parent','force_end'])
async def test_changed_parent_does_not_execute_old_defense(client,db_session,battle,boss_window_intent,
        combat_server_dice,change):
    s,_,combat,headers,_,ward=battle
    if change=='return_parent': await prepare_banished_traveler(db_session,battle)
    _,_,defense,peer=await begin(client,db_session,battle,boss_window_intent,combat_server_dice)
    p=await prompt(client,s,peer,headers)
    for obj in (s,combat): await db_session.refresh(obj)
    if change=='force_end':
        from services.long_casting_clock_service import leave_combat_clock
        await leave_combat_clock(db_session,s,combat)
        s.combat_active=False
    elif change=='parent':
        st=deepcopy(combat.turn_states['enemy'])
        st[FRAME]['spent']['action']['id']='changed-parent'
        combat.turn_states={**combat.turn_states,'enemy':st}
    else:
        grid=deepcopy(combat.grid_data)
        grid['_boss_return_resolution']['kind']='lair'
        combat.grid_data=grid
    await db_session.commit()
    if change!='force_end':
        assert not (await prompt(client,s,peer,headers))['options']
        await react(client,s,headers,choice(peer,combat,p,'decline'))
    replay=await react(client,s,headers,defense)
    assert replay['reaction_effect']['cancelled'] and not replay['pending_counterspell']
    for obj in (s,ward,peer,combat): await db_session.refresh(obj)
    assert ward.hp_current==30 and ward.spell_slots['1st']==2 and peer.spell_slots['4th']==1
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    if change=='parent': assert combat.turn_states['enemy'][FRAME]['spent']['action']['id']=='changed-parent'
    if change=='return_parent': assert combat.grid_data['_boss_return_resolution']['kind']=='lair'


async def test_current_controller_owns_defense_and_counter_even_on_replay(client,db_session,battle,
        boss_window_intent,combat_server_dice,sample_user):
    from datetime import datetime
    from uuid import uuid4
    from api.auth import create_token
    from models import User,SessionMember
    s,guard,combat,headers,_,ward=battle
    root,_,defense,peer=await begin(client,db_session,battle,boss_window_intent,combat_server_dice)
    p=await prompt(client,s,peer,headers)
    for obj in (s,combat,ward,peer): await db_session.refresh(obj)
    guest=User(id=str(uuid4()),username='legendary-counter-guest',password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    s.is_multiplayer,s.host_user_id=True,sample_user.id
    db_session.add_all([
        SessionMember(session_id=s.id,user_id=sample_user.id,character_id=guard.id,role='host',last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id,user_id=guest.id,role='player',last_seen_at=datetime.utcnow())])
    set_character_control(s,ward,user_id=guest.id)
    set_character_control(s,peer,user_id=guest.id)
    await db_session.commit()
    guest_headers={'Authorization':f'Bearer {create_token(guest.id,guest.username)}'}
    url=f'/game/combat/{s.id}'
    counter=choice(peer,combat,p,spell_slot_level=4)
    assert p['pending_reaction_id'] not in str((await client.get(url,headers=headers)).json())
    for request in (defense,counter):
        assert (await client.post(url+'/reaction',headers=headers,json=request)).status_code==403
    assert not (await react(client,s,guest_headers,counter))['pending_save']
    for request in (defense,counter):
        assert not (await react(client,s,guest_headers,request))['pending_save']
        assert (await client.post(url+'/reaction',headers=headers,json=request)).status_code==403
    assert not (await client.post(url+'/legendary-action',headers=headers,json=root)).json()['pending_save']


async def prepare_banished_traveler(db,fixture):
    from uuid import uuid4
    from models import Character
    from services.combat_banishment_service import begin_banishment
    s,guard,combat,_,_,ward=fixture
    traveler=Character(id=str(uuid4()),session_id=s.id,user_id=guard.user_id,is_player=False,
        name='Banished traveler',race='Human',char_class='Fighter',level=13,hp_current=60,
        ability_scores={'str':10,'dex':10,'con':10,'int':10,'wis':10,'cha':10},
        derived={'hp_max':60,'ac':14,'speed':30},conditions=[],condition_durations={},
        class_resources={'indomitable_remaining':2},equipment={})
    db.add(traveler)
    await db.flush()
    s.game_state={**s.game_state,'companion_ids':[*s.game_state['companion_ids'],traveler.id]}
    set_character_control(s,traveler,user_id=guard.user_id)
    combat.turn_order=[*combat.turn_order,{'character_id':traveler.id,'name':traveler.name}]
    combat.entity_positions={**combat.entity_positions,traveler.id:{'x':10,'y':8}}
    combat.grid_data={**(combat.grid_data or {}),'10_8':{'type':'hazard','damage_dice':'1d6',
        'damage_type':'fire','save_dc':20,'save_ability':'dex','half_on_save':True}}
    ward.concentration='Banishment'
    await begin_banishment(db,session=s,combat=combat,caster_id=ward.id,target_ids=[traveler.id],
        spell_level=4,cast_id='legendary-counter-return')
    await db.commit()
    return traveler


@pytest.mark.parametrize('reply',['counterspell','decline'])
@pytest.mark.parametrize('fault',[None,'before_commit','after_commit'])
async def test_paid_boss_counter_then_lost_concentration_returns_and_resolves_hazard_once(client,db_session,
        battle,boss_window_intent,combat_server_dice,reply,fault,monkeypatch):
    from services.combat_banishment_service import LEDGER_KEY
    s,_,combat,headers,_,ward=battle
    traveler=await prepare_banished_traveler(db_session,battle)
    root,guard_body,defense,peer=await begin(client,db_session,battle,boss_window_intent,combat_server_dice,
        kind='absorb_elements')
    for obj in (combat,traveler,ward): await db_session.refresh(obj)
    assert traveler.id not in combat.entity_positions and traveler.hp_current==60
    assert ward.hp_current==30 and ward.concentration=='Banishment'
    combat_server_dice(d20=[1,1],damage=[6])
    counter=choice(peer,combat,await prompt(client,s,peer,headers),reply,
        spell_slot_level=4 if reply=='counterspell' else None)
    if fault:
        from sqlalchemy.ext.asyncio import AsyncSession
        commit=AsyncSession.commit
        async def fail_commit(db):
            if fault=='after_commit': await commit(db)
            raise RuntimeError('Boss return counter fault')
        monkeypatch.setattr(AsyncSession,'commit',fail_commit)
        with pytest.raises(RuntimeError,match='Boss return counter fault'):
            await react(client,s,headers,counter)
        monkeypatch.setattr(AsyncSession,'commit',commit)
        for obj in (ward,traveler,combat,peer): await db_session.refresh(obj)
        if fault=='before_commit':
            assert ward.hp_current==30 and ward.concentration=='Banishment'
            assert traveler.id not in combat.entity_positions and traveler.hp_current==60
            assert peer.spell_slots['4th']==1 and FRAME in combat.turn_states['enemy']
            combat_server_dice(d20=[1,1],damage=[6])
    waiting=await react(client,s,headers,counter)
    assert waiting['pending_save'] and not waiting['pending_counterspell']
    p=waiting['reaction_prompt']
    assert p['reactor_character_id']==traveler.id and p['trigger']=='failed_saving_throw'
    for request in (guard_body,defense,counter):
        assert (await react(client,s,headers,request))['pending_save']
    for obj in (ward,traveler,combat): await db_session.refresh(obj)
    assert ward.hp_current==(27 if reply=='counterspell' else 24) and ward.concentration is None
    assert traveler.hp_current==60
    hazard=defense_choice(traveler,combat,p,'decline')
    done=await react(client,s,headers,hazard)
    assert not done['pending_save'] and not done['pending_counterspell']
    for request in (guard_body,defense,counter,hazard):
        replay=await react(client,s,headers,request)
        assert not replay['pending_save'] and not replay['pending_counterspell']
    final=(await client.post(f'/game/combat/{s.id}/legendary-action',headers=headers,json=root)).json()
    assert not final['pending_save'] and not final['pending_counterspell']
    assert final['total_damage']==(3 if reply=='counterspell' else 6)
    assert len(final['banishment_return']['hazards'])==1
    for obj in (s,combat,traveler,ward): await db_session.refresh(obj)
    assert traveler.hp_current==54 and traveler.class_resources['indomitable_remaining']==2
    assert combat.entity_positions[traveler.id]=={'x':10,'y':8}
    returned=combat.grid_data[LEDGER_KEY]['casts']['legendary-counter-return']['targets'][traveler.id]
    assert returned['return_event']['status']=='complete'
    assert not combat.grid_data.get('_boss_return_resolution')
    assert FRAME not in combat.turn_states['enemy'] and ward.spell_slots['1st']==2
    assert s.game_state['enemies'][0]['legendary_action_uses_remaining']==2
