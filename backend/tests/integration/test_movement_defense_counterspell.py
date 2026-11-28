"""Weapon hit during a paid movement -> defensive counter -> same parent."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.combat_movement_frame_service import PENDING_MOVE
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_movement_incoming_reactions import prepare, choice as defense_choice
from tests.integration.test_long_casting_counterspell import choice,prompt,react
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_battle_master_trip import trip_battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle  # noqa: F401
from tests.integration.test_pushing_indomitable_hazards import pushing_battle  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.ready_trigger_helpers import post_with_ready_release

pytestmark=pytest.mark.integration


async def arm_counters(db,s,combat,hero):
    for obj in (s,combat,hero): await db.refresh(obj)
    peer=Character(id=str(uuid4()),session_id=s.id,user_id=hero.user_id,is_player=False,
        name='Counter ally',race='Human',char_class='Wizard',level=7,hp_current=100,
        ability_scores=deepcopy(hero.ability_scores),derived={'hp_max':100,'ac':15,'speed':30},
        known_spells=['Counterspell'],prepared_spells=['Counterspell'],spell_slots={'4th':1},
        class_resources={},conditions=[],condition_durations={},equipment={})
    db.add(peer)
    s.game_state={**s.game_state,'companion_ids':[*s.game_state.get('companion_ids',[]),peer.id],
        'enemies':[*deepcopy(s.game_state['enemies']),{'id':'move-counter','name':'Counter mage',
            'char_class':'Wizard','level':7,'hp_current':100,'known_spells':['Counterspell'],
            'prepared_spells':['Counterspell'],
            'spell_slots':{'3rd':2},'class_resources':{},'conditions':[],
            'derived':{'hp_max':100,'ac':10,'speed':30,'spell_save_dc':14},'equipment':{}}]}
    set_character_control(s,peer,user_id=hero.user_id)
    set_character_control(s,hero,user_id=hero.user_id)
    combat.turn_order=[*combat.turn_order,{'character_id':peer.id,'name':peer.name},
        {'character_id':'move-counter','name':'Counter mage','is_enemy':True}]
    combat.entity_positions={**combat.entity_positions,peer.id:{'x':10,'y':6},'move-counter':{'x':10,'y':5}}
    await db.commit()
    return peer


async def begin(client,db,battle,dice,*,kind='shield',sentinel=False):
    s,hero,combat,headers,_=battle
    root=await prepare(db,battle,sentinel=sentinel)
    hero.known_spells=hero.prepared_spells=['Shield','Absorb Elements']
    s.game_state={**s.game_state,'enemies':[{**s.game_state['enemies'][0],
        'derived':{**s.game_state['enemies'][0]['derived'],'damage_type':'fire'}}]}
    await db.commit()
    dice(d20=[12],damage=[6])
    url=f'/game/combat/{s.id}'
    moved=await client.post(url+'/move',headers=headers,json=root)
    assert moved.status_code==200 and moved.json()['pending_movement'],moved.text
    peer=await arm_counters(db,s,combat,hero)
    incoming=combat.turn_states[hero.id]['pending_attack_reaction']
    raw=incoming['events'][0]['damage']
    defense=defense_choice(hero,combat,incoming,kind)
    waiting=await react(client,s,headers,defense)
    assert waiting['pending_counterspell'] and waiting['pending_movement']
    if waiting['reaction_prompt']['caster_id']==hero.id:
        await react(client,s,headers,choice(peer,combat,await prompt(client,s,peer,headers),'decline'))
    return url,root,defense,peer,raw


@pytest.mark.parametrize('kind',['shield','absorb_elements'])
@pytest.mark.parametrize('reply',['counterspell','decline'])
@pytest.mark.parametrize('sentinel',[False,True])
async def test_defensive_counter_controls_original_hit_and_movement(client,db_session,incoming_battle,
        combat_server_dice,kind,reply,sentinel):
    s,hero,combat,headers,decision=incoming_battle
    url,root,defense,peer,raw=await begin(client,db_session,incoming_battle,combat_server_dice,
        kind=kind,sentinel=sentinel)
    for obj in (s,combat,hero): await db_session.refresh(obj)
    assert hero.hp_current==30 and hero.spell_slots['1st']==2
    assert 'shield_spell' not in hero.conditions and 'absorb_elements' not in hero.class_resources
    assert combat.entity_positions[hero.id]=={'x':6,'y':5}
    assert combat.turn_states[hero.id]['movement_used']==0
    pending=await client.post(url+'/move',headers=headers,json=root)
    assert pending.json()['pending_movement'] and pending.json()['reaction_prompt']['trigger']=='spell_cast'
    counter=choice(peer,combat,await prompt(client,s,peer,headers),reply,
        spell_slot_level=4 if reply=='counterspell' else None)
    a,b=await asyncio.gather(*(client.post(url+'/reaction',headers=headers,json=counter) for _ in range(2)))
    assert a.status_code==b.status_code==200,(a.text,b.text)
    assert a.json()==b.json()
    done=a.json()
    expected=raw if reply=='decline' else 0 if kind=='shield' else raw//2
    assert done['reaction_effect']['incoming_attack']['damage']==expected
    assert not done['pending_movement'] and not done['pending_counterspell']
    stopped=sentinel and not (kind=='shield' and reply=='counterspell')
    for obj in (hero,peer,combat,s): await db_session.refresh(obj)
    assert hero.hp_current==30-expected and hero.spell_slots['1st']==2
    assert peer.spell_slots['4th']==int(reply!='counterspell')
    assert combat.entity_positions[hero.id]=={'x':6 if stopped else 8,'y':5}
    assert combat.turn_states[hero.id]['movement_used']==(0 if stopped else 2)
    assert PENDING_MOVE not in combat.turn_states[hero.id] and combat.current_turn_index==1
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    for request in (defense,counter):
        replay=await react(client,s,headers,request)
        assert not replay['pending_movement'] and replay['movement_result']==done['movement_result']
    assert (await client.post(url+'/move',headers=headers,json=root)).json()==done['movement_result']
    assert decision.await_count==0


@pytest.mark.parametrize('fault',['effect','before_commit','after_commit'])
async def test_counter_and_movement_commit_as_one_unit(client,db_session,incoming_battle,
        combat_server_dice,monkeypatch,fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import defense_counterspell_service as service
    s,hero,combat,headers,_=incoming_battle
    url,root,defense,peer,_=await begin(client,db_session,incoming_battle,combat_server_dice)
    counter=choice(peer,combat,await prompt(client,s,peer,headers),spell_slot_level=4)
    settle,commit=service.settle_incoming_hit,AsyncSession.commit
    async def fail_effect(*a,**kw):
        await settle(*a,**kw)
        raise RuntimeError('Movement counter fault')
    async def fail_commit(db):
        if fault=='after_commit': await commit(db)
        raise RuntimeError('Movement counter fault')
    monkeypatch.setattr(service,'settle_incoming_hit',fail_effect if fault=='effect' else settle)
    monkeypatch.setattr(AsyncSession,'commit',fail_commit if fault!='effect' else commit)
    with pytest.raises(RuntimeError,match='Movement counter fault'):
        await react(client,s,headers,counter)
    monkeypatch.setattr(service,'settle_incoming_hit',settle)
    monkeypatch.setattr(AsyncSession,'commit',commit)
    if fault!='after_commit':
        for obj in (hero,peer,combat): await db_session.refresh(obj)
        assert hero.hp_current==30 and peer.spell_slots['4th']==1
        assert combat.entity_positions[hero.id]=={'x':6,'y':5} and PENDING_MOVE in combat.turn_states[hero.id]
    done=await react(client,s,headers,counter)
    assert not done['pending_movement']
    assert not (await react(client,s,headers,defense))['pending_movement']
    assert not (await client.post(url+'/move',headers=headers,json=root)).json()['pending_movement']
    for obj in (hero,peer,combat): await db_session.refresh(obj)
    assert hero.hp_current==30 and hero.spell_slots['1st']==2 and peer.spell_slots['4th']==0
    assert combat.turn_states[hero.id]['movement_used']==2


@pytest.mark.parametrize('never',[False,True])
async def test_ai_handoff_resumes_movement_without_browser(client,db_session,incoming_battle,
        combat_server_dice,never):
    from services.character_control_service import reconcile_control_change
    s,hero,combat,headers,_=incoming_battle
    url,root,defense,peer,raw=await begin(client,db_session,incoming_battle,combat_server_dice)
    for obj in (s,combat,hero,peer): await db_session.refresh(obj)
    set_character_control(s,peer,user_id=None)
    if never: peer.class_resources={'counterspell_policy':'never'}
    assert await reconcile_control_change(db_session,s)
    await db_session.commit()
    for obj in (hero,peer,combat): await db_session.refresh(obj)
    assert hero.hp_current==30-(raw if never else 0) and peer.spell_slots['4th']==int(never)
    assert combat.entity_positions[hero.id]=={'x':8,'y':5} and PENDING_MOVE not in combat.turn_states[hero.id]
    assert not (await react(client,s,headers,defense))['pending_movement']
    assert not (await client.post(url+'/move',headers=headers,json=root)).json()['pending_movement']


async def defend_and_counter(client,db,s,combat,ward,headers):
    peer=await arm_counters(db,s,combat,ward)
    incoming=combat.turn_states[ward.id]['pending_attack_reaction']
    defense=defense_choice(ward,combat,incoming,'shield')
    waiting=await react(client,s,headers,defense)
    assert waiting['pending_movement'] and waiting['pending_counterspell']
    if waiting['reaction_prompt']['caster_id']==ward.id:
        await react(client,s,headers,choice(peer,combat,await prompt(client,s,peer,headers),'decline'))
    counter=choice(peer,combat,await prompt(client,s,peer,headers),spell_slot_level=4)
    return await react(client,s,headers,counter),defense,counter


@pytest.mark.parametrize('root_kind',['normal','maneuver'])
async def test_nested_ready_move_restores_all_parent_frames(client,db_session,maneuver_battle,
        combat_server_dice,root_kind):
    from tests.integration.test_ready_move_defenses import setup_chain
    from tests.integration.test_reaction_move_defenses import arm_passenger_ready_weapon
    s,combat,hero,carrier,headers,_,_=maneuver_battle
    url,root,endpoint,ward,source,ready_actor,path,damage=await setup_chain(client,db_session,
        maneuver_battle,root_kind=root_kind)
    await arm_passenger_ready_weapon(db_session,maneuver_battle,ward,source)
    combat.entity_positions={**combat.entity_positions,source:{'x':8 if root_kind=='maneuver' else 4,'y':8}}
    await db_session.commit()
    combat_server_dice(d20=[11],damage=[3])
    first=await post_with_ready_release(client,url,endpoint,headers=headers,json=root)
    assert first.status_code==200 and first.json()['pending_movement'],first.text
    done,defense,counter=await defend_and_counter(client,db_session,s,combat,ward,headers)
    assert not done['pending_movement'] and not done['pending_counterspell']
    moved=done['movement_result' if root_kind=='normal' else 'reaction_movement_result']
    child=moved['ready_action_results'][0]
    assert child['actor_id']==ready_actor.id and child['path']==path
    assert not child['pending_movement'] and child['ready_action_results'][0]['target_new_hp']==100
    for obj in (ward,combat,hero): await db_session.refresh(obj)
    assert ward.hp_current==100 and ward.spell_slots['1st']==2
    assert all(not state.get(PENDING_MOVE) for state in combat.turn_states.values())
    assert combat.turn_states[carrier.id]['movement_used']==25
    assert combat.turn_states[hero.id]['attacks_made']==1
    for request in (defense,counter): assert not (await react(client,s,headers,request))['pending_movement']
    replay=await client.post(url+endpoint,headers=headers,json=root)
    assert not replay.json()['pending_movement']
    if root_kind=='maneuver':
        assert not (await client.post(url+'/damage-roll',headers=headers,json=damage)).json()['pending_movement']


@pytest.mark.parametrize('source_kind',['character','enemy'])
async def test_dragged_passenger_defense_keeps_carrier_and_weapon_hit(client,db_session,shield_battle,
        combat_turn_intent,combat_server_dice,source_kind):
    from tests.integration.test_dragged_movement_reactions import prepare_drag,arm_ready_weapon
    s,_,combat,headers,_,ward=shield_battle
    url,root,source,carrier=await prepare_drag(client,db_session,shield_battle,combat_turn_intent,
        caster_kind=source_kind)
    await arm_ready_weapon(db_session,shield_battle,source)
    combat_server_dice(d20=[11],damage=[3])
    first=await post_with_ready_release(client,url,'/move',headers=headers,json=root)
    assert first.status_code==200 and first.json()['pending_movement'],first.text
    done,defense,counter=await defend_and_counter(client,db_session,s,combat,ward,headers)
    assert not done['pending_movement']
    moved=done['movement_result']
    assert moved['movement_used']==4 and not moved['opportunity_attacks']
    assert moved['ready_action_results'][0]['target_new_hp']==100
    for obj in (ward,carrier,combat): await db_session.refresh(obj)
    assert ward.hp_current==carrier.hp_current==100 and ward.spell_slots['1st']==2
    assert all(not state.get(PENDING_MOVE) for state in combat.turn_states.values())
    for request in (defense,counter): assert not (await react(client,s,headers,request))['pending_movement']
    assert (await client.post(url+'/move',headers=headers,json=root)).json()==moved


async def test_ready_weapon_defense_preserves_paid_pushing_attack(client,db_session,pushing_battle,
        combat_server_dice):
    from tests.integration.test_pushing_ready_defenses import prepare_hit,arm_ready
    s,combat,hero,ward,headers,url,_=pushing_battle
    root=await prepare_hit(client,pushing_battle,combat_server_dice)
    await arm_ready(db_session,pushing_battle)
    combat_server_dice(d20=[7],damage=[3])
    first=await client.post(url+'/damage-roll',headers=headers,json=root)
    assert first.status_code==200 and first.json()['pending_pushing'],first.text
    paid=first.json()
    done,defense,counter=await defend_and_counter(client,db_session,s,combat,ward,headers)
    assert not done['pending_movement']
    final=(await client.post(url+'/damage-roll',headers=headers,json=root)).json()
    assert not final['pending_pushing'] and final['maneuver_effect']['distance_ft']==15
    assert final['damage_roll']==paid['damage_roll'] and final['total_damage']==paid['total_damage']
    assert final['target_state']['position']=={'x':5,'y':9}
    for obj in (ward,hero,combat): await db_session.refresh(obj)
    assert ward.hp_current==100-paid['total_damage'] and ward.spell_slots['1st']==2
    assert hero.class_resources['superiority_dice_remaining']==2
    assert combat.turn_states[hero.id]['attacks_made']==1 and combat.turn_states[ward.id]['movement_used']==3
    assert all(not state.get(PENDING_MOVE) for state in combat.turn_states.values())
    for request in (defense,counter): assert not (await react(client,s,headers,request))['pending_movement']


@pytest.mark.parametrize('change',['movement','force_end'])
async def test_changed_parent_cancels_old_defense_without_new_payment(client,db_session,incoming_battle,
        combat_server_dice,change):
    from services.combat_turn_state_service import get_turn_state,save_turn_state
    s,hero,combat,headers,_=incoming_battle
    _,_,defense,peer,_=await begin(client,db_session,incoming_battle,combat_server_dice)
    p=await prompt(client,s,peer,headers)
    for obj in (s,combat): await db_session.refresh(obj)
    if change=='force_end':
        from services.long_casting_clock_service import leave_combat_clock
        await leave_combat_clock(db_session,s,combat)
        s.combat_active=False
    else:
        state=get_turn_state(combat,hero.id)
        state[PENDING_MOVE]={**state[PENDING_MOVE],'replacement':True}
        save_turn_state(combat,hero.id,state)
    await db_session.commit()
    if change!='force_end':
        assert not (await prompt(client,s,peer,headers))['options']
        await react(client,s,headers,choice(peer,combat,p,'decline'))
    replay=await react(client,s,headers,defense)
    assert replay['reaction_effect']['cancelled'] and not replay.get('pending_counterspell')
    for obj in (hero,peer,combat): await db_session.refresh(obj)
    assert hero.hp_current==30 and hero.spell_slots['1st']==2 and peer.spell_slots['4th']==1
    assert combat.entity_positions[hero.id]=={'x':6,'y':5}
    if change=='movement': assert combat.turn_states[hero.id][PENDING_MOVE]['replacement']


async def test_current_controller_before_old_defense_and_counter_receipts(client,db_session,
        incoming_battle,combat_server_dice,sample_user):
    from datetime import datetime
    from api.auth import create_token
    from models import User,SessionMember
    s,hero,combat,headers,_=incoming_battle
    url,root,defense,peer,_=await begin(client,db_session,incoming_battle,combat_server_dice)
    p=await prompt(client,s,peer,headers)
    for obj in (s,combat,hero,peer): await db_session.refresh(obj)
    guest=User(id=str(uuid4()),username='movement-counter-guest',password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    s.is_multiplayer,s.host_user_id=True,sample_user.id
    db_session.add_all([
        SessionMember(session_id=s.id,user_id=sample_user.id,role='host',last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id,user_id=guest.id,role='player',last_seen_at=datetime.utcnow())])
    set_character_control(s,hero,user_id=guest.id)
    set_character_control(s,peer,user_id=guest.id)
    await db_session.commit()
    guest_headers={'Authorization':f'Bearer {create_token(guest.id,guest.username)}'}
    counter=choice(peer,combat,p,spell_slot_level=4)
    assert p['pending_reaction_id'] not in str((await client.get(url,headers=headers)).json())
    for request in (defense,counter):
        assert (await client.post(url+'/reaction',headers=headers,json=request)).status_code==403
    done=await react(client,s,guest_headers,counter)
    assert not done['pending_movement']
    for request in (defense,counter):
        assert not (await react(client,s,guest_headers,request))['pending_movement']
        assert (await client.post(url+'/reaction',headers=headers,json=request)).status_code==403
    assert not (await client.post(url+'/move',headers=guest_headers,json=root)).json()['pending_movement']


async def test_counter_then_concentration_resumes_original_move_without_second_damage(client,db_session,
        incoming_battle,combat_server_dice):
    s,hero,combat,headers,_=incoming_battle
    url,root,defense,peer,raw=await begin(client,db_session,incoming_battle,combat_server_dice)
    await db_session.refresh(hero)
    hero.concentration='Bless'
    await db_session.commit()
    combat_server_dice(d20=[1],damage=[6])
    counter=choice(peer,combat,await prompt(client,s,peer,headers),'decline')
    waiting=await react(client,s,headers,counter)
    assert waiting['pending_movement'] and waiting['pending_save']
    assert waiting['reaction_prompt']['trigger']=='failed_saving_throw'
    for request in (defense,counter): assert (await react(client,s,headers,request))['pending_movement']
    combat_server_dice(d20=[20],damage=[6])
    save=defense_choice(hero,combat,waiting['reaction_prompt'],'indomitable')
    done=await react(client,s,headers,save)
    assert not done['pending_movement'] and not done['pending_save']
    for request in (defense,counter,save): assert not (await react(client,s,headers,request))['pending_movement']
    assert not (await client.post(url+'/move',headers=headers,json=root)).json()['pending_movement']
    for obj in (hero,combat): await db_session.refresh(obj)
    assert hero.hp_current==30-raw and hero.concentration=='Bless'
    assert hero.class_resources['indomitable_remaining']==0 and hero.spell_slots['1st']==2
    assert combat.entity_positions[hero.id]=={'x':8,'y':5} and combat.turn_states[hero.id]['movement_used']==2


@pytest.mark.parametrize('fault',['payment','before_commit','after_commit'])
async def test_initial_defense_payment_and_parent_are_atomic(client,db_session,incoming_battle,
        combat_server_dice,monkeypatch,fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import defense_counterspell_service as service
    s,hero,combat,headers,_=incoming_battle
    root=await prepare(db_session,incoming_battle)
    hero.known_spells=hero.prepared_spells=['Shield']
    await db_session.commit()
    combat_server_dice(d20=[12],damage=[6])
    url=f'/game/combat/{s.id}'
    first=await client.post(url+'/move',headers=headers,json=root)
    assert first.status_code==200 and first.json()['pending_movement']
    peer=await arm_counters(db_session,s,combat,hero)
    defense=defense_choice(hero,combat,combat.turn_states[hero.id]['pending_attack_reaction'],'shield')
    pay,commit=service.pay_defense_spell,AsyncSession.commit
    async def fail_payment(*a,**kw):
        await pay(*a,**kw)
        raise RuntimeError('Initial movement payment fault')
    async def fail_commit(db):
        if fault=='after_commit': await commit(db)
        raise RuntimeError('Initial movement payment fault')
    monkeypatch.setattr(service,'pay_defense_spell',fail_payment if fault=='payment' else pay)
    monkeypatch.setattr(AsyncSession,'commit',fail_commit if fault!='payment' else commit)
    with pytest.raises(RuntimeError,match='Initial movement payment fault'):
        await react(client,s,headers,defense)
    monkeypatch.setattr(service,'pay_defense_spell',pay)
    monkeypatch.setattr(AsyncSession,'commit',commit)
    for obj in (s,hero,combat): await db_session.refresh(obj)
    assert hero.hp_current==30 and hero.spell_slots['1st']==(2 if fault=='after_commit' else 3)
    assert len(read_gameplay_state(s).adjudication.instant_counter_windows)==int(fault=='after_commit')
    waiting=await react(client,s,headers,defense)
    assert waiting['pending_movement'] and waiting['pending_counterspell']
    await react(client,s,headers,choice(peer,combat,await prompt(client,s,peer,headers),'decline'))
    done=await react(client,s,headers,choice(peer,combat,await prompt(client,s,peer,headers),spell_slot_level=4))
    assert not done['pending_movement']
    await db_session.refresh(hero)
    assert hero.hp_current==30 and hero.spell_slots['1st']==2


async def test_changed_paid_pushing_attack_rejects_child_before_payment(client,db_session,pushing_battle,
        combat_server_dice):
    from tests.integration.test_pushing_ready_defenses import prepare_hit,arm_ready
    from services.combat_active_aftermath_service import FRAME
    s,combat,hero,ward,headers,url,_=pushing_battle
    root=await prepare_hit(client,pushing_battle,combat_server_dice)
    await arm_ready(db_session,pushing_battle)
    combat_server_dice(d20=[7],damage=[3])
    assert (await client.post(url+'/damage-roll',headers=headers,json=root)).json()['pending_movement']
    await arm_counters(db_session,s,combat,ward)
    defense=defense_choice(ward,combat,combat.turn_states[ward.id]['pending_attack_reaction'],'shield')
    state=deepcopy(combat.turn_states[hero.id])
    state[FRAME]['pending']['pending_attack_id']='changed-paid-parent'
    combat.turn_states={**combat.turn_states,hero.id:state}
    await db_session.commit()
    rejected=await client.post(url+'/reaction',headers=headers,json=defense)
    assert rejected.status_code==409,rejected.text
    for obj in (s,ward): await db_session.refresh(obj)
    assert ward.spell_slots['1st']==3 and not read_gameplay_state(s).adjudication.instant_counter_windows


async def test_same_actor_reentered_movement_survives_weapon_defense_counter(client,db_session,
        maneuver_battle,combat_server_dice):
    from tests.integration.test_ready_move_defenses import setup_chain
    from tests.integration.test_reaction_move_defenses import arm_passenger_ready_weapon
    s,combat,hero,carrier,headers,_,_=maneuver_battle
    url,root,endpoint,ward,source,_,_,_=await setup_chain(client,db_session,maneuver_battle,reenter=True)
    await arm_passenger_ready_weapon(db_session,maneuver_battle,ward,source)
    enemy=next(e for e in s.game_state['enemies'] if e['id']==source)
    enemy={**enemy,'equipment':{},'actions':[{'name':'Bow','damage':'1d6','attack_bonus':6,'range':60}]}
    s.game_state={**s.game_state,'enemies':[enemy if e['id']==source else e for e in s.game_state['enemies']]}
    combat.turn_states={**combat.turn_states,source:{**combat.turn_states[source],
        'ready_action':{**combat.turn_states[source]['ready_action'],'is_ranged':True}}}
    combat.entity_positions={**combat.entity_positions,source:{'x':1,'y':1}}
    await db_session.commit()
    combat_server_dice(d20=[11],damage=[3])
    first=await post_with_ready_release(client,url,endpoint,headers=headers,json=root)
    assert first.status_code==200 and first.json()['pending_movement'],first.text
    await db_session.refresh(combat)
    frame=combat.turn_states[hero.id][PENDING_MOVE]
    assert frame.get('depth',0)==2, {'phase':frame['phase'],'position':combat.entity_positions,
        'ready':frame['ready_actions'],'prompt':first.json().get('reaction_prompt')}
    assert frame['outer_frames'][0].get('depth',0)==0
    done,defense,counter=await defend_and_counter(client,db_session,s,combat,ward,headers)
    assert not done['pending_movement']
    assert done['entity_positions'][hero.id]=={'x':5,'y':2}
    assert done['entity_positions'][carrier.id]=={'x':3,'y':6}
    assert done['movement_result']['movement']['movement_stop']['reason']=='displaced'
    for obj in (combat,ward): await db_session.refresh(obj)
    assert ward.hp_current==100 and ward.spell_slots['1st']==2
    assert combat.turn_states[hero.id]['movement_used']==2
    assert all(not st.get(PENDING_MOVE) for st in combat.turn_states.values())
    for request in (defense,counter): assert not (await react(client,s,headers,request))['pending_movement']
    assert not (await client.post(url+endpoint,headers=headers,json=root)).json()['pending_movement']
