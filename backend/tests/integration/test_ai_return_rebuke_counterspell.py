"""A paid AI attack resumes after arrivals, Rebuke and its counter chain."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_banishment_return_enemy_ai import setup, incoming_battle  # noqa: F401
from tests.integration.test_indomitable_hazards import choice

pytestmark = pytest.mark.integration


async def prepare(client, db, battle, dice):
    s, hero, combat, headers, decision = battle
    url, body, passenger = await setup(db, battle)
    abilities = {'str':10,'dex':14,'con':14,'int':18,'wis':10,'cha':14}
    peer = Character(id=str(uuid4()), user_id=hero.user_id, session_id=s.id, is_player=False,
        name='Counter ally', char_class='Wizard', race='Human', level=7, hp_current=60,
        ability_scores=abilities, derived={**calc_derived('Wizard',7,abilities,None),'hp_max':60},
        known_spells=['Counterspell'], prepared_spells=['Counterspell'], spell_slots={'3rd':2,'4th':1})
    db.add(peer)
    await db.flush()
    set_character_control(s, peer, user_id=s.user_id)
    enemies = deepcopy(s.game_state['enemies'])
    enemies[0].update(char_class='Wizard', level=7, known_spells=['Counterspell'],
        prepared_spells=['Counterspell'], spell_slots={'3rd':2}, equipment={}, class_resources={})
    s.game_state = {**s.game_state, 'enemies':enemies, 'companion_ids':[passenger.id,peer.id]}
    combat.entity_positions = {**combat.entity_positions,peer.id:{'x':5,'y':7}}
    combat.turn_order = [*combat.turn_order,{'character_id':peer.id,'name':peer.name,'is_player':False}]
    await db.commit()
    dice(d20=[15,1,1],damage=[6,5])
    first = await client.post(url+'/ai-turn',headers=headers,json=body)
    assert first.status_code == 200 and first.json()['reaction_prompt']['reactor_character_id'] == passenger.id, first.text
    hazard = choice(passenger,combat,first.json()['reaction_prompt'],'decline')
    resumed = await client.post(url+'/reaction',headers=headers,json=hazard)
    assert resumed.status_code == 200 and resumed.json()['ai_turn_resumable'],resumed.text
    injury = await client.post(url+'/ai-turn',headers=headers,json=body)
    assert injury.status_code == 200 and any(x['type']=='hellish_rebuke' for x in injury.json()['reaction_prompt']['options']),injury.text
    rebuke = {**choice(hero,combat,injury.json()['reaction_prompt'],'hellish_rebuke'),'target_id':'enemy'}
    return url,body,peer,hazard,rebuke,injury.json()


@pytest.mark.parametrize('survives',[False,True])
async def test_ai_paid_hit_waits_for_counter_then_resumes_remaining_attack(client,db_session,
        incoming_battle,combat_server_dice,survives):
    s,hero,combat,headers,decision=incoming_battle
    url,body,peer,hazard,rebuke,injury=await prepare(client,db_session,incoming_battle,combat_server_dice)
    combat_server_dice(d20=[1],damage=[4])
    waiting=await client.post(url+'/reaction',headers=headers,json=rebuke)
    assert waiting.status_code==200 and waiting.json().get('pending_counterspell'),waiting.text
    prompt=waiting.json()['reaction_prompt']
    assert prompt['reactor_character_id']==peer.id and prompt['spell_name']=='反制法术'
    await db_session.refresh(s); await db_session.refresh(hero); await db_session.refresh(combat)
    paid_hp=hero.hp_current
    assert s.game_state['enemies'][0]['hp_current']==100 and hero.spell_slots['1st']==2
    assert combat.turn_states['enemy']['attacks_made']==1 and turn_token(combat)==body['expected_turn_token']
    root_wait=await client.post(url+'/ai-turn',headers=headers,json=body)
    assert root_wait.status_code==200 and root_wait.json()['reaction_prompt']==prompt,root_wait.text
    answer={**choice(peer,combat,prompt,'counterspell' if survives else 'decline'),
        **({'target_id':'enemy','spell_slot_level':4} if survives else {})}
    children=await asyncio.gather(*(client.post(url+'/reaction',headers=headers,json=answer) for _ in range(2)))
    assert all(r.status_code==200 for r in children),[r.text for r in children]
    assert children[0].json()==children[1].json() and children[0].json()['ai_turn_resumable']
    await db_session.refresh(s); await db_session.refresh(hero); await db_session.refresh(peer)
    assert hero.hp_current==paid_hp and s.game_state['enemies'][0]['hp_current']==(92 if survives else 100)
    assert peer.spell_slots['4th']==(0 if survives else 1)
    combat_server_dice(d20=[15],damage=[4])
    final=await client.post(url+'/ai-turn',headers=headers,json=body)
    assert final.status_code==200 and final.json()['ai_return_complete'],final.text
    assert final.json()['attack_result']==injury['attack_result'] and decision.await_count==1
    await db_session.refresh(hero)
    assert hero.hp_current<paid_hp and hero.spell_slots['1st']==2
    assert (await client.post(url+'/ai-turn',headers=headers,json=body)).json()==final.json()
    for child in (hazard,rebuke,answer):
        replay=await client.post(url+'/reaction',headers=headers,json=child)
        assert replay.status_code==200 and not replay.json().get('pending_counterspell') and replay.json()['ai_return_complete'],replay.text


async def begin(client, db, battle, dice):
    values = await prepare(client, db, battle, dice)
    url, body, peer, hazard, rebuke, injury = values
    waiting = await client.post(url+'/reaction', headers=battle[3], json=rebuke)
    assert waiting.status_code == 200 and waiting.json()['pending_counterspell'], waiting.text
    answer = {**choice(peer,battle[2],waiting.json()['reaction_prompt'],'counterspell'),
        'target_id':'enemy','spell_slot_level':4}
    return (*values, answer)


@pytest.mark.parametrize('phase',['cast','counter'])
@pytest.mark.parametrize('fault',['effect','before_commit','after_commit'])
async def test_ai_return_counter_faults_keep_paid_hit_and_retry_once(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, phase, fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import ai_return_rebuke_counterspell_service as adapter, rebuke_counterspell_service as rules
    s, hero, combat, headers, decision = incoming_battle
    if phase == 'cast':
        url, body, peer, hazard, rebuke, injury = await prepare(client,db_session,incoming_battle,combat_server_dice)
        request, module, method = rebuke, adapter, 'continue_cast'
    else:
        url, body, peer, hazard, rebuke, injury, request = await begin(client,db_session,incoming_battle,combat_server_dice)
        module, method = rules, 'apply_enemy_checkpoint'
    real_effect, real_commit = getattr(module,method), AsyncSession.commit
    async def fail_effect(*args,**kwargs):
        await real_effect(*args,**kwargs)
        raise RuntimeError('AI rebuke fault')
    async def fail_commit(self):
        if fault == 'after_commit': await real_commit(self)
        raise RuntimeError('AI rebuke fault')
    monkeypatch.setattr(module,method,fail_effect if fault=='effect' else real_effect)
    monkeypatch.setattr(AsyncSession,'commit',fail_commit if fault!='effect' else real_commit)
    combat_server_dice(d20=[1],damage=[4])
    with pytest.raises(RuntimeError,match='AI rebuke fault'):
        await client.post(url+'/reaction',headers=headers,json=request)
    monkeypatch.setattr(module,method,real_effect)
    monkeypatch.setattr(AsyncSession,'commit',real_commit)
    for entity in (s,hero,peer,combat): await db_session.refresh(entity)
    assert hero.spell_slots['1st'] == (3 if phase=='cast' and fault!='after_commit' else 2)
    assert peer.spell_slots['4th'] == (0 if phase=='counter' and fault=='after_commit' else 1)
    assert s.game_state['enemies'][0]['hp_current'] == (92 if phase=='counter' and fault=='after_commit' else 100)
    assert combat.turn_states['enemy']['attacks_made']==1 and decision.await_count==1
    resumed = await client.post(url+'/reaction',headers=headers,json=request)
    assert resumed.status_code==200,resumed.text
    if phase=='cast':
        request={**choice(peer,combat,resumed.json()['reaction_prompt'],'counterspell'),'target_id':'enemy','spell_slot_level':4}
        resumed=await client.post(url+'/reaction',headers=headers,json=request)
    assert resumed.status_code==200 and resumed.json()['reaction_effect']['damage_dealt']==8,resumed.text
    assert (await client.post(url+'/reaction',headers=headers,json=request)).json()==resumed.json()
    combat_server_dice(d20=[15],damage=[4])
    final=await client.post(url+'/ai-turn',headers=headers,json=body)
    assert final.status_code==200 and final.json()['ai_return_complete'] and decision.await_count==1,final.text


@pytest.mark.parametrize('change',['frame','roll','fingerprint','marker','target_gone','target_banished'])
async def test_changed_ai_parent_cancels_only_its_paid_cast(client,db_session,incoming_battle,
        combat_server_dice,change):
    from services.gameplay_domain import read_gameplay_state,write_gameplay_state
    from services.combat_turn_state_service import get_turn_state,save_turn_state
    from services.instant_counterspell_service import windows
    s,hero,combat,headers,_=incoming_battle
    url,body,peer,hazard,rebuke,injury,answer=await begin(client,db_session,incoming_battle,combat_server_dice)
    for entity in (s,hero,combat): await db_session.refresh(entity)
    before_hp=hero.hp_current
    if change=='frame':
        state=get_turn_state(combat,'enemy')
        state['ai_attack_continuation']['attacks_completed']=0
        save_turn_state(combat,'enemy',state)
    elif change in {'roll','fingerprint'}:
        state=read_gameplay_state(s)
        key=next(iter(windows(s).values())).cast_state['ai_receipt']['key']
        if change=='roll': state.adjudication.combat_commands[key].response['attack_result']['d20']=2
        else: state.adjudication.combat_commands[key].fingerprint='changed-original-request'
        write_gameplay_state(s,state)
    elif change=='marker':
        state=get_turn_state(combat,hero.id)
        state['pending_defense_cast']={'counterspell_id':'new-cast'}
        save_turn_state(combat,hero.id,state)
    elif change=='target_gone': s.game_state={**s.game_state,'enemies':[]}
    else:
        enemies=deepcopy(s.game_state['enemies'])
        enemies[0]['class_resources']={'world_presence':{'status':'departed','reason':'banishment'}}
        s.game_state={**s.game_state,'enemies':enemies}
    await db_session.commit()
    answer={**answer,'reaction_type':'decline'}
    answer.pop('spell_slot_level')
    result=await client.post(url+'/reaction',headers=headers,json=answer)
    assert result.status_code==200 and result.json()['reaction_effect'].get('cancelled'),result.text
    for entity in (s,hero,peer): await db_session.refresh(entity)
    assert hero.hp_current==before_hp and hero.spell_slots['1st']==2 and peer.spell_slots['4th']==1
    assert not windows(s)
    if change!='target_gone': assert s.game_state['enemies'][0]['hp_current']==100
    assert (await client.post(url+'/reaction',headers=headers,json=answer)).json()==result.json()


async def test_invalid_bound_ai_parent_cannot_fall_through_to_immediate_rebuke(client,db_session,
        incoming_battle,combat_server_dice):
    from services.combat_turn_state_service import get_turn_state,save_turn_state
    s,hero,combat,headers,_=incoming_battle
    url,_,_,_,rebuke,_=await prepare(client,db_session,incoming_battle,combat_server_dice)
    await db_session.refresh(combat)
    state=get_turn_state(combat,'enemy')
    state['ai_attack_continuation']['attacks_completed']=0
    save_turn_state(combat,'enemy',state)
    await db_session.commit()
    result=await client.post(url+'/reaction',headers=headers,json=rebuke)
    assert result.status_code==409,result.text
    await db_session.refresh(s); await db_session.refresh(hero)
    assert hero.spell_slots['1st']==3 and s.game_state['enemies'][0]['hp_current']==100


async def test_rebuke_kill_finishes_ai_root_without_second_attack(client,db_session,incoming_battle,
        combat_server_dice):
    s,hero,combat,headers,decision=incoming_battle
    url,body,peer,hazard,rebuke,injury,answer=await begin(client,db_session,incoming_battle,combat_server_dice)
    await db_session.refresh(s); await db_session.refresh(hero)
    paid_hp=hero.hp_current
    enemies=deepcopy(s.game_state['enemies']); enemies[0]['hp_current']=1
    s.game_state={**s.game_state,'enemies':enemies}
    await db_session.commit()
    combat_server_dice(d20=[1],damage=[4])
    done=await client.post(url+'/reaction',headers=headers,json=answer)
    assert done.status_code==200 and done.json()['combat_over'] and done.json()['ai_return_complete'],done.text
    await db_session.refresh(hero)
    assert hero.hp_current==paid_hp and decision.await_count==1
    final=await client.post(url+'/ai-turn',headers=headers,json=body)
    assert final.status_code==200 and final.json()['combat_over'] and final.json()['attack_result']==injury['attack_result'],final.text
    for command in (hazard,rebuke,answer):
        replay=await client.post(url+'/reaction',headers=headers,json=command)
        assert replay.status_code==200 and replay.json()['combat_over'],replay.text


@pytest.mark.parametrize('controller',['human','ai','ai_never'])
async def test_ai_return_counter_follows_current_controller(client,db_session,incoming_battle,
        sample_user,combat_server_dice,controller):
    from datetime import datetime
    from api.auth import create_token
    from models import User,SessionMember
    from services.character_control_service import reconcile_control_change
    from services.instant_counterspell_service import windows
    s,hero,combat,headers,decision=incoming_battle
    url,body,peer,hazard,rebuke,injury,answer=await begin(client,db_session,incoming_battle,combat_server_dice)
    for entity in (s,peer,combat): await db_session.refresh(entity)
    combat_server_dice(d20=[1],damage=[4])
    if controller=='human':
        guest=User(id=str(uuid4()),username='return-counter-controller',password_hash='unused')
        db_session.add(guest); await db_session.flush()
        s.is_multiplayer,s.host_user_id=True,sample_user.id
        db_session.add_all([SessionMember(session_id=s.id,user_id=sample_user.id,character_id=hero.id,role='host',last_seen_at=datetime.utcnow()),
            SessionMember(session_id=s.id,user_id=guest.id,character_id=peer.id,role='player',last_seen_at=datetime.utcnow())])
        set_character_control(s,peer,user_id=guest.id)
        await db_session.commit()
        new_headers={'Authorization':f'Bearer {create_token(guest.id,guest.username)}'}
        public=(await client.get(url,headers=headers)).json()
        assert answer['pending_reaction_id'] not in str(public) and 'ai_receipt' not in str(public)
        assert (await client.post(url+'/reaction',headers=headers,json=answer)).status_code==403
        result=await client.post(url+'/reaction',headers=new_headers,json=answer)
        assert result.status_code==200 and result.json()['ai_turn_resumable'],result.text
        assert (await client.post(url+'/reaction',headers=new_headers,json=answer)).json()==result.json()
        assert (await client.post(url+'/reaction',headers=headers,json=answer)).status_code==403
    else:
        if controller=='ai_never': peer.class_resources={**(peer.class_resources or {}),'counterspell_policy':'never'}
        set_character_control(s,peer,user_id=None)
        assert await reconcile_control_change(db_session,s)
        await db_session.commit()
    await db_session.refresh(s); await db_session.refresh(peer)
    assert not windows(s) and s.game_state['enemies'][0]['hp_current']==(100 if controller=='ai_never' else 92)
    assert peer.spell_slots==({'3rd':2,'4th':0} if controller=='human' else {'3rd':1 if controller=='ai' else 2,'4th':1})
    combat_server_dice(d20=[15],damage=[4])
    final=await client.post(url+'/ai-turn',headers=headers,json=body)
    assert final.status_code==200 and final.json()['ai_return_complete'] and decision.await_count==1,final.text


@pytest.mark.parametrize('survives',[False,True])
async def test_last_ai_attack_also_keeps_its_rebuke_counter_chain(client,db_session,incoming_battle,
        combat_server_dice,survives):
    s,hero,combat,headers,decision=incoming_battle
    url,body,peer,hazard,first_rebuke,injury=await prepare(client,db_session,incoming_battle,combat_server_dice)
    declined={**first_rebuke,'reaction_type':'decline'}
    result=await client.post(url+'/reaction',headers=headers,json=declined)
    assert result.status_code==200,result.text
    combat_server_dice(d20=[15],damage=[4])
    second=await client.post(url+'/ai-turn',headers=headers,json=body)
    assert second.status_code==200 and second.json()['reaction_prompt'],second.text
    rebuke={**choice(hero,combat,second.json()['reaction_prompt'],'hellish_rebuke'),'target_id':'enemy'}
    waiting=await client.post(url+'/reaction',headers=headers,json=rebuke)
    assert waiting.status_code==200 and waiting.json().get('pending_counterspell'),waiting.text
    await db_session.refresh(hero); await db_session.refresh(combat)
    paid_hp=hero.hp_current
    assert combat.turn_states['enemy']['attacks_made']==2
    answer={**choice(peer,combat,waiting.json()['reaction_prompt'],'counterspell' if survives else 'decline'),
        **({'target_id':'enemy','spell_slot_level':4} if survives else {})}
    combat_server_dice(d20=[1],damage=[4])
    result=await client.post(url+'/reaction',headers=headers,json=answer)
    assert result.status_code==200 and result.json()['ai_turn_resumable'],result.text
    final=await client.post(url+'/ai-turn',headers=headers,json=body)
    assert final.status_code==200 and final.json()['ai_return_complete'],final.text
    for entity in (s,hero): await db_session.refresh(entity)
    assert hero.hp_current==paid_hp and s.game_state['enemies'][0]['hp_current']==(92 if survives else 100)
    assert final.json()['attack_result']==injury['attack_result'] and decision.await_count==1
    for command in (hazard,declined,rebuke,answer):
        replay=await client.post(url+'/reaction',headers=headers,json=command)
        assert replay.status_code==200 and replay.json()['ai_return_complete'] and not replay.json().get('pending_counterspell'),replay.text


async def test_end_guard_and_clock_close_keep_paid_root_without_remaining_attack(client,db_session,
        incoming_battle,combat_server_dice):
    from services.instant_counterspell_service import windows
    from services.long_casting_clock_service import leave_combat_clock
    s,hero,combat,headers,decision=incoming_battle
    url,body,peer,hazard,rebuke,injury,answer=await begin(client,db_session,incoming_battle,combat_server_dice)
    await db_session.refresh(hero)
    paid_hp=hero.hp_current
    ended=await client.post(url+'/end',headers=headers)
    assert ended.status_code==409,ended.text
    for entity in (s,hero,combat): await db_session.refresh(entity)
    assert len(windows(s))==1 and hero.hp_current==paid_hp
    await leave_combat_clock(db_session,s,combat)
    await db_session.commit()
    await db_session.refresh(s);await db_session.refresh(hero)
    assert not windows(s) and hero.hp_current==paid_hp and combat.current_turn_index==0
    assert hero.spell_slots['1st']==2 and decision.await_count==1
    for endpoint,request in [('ai-turn',body),('reaction',rebuke)]:
        replay=await client.post(url+'/'+endpoint,headers=headers,json=request)
        assert replay.status_code==200 and replay.json().get('ai_return_complete') and not replay.json().get('pending_counterspell'),replay.text
    assert not combat.turn_states['enemy'].get('ai_attack_continuation')
