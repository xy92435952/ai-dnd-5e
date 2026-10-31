"""Joint Mending admission checks against real public commands."""
from copy import deepcopy
from uuid import uuid4
import pytest
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_long_casting_player import player_cast,view,body,post,start  # noqa: F401
from tests.integration.test_mending_executor import broken,world_tick
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_exploration_counterspell import pair  # noqa: F401

pytestmark=pytest.mark.integration

@pytest.mark.parametrize('kind',['rage_resource','rage_condition','beast3','beast18','beast19','foreign_beast20'])
async def test_invalid_casting_state_blocks_preview_and_forged_start_without_cost(client,db_session,player_cast,kind):
    s,c,h=player_cast
    c.class_resources={}
    if kind=='rage_resource': c.class_resources={'raging':True}
    elif kind=='rage_condition': c.conditions=['raging']
    else:
        c.char_class='Wizard' if kind=='foreign_beast20' else 'Druid'
        c.level=int(kind[-2:]) if kind[-2:].isdigit() else 3
        c.class_resources={'wild_shape_active':'Wolf','wild_shape_hp':11,'wild_shape_rounds':100}
    await db_session.commit()
    before=deepcopy((c.equipment,c.class_resources,c.spell_slots,c.concentration,s.game_state))
    state=await view(client,s,c,h)
    assert state['start_disabled_reason']
    payload=body(c,state,spell_name='Mending',target={'item_id':'key-1','break_id':'split'})
    rejected=await client.post(f'/game/sessions/{s.id}/casting/start',headers=h,json=payload)
    assert rejected.status_code==400,rejected.text
    for row in (s,c): await db_session.refresh(row)
    assert (c.equipment,c.class_resources,c.spell_slots,c.concentration,s.game_state)==before
    assert world_tick(s)==0 and not read_gameplay_state(s).adjudication.long_castings

@pytest.mark.parametrize('shaped',[False,True])
async def test_archdruid_completes_without_components_and_replays_after_losing_exception(client,db_session,player_cast,shaped):
    s,c,h=player_cast;c.char_class='Druid';c.level=20
    c.conditions=['silenced']
    c.equipment={**c.equipment,'gear':c.equipment['gear'][1:],
        'weapons':[{'name':'Mace','equipped':True}],'shield':{'name':'Shield','equipped':True}}
    c.class_resources={'wild_shape_active':'Wolf','wild_shape_hp':11,'wild_shape_rounds':100} if shaped else {}
    await db_session.commit()
    state=await view(client,s,c,h);assert not state['start_disabled_reason']
    original,first=await start(client,s,c,h,state)
    for _ in range(9):
        result=await post(client,s,h,'continue',body(c,await view(client,s,c,h),casting_id=first['casting_id']))
    assert result['phase']=='completed'
    for row in (s,c): await db_session.refresh(row)
    assert world_tick(s)==10 and c.equipment['gear'][0]['physical_damage']['breaks'][0]['repaired']
    assert c.spell_slots=={'1st':4,'2nd':2} and not c.concentration
    c.level=19;c.class_resources={**c.class_resources,'raging':True};await db_session.commit()
    assert (await post(client,s,h,'start',original))['phase']=='completed'
    await db_session.refresh(s);assert world_tick(s)==10

@pytest.mark.parametrize('changed',['rage','beast','lost_archdruid'])
async def test_ongoing_state_change_interrupts_without_more_time_and_old_request_stays_terminal(client,db_session,player_cast,changed):
    s,c,h=player_cast
    if changed=='lost_archdruid':
        c.char_class='Druid';c.level=20;c.conditions=['silenced']
        c.equipment={**c.equipment,'gear':c.equipment['gear'][1:]}
    await db_session.commit()
    original,first=await start(client,s,c,h)
    await db_session.refresh(c)
    if changed=='rage': c.class_resources={**c.class_resources,'raging':True}
    elif changed=='beast': c.class_resources={**c.class_resources,'wild_shape_active':'Wolf'}
    else: c.level=19
    await db_session.commit()
    result=await post(client,s,h,'continue',body(c,await view(client,s,c,h),casting_id=first['casting_id']))
    assert result['phase']=='interrupted'
    for row in (s,c): await db_session.refresh(row)
    assert world_tick(s)==1 and not c.concentration
    assert (await post(client,s,h,'start',original))['phase']=='interrupted'

@pytest.mark.parametrize('option',['quickened','extended','distant','subtle'])
async def test_long_casting_rejects_unimplemented_client_metamagic_without_silent_fallback(client,db_session,player_cast,option):
    s,c,h=player_cast;c.char_class='Sorcerer';c.level=5;c.class_resources={'sorcery_points':5}
    await db_session.commit()
    state=await view(client,s,c,h)
    req=body(c,state,spell_name='Mending',target={'item_id':'key-1','break_id':'split'},metamagic=option)
    response=await client.post(f'/game/sessions/{s.id}/casting/start',headers=h,json=req)
    assert response.status_code==(400 if option in ('distant','subtle') else 422),response.text
    for row in (s,c): await db_session.refresh(row)
    assert world_tick(s)==0 and c.class_resources['sorcery_points']==5 and not c.concentration

@pytest.mark.parametrize('archdruid',[False,True])
async def test_componentless_cast_has_no_exploration_counterspell_trigger(client,db_session,pair,archdruid):
    s,c,peer,h=pair;c.char_class='Druid';c.level=20 if archdruid else 19
    await db_session.commit()
    _,first=await start(client,s,c,h)
    assert first['awaiting_reaction'] is (not archdruid)
    assert bool((await view(client,s,peer,h))['reaction']) is (not archdruid)
    await db_session.refresh(peer);assert peer.spell_slots=={'3rd':2,'4th':1}

@pytest.mark.parametrize('archdruid',[False,True])
async def test_componentless_cast_has_no_combat_counterspell_trigger(client,db_session,fighter_battle,archdruid):
    from tests.integration.test_long_casting_counterspell import setup
    s,c,b,h=await setup(db_session,fighter_battle,defend=False)
    c.char_class='Druid';c.level=20 if archdruid else 19
    await db_session.commit()
    _,first=await start(client,s,c,h)
    assert first['phase']==('casting' if archdruid else 'interrupted')
    await db_session.refresh(s)
    assert s.game_state['enemies'][0]['spell_slots']['3rd']==(2 if archdruid else 1)

@pytest.mark.parametrize('fault',[None,'before','after'])
async def test_actual_rage_immediately_ends_mending_and_replay_cannot_cancel_later_cast(client,db_session,fighter_battle,monkeypatch,fault):
    from tests.integration.test_mending_executor import equip
    from services.long_casting_clock_service import enter_combat_clock
    from unittest.mock import AsyncMock
    import api.combat.class_features as api
    s,c,b,h=fighter_battle;equip(c);c.char_class='Barbarian'
    c.cantrips=[];c.feats=[{'name':'Magic Initiate','spellcasting_class':'Wizard','cantrips':['Mending','Fire Bolt'],'spell':'Shield'}]
    c.class_resources={'rage_remaining':2};enter_combat_clock(s,b);await db_session.commit()
    monkeypatch.setattr(api,'narrate_action',AsyncMock(return_value=None))
    original,first=await start(client,s,c,h)
    payload={'request_id':str(uuid4()),'feature_name':'rage','entity_id':c.id,'combat_id':b.id,'expected_turn_token':f'1:0:{c.id}'}
    if fault:
        commit=api.commit_revisioned
        fired=False
        async def faulty(*args,**kwargs):
            nonlocal fired
            if not fired:
                fired=True
                if fault=='after': await commit(*args,**kwargs)
                raise RuntimeError('rage acceptance fault')
            return await commit(*args,**kwargs)
        monkeypatch.setattr(api,'commit_revisioned',faulty)
        with pytest.raises(RuntimeError,match='rage acceptance fault'):
            await client.post(f'/game/combat/{s.id}/class-feature',headers=h,json=payload)
    response=await client.post(f'/game/combat/{s.id}/class-feature',headers=h,json=payload)
    assert response.status_code==200,response.text
    for row in (s,c,b): await db_session.refresh(row)
    assert not c.concentration and c.class_resources['raging']
    assert c.class_resources['rage_remaining']==1 and b.turn_states[c.id]['bonus_action_used']
    assert read_gameplay_state(s).adjudication.long_castings[first['casting_id']].phase=='interrupted'
    assert (await post(client,s,h,'start',original))['phase']=='interrupted'
    # Trusted next-turn fixture, then a real second cast. Replay the old rage command.
    c.class_resources={**c.class_resources,'raging':False}
    b.round_number=2;b.turn_states={}
    await db_session.commit()
    _,second=await start(client,s,c,h)
    again=await client.post(f'/game/combat/{s.id}/class-feature',headers=h,json=payload)
    assert again.status_code==200 and again.json()==response.json()
    for row in (s,c): await db_session.refresh(row)
    assert c.concentration and not c.class_resources['raging']
    assert c.class_resources['rage_remaining']==1
    assert read_gameplay_state(s).adjudication.long_castings[second['casting_id']].phase=='casting'

async def test_ai_finishes_componentless_archdruid_cast_then_human_recovers_original(client,db_session,fighter_battle,monkeypatch):
    from tests.integration.test_mending_executor import equip
    from tests.integration.test_ai_long_casting import ai,mock_enemy_turn
    from tests.integration.test_long_casting_handoff import control,reload
    from services.long_casting_clock_service import enter_combat_clock
    s,c,b,h=fighter_battle;equip(c);c.char_class='Druid';c.level=20
    c.equipment={**c.equipment,'gear':c.equipment['gear'][1:]};c.conditions=['silenced']
    c.class_resources={'wild_shape_active':'Wolf','wild_shape_hp':11,'wild_shape_rounds':100}
    enter_combat_clock(s,b);await db_session.commit()
    decision=mock_enemy_turn(monkeypatch,c.id)
    original,first=await start(client,s,c,h);await control(client,s,c,h)
    for n in range(1,11):
        req,result=await ai(client,db_session,s,b,h)
        assert result['spell_result']['credited_rounds']==n
        assert (await ai(client,db_session,s,b,h,req))[1]==result
        await ai(client,db_session,s,b,h)
    await reload(db_session,s,c,b)
    assert world_tick(s)==10 and decision.await_count==10 and result['spell_result']['phase']=='completed'
    assert c.equipment['gear'][0]['physical_damage']['breaks'][0]['repaired']
    await control(client,s,c,h,'human')
    assert (await post(client,s,h,'start',original))['phase']=='completed'
