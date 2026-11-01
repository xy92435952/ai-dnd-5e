import asyncio
from copy import deepcopy
from uuid import uuid4
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from services.combat_spell_effect_service import _apply_condition_to_character, _apply_condition_to_enemy
from services.combat_death_save_service import turn_token
from services.long_casting_clock_service import enter_combat_clock, world_tick, leave_combat_clock
from services.exploration_interval_service import advance_exploration_interval
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark=pytest.mark.integration


async def stage(db,fixture):
    s,c,b,h=fixture
    enter_combat_clock(s,b)
    _apply_condition_to_character(c,'blinded',10,caster_id='caster',spell_name='Blindness/Deafness',spell_level=2)
    enemies=deepcopy(s.game_state['enemies'])
    _apply_condition_to_enemy(enemies[0],'blinded',10,caster_id='caster',spell_name='Blindness/Deafness',spell_level=2)
    s.game_state={**s.game_state,'enemies':enemies}
    await db.commit()
    return s,c,b,h,f'/game/combat/{s.id}'


async def end_turn(client,s,c,b,h,url):
    body={'combat_id':b.id,'expected_turn_token':turn_token(b),'request_id':str(uuid4())}
    result=await client.post(url+'/end-turn',headers=h,json=body)
    assert result.status_code==200,result.text
    return body,result.json()


async def snapshot(db,s,c):
    await db.refresh(s);await db.refresh(c)
    return deepcopy((s.game_state,c.conditions,c.condition_durations,c.class_resources))


@pytest.mark.parametrize('acted',[False,True])
async def test_partial_combat_end_and_exploration_persist_once(client,db_session,fighter_battle,acted):
    s,c,b,h,url=await stage(db_session,fighter_battle)
    if acted:await end_turn(client,s,c,b,h,url)
    else:
        b.turn_states={c.id:{'action_used':True}}
        await db_session.commit()
    body={'combat_id':b.id,'request_id':str(uuid4())}
    responses=await asyncio.gather(*(client.post(url+'/end',headers=h,json=body) for _ in range(2)))
    assert [r.status_code for r in responses]==[200,200],[r.text for r in responses]
    assert responses[0].json()==responses[1].json()
    before=await snapshot(db_session,s,c)
    assert not s.combat_active and world_tick(s)==1
    assert c.condition_durations['blinded']['duration_rounds']==9
    assert s.game_state['enemies'][0]['condition_durations']['blinded']['duration_rounds']==9
    for _ in range(2):
        public=await client.get(f'/game/sessions/{s.id}',headers=h)
        assert public.status_code==200 and '_condition_time_bookmarks' not in public.text
        assert (await client.post(url+'/end',headers=h,json=body)).json()==responses[0].json()
    assert await snapshot(db_session,s,c)==before
    await advance_exploration_interval(db_session,s,'source-period-exploration')
    await db_session.commit();await snapshot(db_session,s,c)
    assert world_tick(s)==2
    assert c.condition_durations['blinded']['duration_rounds']==8
    assert s.game_state['enemies'][0]['condition_durations']['blinded']['duration_rounds']==8


@pytest.mark.parametrize('after',[False,True])
async def test_combat_close_fault_rolls_back_or_replays_source_time(client,db_session,fighter_battle,monkeypatch,after):
    s,c,b,h,url=await stage(db_session,fighter_battle)
    await end_turn(client,s,c,b,h,url)
    before=await snapshot(db_session,s,c)
    body={'combat_id':b.id,'request_id':str(uuid4())}
    commit=AsyncSession.commit
    async def fault(db):
        if after:await commit(db)
        raise RuntimeError('clock commit fault')
    monkeypatch.setattr(AsyncSession,'commit',fault)
    with pytest.raises(RuntimeError,match='clock commit fault'):
        await client.post(url+'/end',headers=h,json=body)
    monkeypatch.setattr(AsyncSession,'commit',commit)
    saved=await snapshot(db_session,s,c)
    if not after:assert saved==before
    result=await client.post(url+'/end',headers=h,json=body)
    assert result.status_code==200,result.text
    await snapshot(db_session,s,c)
    assert world_tick(s)==1
    assert c.condition_durations['blinded']['duration_rounds']==9
    assert s.game_state['enemies'][0]['condition_durations']['blinded']['duration_rounds']==9
    final=await snapshot(db_session,s,c)
    assert (await client.post(url+'/end',headers=h,json=body)).json()==result.json()
    assert await snapshot(db_session,s,c)==final


async def test_full_round_enemy_ai_and_repeat_do_not_double_age(client,db_session,fighter_battle,monkeypatch,combat_turn_intent):
    s,c,b,h,url=await stage(db_session,fighter_battle)
    await end_turn(client,s,c,b,h,url)
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision',AsyncMock(return_value={'action_type':'dodge','_planned':True}))
    body=await combat_turn_intent(s.id)
    result=await client.post(url+'/ai-turn',headers=h,json=body)
    assert result.status_code==200,result.text
    before=await snapshot(db_session,s,c)
    assert world_tick(s)==1 and c.condition_durations['blinded']['duration_rounds']==9
    assert s.game_state['enemies'][0]['condition_durations']['blinded']['duration_rounds']==9
    assert (await client.post(url+'/ai-turn',headers=h,json=body)).status_code in {200,409}
    assert await snapshot(db_session,s,c)==before


async def test_direct_replacement_captures_final_round_before_retaining_old_npc(client,db_session,fighter_battle):
    from services.stoneskin_presence_service import LEDGER
    from tests.integration.test_stoneskin_presence import next_encounter
    from services.long_casting_clock_service import advance_combat_clock
    s,c,b,h,url=await stage(db_session,fighter_battle)
    await end_turn(client,s,c,b,h,url)
    await db_session.refresh(b);await snapshot(db_session,s,c)
    new=await next_encounter(db_session,s)
    await db_session.refresh(c)
    assert world_tick(s)==1 and c.condition_durations['blinded']['duration_rounds']==9
    assert s.game_state[LEDGER]['target']['actor']['condition_durations']['blinded']['duration_rounds']==9
    new.round_number=2
    await advance_combat_clock(db_session,s,new,previous_round=1)
    await db_session.commit();await snapshot(db_session,s,c)
    assert world_tick(s)==2 and c.condition_durations['blinded']['duration_rounds']==8
    assert s.game_state[LEDGER]['target']['actor']['condition_durations']['blinded']['duration_rounds']==8


@pytest.mark.parametrize('matching',['authored','same_name','same_template','ambiguous'])
async def test_ordinary_source_survives_replacement_and_only_unique_identity_reenters(client,db_session,fighter_battle,matching):
    from schemas.gameplay import WorldEntity
    from services.gameplay_domain import read_gameplay_state,write_gameplay_state
    from services.stoneskin_presence_service import LEDGER
    from services.condition_time_service import advance_encounter_condition_time
    from tests.integration.test_stoneskin_presence import next_encounter
    s,c,b,h,url=await stage(db_session,fighter_battle)
    enemies=deepcopy(s.game_state['enemies']);enemies[0]['source_monster_id']='old-guard'
    s.game_state={**s.game_state,'enemies':enemies}
    if matching!='same_template':
        world=read_gameplay_state(s)
        world.world.entities['old-guard']=WorldEntity(id='old-guard',name=enemies[0]['name'],kind='npc',state={'hp_current':1000})
        write_gameplay_state(s,world)
    await db_session.commit()
    await next_encounter(db_session,s)
    assert 'target' in s.game_state[LEDGER]
    await advance_encounter_condition_time(db_session,s,elapsed_rounds=2,period='world:2')
    await db_session.commit();await db_session.refresh(s)
    assert s.game_state[LEDGER]['target']['actor']['condition_durations']['blinded']['duration_rounds']==8
    for path in [f'/game/sessions/{s.id}',url]:
        public=await client.get(path,headers=h)
        assert public.status_code==200 and LEDGER not in public.text and 'condition_clock' not in public.text
    module=SimpleNamespace(parsed_content={'monsters':[{'id':'old-guard','name':enemies[0]['name'],'hp':1000}]})
    initial=[{'name':enemies[0]['name']}]
    if matching=='ambiguous':initial*=2
    if matching=='same_name':module=None
    new=await next_encounter(db_session,s,module=module,initial=initial)
    if matching=='authored':
        assert 'target' in new.entity_positions
        actor=next(e for e in s.game_state['enemies'] if e['id']=='target')
        assert actor['condition_durations']['blinded']['duration_rounds']==8
        assert not s.game_state.get(LEDGER)
    else:
        assert 'target' not in new.entity_positions
        assert 'target' in s.game_state[LEDGER]
        await advance_encounter_condition_time(db_session,s,elapsed_rounds=8,period='world:10')
        await db_session.commit();await db_session.refresh(s)
        assert not s.game_state.get(LEDGER)


@pytest.mark.parametrize('concentration',[False,True])
async def test_offboard_world_death_ends_only_concentration_sources(db_session,fighter_battle,concentration):
    import json
    from schemas.gameplay import WorldEntity
    from services.gameplay_domain import read_gameplay_state,write_gameplay_state
    from services.state_applicator import StateApplicator
    from services.concentration_identity_service import record_concentration_transition
    from services.stoneskin_presence_service import LEDGER
    from tests.integration.test_stoneskin_presence import next_encounter
    s,c,b,h=fighter_battle
    enemies=deepcopy(s.game_state['enemies']);enemies[0]['source_monster_id']='old-caster'
    if concentration:
        enemies[0]['concentration']='Bless'
        record_concentration_transition(enemies[0],'Bless')
    _apply_condition_to_character(c,'blessed',10,caster_id='target',spell_name='Bless',spell_level=1,is_concentration=concentration)
    s.game_state={**s.game_state,'enemies':enemies}
    world=read_gameplay_state(s)
    world.world.entities['old-caster']=WorldEntity(id='old-caster',name='Old caster',kind='npc',state={'hp_current':1000})
    write_gameplay_state(s,world);await db_session.commit()
    await next_encounter(db_session,s)
    assert bool(s.game_state.get(LEDGER)) is concentration
    await StateApplicator(db_session).apply(s,json.dumps({'narrative':'The distant caster falls.',
        'state_delta':{'world_changes':{'entities':[{'id':'old-caster','name':'Old caster','kind':'npc','state':{'hp_current':0,'dead':True,'life_state':'dead'}}]}}}),characters=[c])
    await db_session.commit();await db_session.refresh(c);await db_session.refresh(s)
    assert ('blessed' in c.conditions) is not concentration
    assert not s.game_state.get(LEDGER)


async def test_multiplayer_driver_permission_precedes_close_replay(client,db_session,fighter_battle):
    from datetime import datetime
    from models import User,SessionMember
    from api.auth import create_token
    s,c,b,h,url=await stage(db_session,fighter_battle)
    guest=User(id=str(uuid4()),username='clock-period-guest',password_hash='unused')
    db_session.add(guest);await db_session.flush()
    s.is_multiplayer=True;s.host_user_id=c.user_id
    db_session.add_all([SessionMember(session_id=s.id,user_id=c.user_id,character_id=c.id,role='host',last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id,user_id=guest.id,role='player',last_seen_at=datetime.utcnow())])
    await db_session.commit()
    await end_turn(client,s,c,b,h,url)
    before=await snapshot(db_session,s,c)
    body={'combat_id':b.id,'request_id':str(uuid4())}
    gh={'Authorization':f'Bearer {create_token(guest.id,guest.username)}'}
    assert (await client.post(url+'/end',headers=gh,json=body)).status_code==403
    assert await snapshot(db_session,s,c)==before
    done=await client.post(url+'/end',headers=h,json=body)
    assert done.status_code==200,done.text
    final=await snapshot(db_session,s,c)
    assert world_tick(s)==1
    assert (await client.post(url+'/end',headers=gh,json=body)).status_code==403
    assert await snapshot(db_session,s,c)==final
    assert (await client.post(url+'/end',headers=h,json=body)).json()==done.json()
    public=await client.get(f'/game/sessions/{s.id}',headers=gh)
    assert public.status_code==200 and '_condition_time_bookmarks' not in public.text and 'condition_clock' not in public.text
