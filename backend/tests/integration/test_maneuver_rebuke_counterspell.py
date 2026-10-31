"""Paid Riposte / Commander's Strike retain their parents through Rebuke."""
import asyncio
from copy import deepcopy

import pytest

from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_riposte_defense_counterspell import (  # noqa: F401
    riposte_battle, active_battle, protection_battle, incoming_battle, prepare_hit as riposte_hit)
from tests.integration.test_commanders_defense_counterspell import cross_ready, prepare_hit as commanders_hit  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt, react
from tests.integration.test_movement_incoming_reactions import choice as hit_choice

pytestmark=pytest.mark.integration


async def prepare(client,db,fixture,dice,kind,*,guarded=True,ranged=False):
    if kind=='riposte':
        s,_,combat,headers,attacker,ward,root=fixture
        attack,guard,peer,incoming,first=await riposte_hit(client,db,fixture,dice,guarded=guarded)
        attack_headers=headers
        endpoint='/attack-roll'
    else:
        s,ward,attacker,combat,_,headers,attack_headers=fixture
        root,attack,guard,peer,incoming=await commanders_hit(client,db,fixture,dice,guarded=guarded,ranged=ranged)
        endpoint='/maneuver'
        first=None
    for obj in (s,combat,ward,attacker): await db.refresh(obj)
    ward.known_spells=['Hellish Rebuke'];ward.prepared_spells=[];ward.spell_slots={'1st':2}
    attacker.class_resources={**attacker.class_resources,'indomitable_remaining':0}
    attacker.concentration=None
    await db.commit()
    before=hit_choice(ward,combat,incoming,'decline')
    await react(client,s,headers,before)
    for obj in (s,combat,ward,attacker): await db.refresh(obj)
    after=deepcopy(get_turn_state(combat,ward.id)['pending_attack_reaction'])
    cast=hit_choice(ward,combat,after,'hellish_rebuke')
    cast['spell_slot_level']=1
    original=await react(client,s,attack_headers,attack)
    budget={actor.id:{key:get_turn_state(combat,actor.id).get(key) for key in
        ('attacks_made','attacks_forgone','action_used','bonus_action_used')} for actor in (ward,attacker)}
    return dict(s=s,combat=combat,ward=ward,attacker=attacker,headers=headers,attack_headers=attack_headers,
        root=root,endpoint=endpoint,attack=attack,guard=guard,peer=peer,before=before,after=after,cast=cast,
        initial_hp=attacker.hp_current,ward_hp=ward.hp_current,first=first,kind=kind,budget=budget,
        original_attack=deepcopy(original['reaction_effect']['attack']),original_damage=original['reaction_effect']['damage'],
        superiority={actor.id:actor.class_resources.get('superiority_dice_remaining') for actor in (ward,attacker)},
        equipment=deepcopy(attacker.equipment))


async def exercise(client,db,case,dice,counter):
    s,c,ward,attacker,headers,peer=[case[k] for k in ('s','combat','ward','attacker','headers','peer')]
    origin='riposte_origin' if case['kind']=='riposte' else 'commanders_origin'
    assert case['after'].get(origin), 'Settled injury must retain its maneuver origin'
    started=await react(client,s,headers,case['cast'])
    assert started['pending_counterspell'] and started['pending_save']
    decline=choice(peer,c,await prompt(client,s,peer,headers),'decline')
    await react(client,s,headers,decline)
    for obj in (ward,attacker): await db.refresh(obj)
    assert ward.hp_current==case['ward_hp'] and ward.spell_slots['1st']==1
    assert attacker.hp_current==case['initial_hp']
    answer=choice(peer,c,await prompt(client,s,peer,headers),'counterspell' if counter else 'decline',
        spell_slot_level=4 if counter else None)
    dice(d20=[1],damage=[4])
    responses=await asyncio.gather(*(client.post(f'/game/combat/{s.id}/reaction',headers=headers,json=answer) for _ in range(2)))
    assert all(r.status_code==200 for r in responses),[r.text for r in responses]
    assert responses[0].json()==responses[1].json()
    for obj in (s,c,ward,attacker,peer): await db.refresh(obj)
    assert attacker.hp_current==case['initial_hp']-(8 if counter else 0)
    assert ward.hp_current==case['ward_hp'] and ward.spell_slots['1st']==1
    assert peer.spell_slots['4th']==int(not counter)
    for actor in (ward,attacker):
        assert {key:get_turn_state(c,actor.id).get(key) for key in case['budget'][actor.id]}==case['budget'][actor.id]
        assert actor.class_resources.get('superiority_dice_remaining')==case['superiority'][actor.id]
    assert attacker.equipment==case['equipment']
    original=await react(client,s,case['attack_headers'],case['attack'])
    assert original['reaction_effect']['attack']==case['original_attack'] and original['reaction_effect']['damage']==case['original_damage']
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    assert not any(state.get(key) for state in c.turn_states.values() for key in
        ('pending_riposte_resolution','pending_active_miss','pending_commanders_resolution','pending_defense_cast'))
    for body,h in [(case['attack'],case['attack_headers']),(case['guard'],headers),
            (case['before'],headers),(case['cast'],headers),(decline,headers),(answer,headers)]:
        if body:
            replay=await react(client,s,h,body)
            assert not replay.get('pending_save') and not replay.get('pending_counterspell') and not replay.get('pending_riposte')
            assert not replay.get('reaction_prompt')
    root=await client.post(f'/game/combat/{s.id}'+case['endpoint'],headers=headers,json=case['root'])
    assert root.status_code==200,root.text
    assert not root.json()['pending_save'] and not root.json().get('pending_counterspell')
    if case['first']: assert root.json()['dice_result']['attack']==case['first']['dice_result']['attack']


@pytest.mark.parametrize('guarded',[False,True])
@pytest.mark.parametrize('counter',[False,True])
async def test_riposte_rebuke_counter(client,db_session,riposte_battle,combat_server_dice,guarded,counter):
    case=await prepare(client,db_session,riposte_battle,combat_server_dice,'riposte',guarded=guarded)
    await exercise(client,db_session,case,combat_server_dice,counter)


async def counter_ready(client,case):
    s,c,h,peer=[case[k] for k in ('s','combat','headers','peer')]
    await react(client,s,h,case['cast'])
    decline=choice(peer,c,await prompt(client,s,peer,h),'decline')
    await react(client,s,h,decline)
    answer=choice(peer,c,await prompt(client,s,peer,h),'counterspell',spell_slot_level=4)
    return decline,answer


async def fault_case(client,db,case,dice,monkeypatch,phase,fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import rebuke_counterspell_service as service
    from services import combat_reaction_spell_save_service as save_service
    s,ward,attacker,h=[case[k] for k in ('s','ward','attacker','headers')]
    body=case['cast'] if phase=='cast' else (await counter_ready(client,case))[1]
    commit=AsyncSession.commit
    pay=service.pay_rebuke
    resolve=save_service.resolve_paid_character_rebuke
    def bad_pay(*args,**kwargs):
        pay(*args,**kwargs)
        raise RuntimeError('Maneuver rebuke fault')
    async def bad_resolve(*args,**kwargs):
        await resolve(*args,**kwargs)
        raise RuntimeError('Maneuver rebuke fault')
    async def bad_commit(db):
        if fault=='after_commit': await commit(db)
        raise RuntimeError('Maneuver rebuke fault')
    if fault=='effect':
        monkeypatch.setattr(service if phase=='cast' else save_service,'pay_rebuke' if phase=='cast' else 'resolve_paid_character_rebuke',bad_pay if phase=='cast' else bad_resolve)
    else: monkeypatch.setattr(AsyncSession,'commit',bad_commit)
    dice(d20=[1],damage=[4])
    with pytest.raises(RuntimeError,match='Maneuver rebuke fault'): await react(client,s,h,body)
    monkeypatch.setattr(AsyncSession,'commit',commit)
    monkeypatch.setattr(service,'pay_rebuke',pay)
    monkeypatch.setattr(save_service,'resolve_paid_character_rebuke',resolve)
    for obj in (s,ward,attacker): await db.refresh(obj)
    assert ward.spell_slots['1st']==(1 if phase=='counter' or fault=='after_commit' else 2)
    assert attacker.hp_current==case['initial_hp']-(8 if phase=='counter' and fault=='after_commit' else 0)
    dice(d20=[1],damage=[4])
    result=await react(client,s,h,body)
    if phase=='cast':
        _,body=await counter_ready(client,case)
        result=await react(client,s,h,body)
    assert not result['pending_save'] and not result['pending_counterspell']
    for obj in (ward,attacker): await db.refresh(obj)
    assert ward.spell_slots['1st']==1 and attacker.hp_current==case['initial_hp']-8 and ward.hp_current==case['ward_hp']
    assert not (await client.post(f'/game/combat/{s.id}'+case['endpoint'],headers=h,json=case['root'])).json()['pending_save']


@pytest.mark.parametrize('phase',['cast','counter'])
@pytest.mark.parametrize('fault',['effect','before_commit','after_commit'])
async def test_riposte_rebuke_faults(client,db_session,riposte_battle,combat_server_dice,monkeypatch,phase,fault):
    case=await prepare(client,db_session,riposte_battle,combat_server_dice,'riposte')
    await fault_case(client,db_session,case,combat_server_dice,monkeypatch,phase,fault)


@pytest.mark.parametrize('phase',['cast','counter'])
@pytest.mark.parametrize('fault',['effect','before_commit','after_commit'])
async def test_commanders_rebuke_faults(client,db_session,cross_ready,combat_server_dice,monkeypatch,phase,fault):
    case=await prepare(client,db_session,cross_ready,combat_server_dice,'commanders')
    await fault_case(client,db_session,case,combat_server_dice,monkeypatch,phase,fault)


async def changed_parent(client,db,case,change):
    from services.gameplay_domain import write_gameplay_state
    s,c,ward,peer,h=[case[k] for k in ('s','combat','ward','peer','headers')]
    _,body=await counter_ready(client,case)
    for obj in (s,c,ward): await db.refresh(obj)
    gameplay=read_gameplay_state(s)
    window=next(iter(gameplay.adjudication.instant_counter_windows.values()))
    states=deepcopy(c.turn_states)
    if change=='marker': states[ward.id]['pending_defense_cast']['counterspell_id']='replacement'
    elif change=='turn': c.current_turn_index=(c.current_turn_index+1)%len(c.turn_order)
    elif change=='frame':
        key='pending_active_miss' if case['kind']=='riposte' else 'pending_commanders_resolution'
        states[ward.id][key]['turn_token']='replacement'
    else:
        key=next(iter(window.cast_state['maneuver_receipts']))
        record=gameplay.adjudication.combat_commands[key]
        if change=='receipt': record.fingerprint='replacement'
        else: record.response['reaction_effect']['attack']['d20']+=1
        write_gameplay_state(s,gameplay)
    c.turn_states=states
    await db.commit()
    response=await client.post(f'/game/combat/{s.id}/reaction',headers=h,json=body)
    assert response.status_code==409,response.text
    for obj in (peer,ward,case['attacker']): await db.refresh(obj)
    assert peer.spell_slots['4th']==1 and ward.spell_slots['1st']==1
    assert case['attacker'].hp_current==case['initial_hp']


@pytest.mark.parametrize('change',['marker','turn','frame','receipt','dice'])
async def test_riposte_rebuke_parent_replacement(client,db_session,riposte_battle,combat_server_dice,change):
    case=await prepare(client,db_session,riposte_battle,combat_server_dice,'riposte')
    await changed_parent(client,db_session,case,change)


@pytest.mark.parametrize('change',['marker','turn','frame','receipt','dice'])
async def test_commanders_rebuke_parent_replacement(client,db_session,cross_ready,combat_server_dice,change):
    case=await prepare(client,db_session,cross_ready,combat_server_dice,'commanders')
    await changed_parent(client,db_session,case,change)


async def save_chain(client,db,case,dice,mode):
    s,c,h,attacker=[case[k] for k in ('s','combat','headers','attacker')]
    target_headers=case['attack_headers']
    _,body=await counter_ready(client,case)
    await db.refresh(attacker)
    attacker.level=13;attacker.proficient_saves=[]
    attacker.derived={**attacker.derived,'ability_modifiers':{key:0 for key in ('str','dex','con','int','wis','cha')}}
    attacker.class_resources={**attacker.class_resources,'indomitable_remaining':int(mode!='bardic')}
    if mode.startswith('bardic'): attacker.class_resources={**attacker.class_resources,'bardic_inspiration':{'die':'d6','uses_remaining':1}}
    if mode=='concentration': attacker.concentration='Bless'
    await db.commit()
    dice(d20=[20,1] if mode=='concentration' else [1],damage=[4])
    result=await react(client,s,h,body)
    assert result['pending_save'] and not result['pending_counterspell']
    decisions=[]
    if mode.startswith('bardic'):
        p=(await client.get(f'/game/combat/{s.id}',headers=target_headers)).json()['turn_states'][attacker.id]['pending_reaction_save']
        answer=hit_choice(attacker,c,p,'bardic_reaction_save')
        dice(d20=[1],damage=[1])
        result=await react(client,s,target_headers,answer);decisions.append(answer)
    if mode!='bardic':
        p=(await client.get(f'/game/combat/{s.id}',headers=target_headers)).json()['turn_states'][attacker.id]['pending_indomitable']
        answer=hit_choice(attacker,c,p,'decline' if mode=='concentration' else 'indomitable')
        dice(d20=[20],damage=[4])
        result=await react(client,s,target_headers,answer);decisions.append(answer)
    assert not result['pending_save']
    for obj in (c,attacker): await db.refresh(obj)
    assert attacker.hp_current==case['initial_hp']-(8 if mode=='bardic' else 4)
    if mode=='concentration': assert attacker.concentration is None
    assert not any(state.get(key) for state in c.turn_states.values() for key in
        ('pending_riposte_resolution','pending_active_miss','pending_commanders_resolution'))
    for request,headers in [(case['cast'],h),(body,h),*[(x,target_headers) for x in decisions]]:
        replay=await react(client,s,headers,request)
        assert not replay['pending_save'] and not replay.get('pending_counterspell')
    assert not (await client.post(f'/game/combat/{s.id}'+case['endpoint'],headers=h,json=case['root'])).json()['pending_save']


@pytest.mark.parametrize('mode',['bardic','dex','bardic_then_dex','concentration'])
async def test_riposte_rebuke_saves(client,db_session,riposte_battle,combat_server_dice,mode):
    case=await prepare(client,db_session,riposte_battle,combat_server_dice,'riposte')
    await save_chain(client,db_session,case,combat_server_dice,mode)


@pytest.mark.parametrize('mode',['bardic','dex','bardic_then_dex','concentration'])
async def test_commanders_rebuke_saves(client,db_session,cross_ready,combat_server_dice,mode):
    case=await prepare(client,db_session,cross_ready,combat_server_dice,'commanders')
    await save_chain(client,db_session,case,combat_server_dice,mode)


async def takeover(client,db,case,dice,never):
    from services.character_control_service import set_character_control,reconcile_control_change
    s,c,ward,attacker,peer,h=[case[k] for k in ('s','combat','ward','attacker','peer','headers')]
    await counter_ready(client,case)
    for obj in (s,c,peer): await db.refresh(obj)
    if never: peer.class_resources={'counterspell_policy':'never'}
    set_character_control(s,peer,user_id=None)
    dice(d20=[1],damage=[4])
    assert await reconcile_control_change(db,s)
    await db.commit()
    for obj in (ward,attacker,peer): await db.refresh(obj)
    assert attacker.hp_current==case['initial_hp']-(0 if never else 8)
    assert ward.spell_slots['1st']==1 and peer.spell_slots['4th']==int(never)
    assert not (await react(client,s,h,case['cast']))['pending_save']
    assert not (await client.post(f'/game/combat/{s.id}'+case['endpoint'],headers=h,json=case['root'])).json()['pending_save']


@pytest.mark.parametrize('never',[False,True])
async def test_riposte_rebuke_ai_takeover(client,db_session,riposte_battle,combat_server_dice,never):
    case=await prepare(client,db_session,riposte_battle,combat_server_dice,'riposte')
    await takeover(client,db_session,case,combat_server_dice,never)


@pytest.mark.parametrize('never',[False,True])
async def test_commanders_rebuke_ai_takeover(client,db_session,cross_ready,combat_server_dice,never):
    case=await prepare(client,db_session,cross_ready,combat_server_dice,'commanders')
    await takeover(client,db_session,case,combat_server_dice,never)


async def handoff(client,db,case,dice):
    from datetime import datetime
    from uuid import uuid4
    from models import User,SessionMember
    from sqlalchemy import select
    from api.auth import create_token
    from services.character_control_service import set_character_control
    s,c,ward,peer,h=[case[k] for k in ('s','combat','ward','peer','headers')]
    _,answer=await counter_ready(client,case)
    for obj in (s,ward,peer): await db.refresh(obj)
    user=User(id=str(uuid4()),username='maneuver-rebuke-guest',password_hash='unused');db.add(user);await db.flush()
    s.is_multiplayer=True;s.host_user_id=s.user_id
    if not await db.scalar(select(SessionMember).where(SessionMember.session_id==s.id,SessionMember.user_id==s.user_id)):
        db.add(SessionMember(session_id=s.id,user_id=s.user_id,character_id=ward.id if ward.is_player else s.player_character_id,
            role='host',last_seen_at=datetime.utcnow()))
    db.add(SessionMember(session_id=s.id,user_id=user.id,role='player',last_seen_at=datetime.utcnow()))
    for actor in (ward,peer): set_character_control(s,actor,user_id=user.id)
    await db.commit()
    guest={'Authorization':'Bearer '+create_token(user.id,user.username)}
    assert answer['pending_reaction_id'] not in (await client.get(f'/game/combat/{s.id}',headers=h)).text
    for body in (case['cast'],answer):
        assert (await client.post(f'/game/combat/{s.id}/reaction',headers=h,json=body)).status_code==403
    dice(d20=[1],damage=[4])
    done=await react(client,s,guest,answer)
    assert not done['pending_save'] and done['reaction_effect']['damage_dealt']==8,done
    assert not (await react(client,s,guest,case['cast']))['pending_save']


async def test_riposte_rebuke_controller_handoff(client,db_session,riposte_battle,combat_server_dice):
    case=await prepare(client,db_session,riposte_battle,combat_server_dice,'riposte')
    await handoff(client,db_session,case,combat_server_dice)


async def test_commanders_rebuke_controller_handoff(client,db_session,cross_ready,combat_server_dice):
    case=await prepare(client,db_session,cross_ready,combat_server_dice,'commanders')
    await handoff(client,db_session,case,combat_server_dice)


@pytest.mark.parametrize('guarded',[False,True])
@pytest.mark.parametrize('ranged',[False,True])
@pytest.mark.parametrize('counter',[False,True])
async def test_commanders_rebuke_counter(client,db_session,cross_ready,combat_server_dice,guarded,ranged,counter):
    case=await prepare(client,db_session,cross_ready,combat_server_dice,'commanders',guarded=guarded,ranged=ranged)
    await exercise(client,db_session,case,combat_server_dice,counter)
