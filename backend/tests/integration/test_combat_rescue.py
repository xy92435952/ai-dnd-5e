from copy import deepcopy
from uuid import uuid4
import pytest
from api.auth import create_token
from models import Character, CombatState, SessionMember
from services.dnd_rules import default_death_saves


@pytest.fixture
async def rescue_battle(db_session,sample_session,sample_character,sample_user):
    session,hero=sample_session,sample_character
    hero.equipment={'weapons':[]};hero.class_resources={};hero.conditions=[];hero.hp_current=20
    ally=Character(id=str(uuid4()),name='Fallen ally',session_id=session.id,is_player=False,
        char_class='Fighter',level=1,race='Human',ability_scores={'str':10,'dex':10,'con':10,'int':10,'wis':10,'cha':10},
        derived={'hp_max':12,'ac':10},hp_current=0,conditions=['unconscious','prone'],
        death_saves=default_death_saves(stable=True),class_resources={})
    db_session.add(ally)
    session.combat_active=True
    session.game_state={**session.game_state,'companion_ids':[ally.id],
        'enemies':[{'id':'foe','name':'Guard','hp_current':50,'derived':{'hp_max':50,'ac':12}}]}
    combat=CombatState(session_id=session.id,round_number=1,current_turn_index=0,
        turn_order=[{'character_id':hero.id,'is_player':True},{'character_id':'foe','is_enemy':True}],
        entity_positions={hero.id:{'x':5,'y':5},ally.id:{'x':5,'y':6},'foe':{'x':16,'y':5}},turn_states={},grid_data={})
    db_session.add(combat);await db_session.commit()
    headers={'Authorization':f'Bearer {create_token(sample_user.id,sample_user.username)}'}
    command={'request_id':str(uuid4()),'entity_id':hero.id,'combat_id':combat.id,'expected_turn_token':f'1:0:{hero.id}'}
    return session,hero,ally,combat,headers,command


@pytest.mark.parametrize('multiplayer',[False,True])
async def test_rescue_drag_move_receipts_and_stable_exit(client,db_session,rescue_battle,sample_user,multiplayer):
    session,hero,ally,combat,headers,command=rescue_battle
    if multiplayer:
        session.is_multiplayer=True;session.host_user_id=sample_user.id
        db_session.add(SessionMember(session_id=session.id,user_id=sample_user.id,character_id=hero.id,role='host'))
    combat.grid_data={'_authored_objective':{'definition':{'id':'escape','title':'救出同伴','kind':'reach_zone','resolution':'automatic',
        'cells':[{'x':7,'y':5},{'x':7,'y':6}]},'participant_ids':[hero.id,ally.id],'scene_id':'rescue'}}
    await db_session.commit()
    url=f'/game/combat/{session.id}'
    intent={**command,'action_text':'rescue_drag','target_id':ally.id}
    first=await client.post(url+'/action',headers=headers,json=intent)
    assert first.status_code==200,first.text
    assert (await client.post(url+'/action',headers=headers,json=intent)).json()==first.json()
    fresh=await client.get(url,headers=headers)
    assert fresh.status_code==200
    await db_session.refresh(hero);await db_session.refresh(ally);await db_session.refresh(combat)
    assert hero.class_resources['rescue_target']==ally.id and ally.class_resources['assisted_by']==hero.id
    assert ally.hp_current==0 and ally.death_saves['stable'] and 'unconscious' in ally.conditions
    assert combat.turn_states[hero.id]['action_used']
    move={**command,'request_id':str(uuid4()),'to_x':7,'to_y':5}
    moved=await client.post(url+'/move',headers=headers,json=move)
    assert moved.status_code==200,moved.text
    result=moved.json()
    assert result['movement_cost']==4 and result['entity_positions'][ally.id]=={'x':7,'y':6}
    assert result['combat_over'] and result['outcome']=='objective_success'
    assert (await client.post(url+'/move',headers=headers,json=move)).json()==result
    await db_session.refresh(ally);await db_session.refresh(session)
    assert ally.hp_current==0 and ally.death_saves['stable'] and not session.combat_active


@pytest.mark.parametrize('reason',['distant','large','dead','healthy','no_hand','wall','occupied','budget'])
async def test_rescue_rejects_invalid_targets_and_passenger_routes_without_cost(client,db_session,rescue_battle,reason):
    session,hero,ally,combat,headers,command=rescue_battle
    if reason=='distant':combat.entity_positions={**combat.entity_positions,ally.id:{'x':5,'y':8}}
    if reason=='large':ally.derived={**ally.derived,'size':'Large'}
    if reason=='dead':ally.death_saves=default_death_saves(failures=3)
    if reason=='healthy':ally.hp_current=1
    if reason=='no_hand':hero.equipment={'weapons':[{'name':'sword','equipped':True}],'shield':{'name':'shield','equipped':True}}
    await db_session.commit()
    url=f'/game/combat/{session.id}'
    response=await client.post(url+'/action',headers=headers,json={**command,'action_text':'rescue_drag','target_id':ally.id})
    if reason in {'wall','occupied','budget'}:
        assert response.status_code==200,response.text
        await db_session.refresh(combat)
        if reason=='wall':combat.grid_data={'6_6':'wall'}
        if reason=='occupied':combat.entity_positions={**combat.entity_positions,'foe':{'x':7,'y':6}}
        if reason=='budget':combat.turn_states={hero.id:{**combat.turn_states[hero.id],'movement_used':4}}
        await db_session.commit()
        before=deepcopy(combat.entity_positions)
        response=await client.post(url+'/move',headers=headers,json={**command,'request_id':str(uuid4()),'to_x':7,'to_y':5})
        assert response.status_code==400,response.text
        await db_session.refresh(combat)
        assert combat.entity_positions==before
    else:
        assert response.status_code==400,response.text
        await db_session.refresh(hero);await db_session.refresh(combat)
        assert not hero.class_resources.get('rescue_target') and not combat.turn_states.get(hero.id,{}).get('action_used')


async def test_awakening_releases_drag_and_unstable_ally_does_not_complete_exit(client,db_session,rescue_battle):
    session,hero,ally,combat,headers,command=rescue_battle
    url=f'/game/combat/{session.id}'
    first=await client.post(url+'/action',headers=headers,json={**command,'action_text':'rescue_drag','target_id':ally.id})
    assert first.status_code==200,first.text
    ally.hp_current=2;ally.conditions=[]
    await db_session.commit()
    moved=await client.post(url+'/move',headers=headers,json={**command,'request_id':str(uuid4()),'to_x':6,'to_y':5})
    assert moved.status_code==200,moved.text
    assert moved.json()['movement_cost']==1 and moved.json()['entity_positions'][ally.id]=={'x':5,'y':6}
    await db_session.refresh(hero);await db_session.refresh(ally)
    assert not hero.class_resources.get('rescue_target') and not ally.class_resources.get('assisted_by')


async def test_drag_hazard_damage_replays_once_and_revokes_stability(client,db_session,rescue_battle,monkeypatch):
    session,hero,ally,combat,headers,command=rescue_battle
    combat.grid_data={'6_6':{'terrain':'hazard','damage_dice':'1d4','damage_type':'fire'}}
    await db_session.commit()
    monkeypatch.setattr('services.combat_hazard_service.roll_dice',lambda _: {'total':2,'rolls':[2]})
    url=f'/game/combat/{session.id}'
    assert (await client.post(url+'/action',headers=headers,json={**command,'action_text':'rescue_drag','target_id':ally.id})).status_code==200
    move={**command,'request_id':str(uuid4()),'to_x':6,'to_y':5}
    first=await client.post(url+'/move',headers=headers,json=move)
    assert first.status_code==200,first.text
    await db_session.refresh(ally)
    saves=deepcopy(ally.death_saves)
    assert saves['failures']==1 and not saves['stable']
    assert (await client.post(url+'/move',headers=headers,json=move)).json()==first.json()
    await db_session.refresh(ally)
    assert ally.death_saves==saves


async def test_incapacitated_rescuer_cannot_complete_movement(client,db_session,rescue_battle,monkeypatch):
    session,hero,ally,combat,headers,command=rescue_battle
    url=f'/game/combat/{session.id}'
    assert (await client.post(url+'/action',headers=headers,json={**command,'action_text':'rescue_drag','target_id':ally.id})).status_code==200
    async def stop(**kwargs):
        from services.dnd_rules import apply_character_damage
        actual=await kwargs['db'].get(Character,hero.id)
        apply_character_damage(actual,20)
        return []
    monkeypatch.setattr('api.combat.movement._resolve_opportunity_attacks',stop)
    moved=await client.post(url+'/move',headers=headers,json={**command,'request_id':str(uuid4()),'to_x':7,'to_y':5})
    assert moved.status_code==200,moved.text
    assert moved.json()['movement_stop']['reason']=='incapacitated'
    assert moved.json()['entity_positions'][hero.id]=={'x':5,'y':5}
    assert moved.json()['entity_positions'][ally.id]=={'x':5,'y':6}


async def test_rescue_receipt_does_not_override_controller_takeover(client,db_session,rescue_battle):
    from services.character_control_service import set_character_control
    session,hero,ally,combat,headers,command=rescue_battle
    url=f'/game/combat/{session.id}'
    intent={**command,'action_text':'rescue_drag','target_id':ally.id}
    assert (await client.post(url+'/action',headers=headers,json=intent)).status_code==200
    await db_session.refresh(session)
    set_character_control(session,hero,user_id='other-controller')
    await db_session.commit()
    denied=await client.post(url+'/action',headers=headers,json=intent)
    assert denied.status_code==403,denied.text


def test_unstable_passenger_needs_stabilization_for_safe_exit():
    from types import SimpleNamespace as NS
    from services.encounter_objectives import objective_progress
    combat=NS(grid_data={'_authored_objective':{'definition':{'id':'out','title':'出口','kind':'reach_zone',
        'cells':[{'x':1,'y':1},{'x':1,'y':2}]},'participant_ids':['a','b']}},
        entity_positions={'a':{'x':1,'y':1},'b':{'x':1,'y':2}},round_number=1)
    entities={'a':{'hp_current':10,'class_resources':{'rescue_target':'b'}},
        'b':{'hp_current':0,'class_resources':{'assisted_by':'a'},'death_saves':default_death_saves()}}
    assert not objective_progress(combat,entities)['condition_met']
    entities['b']['death_saves']['stable']=True
    assert objective_progress(combat,entities)['condition_met']


@pytest.mark.parametrize('multiplayer',[False,True])
async def test_continuous_check_rescue_rest_and_earned_growth(client,db_session,rescue_battle,sample_user,monkeypatch,multiplayer):
    """Scripted adventure: real HTTP mechanics; encounter setup and DM text are controlled."""
    import json
    from unittest.mock import AsyncMock
    from models import User
    from schemas.gameplay import MilestoneDefinition,MilestoneRequirement
    from services.adjudication_service import register_pending_check,check_prompt
    from services.gameplay_domain import read_gameplay_state,write_gameplay_state
    session,hero,ally,combat,headers,command=rescue_battle
    session.combat_active=False
    record=register_pending_check(session,{'check_type':'运动','dc':12},character_id=hero.id,
        user_id=sample_user.id,action_text='确认撤离通道能否通过')
    session.game_state={**session.game_state,'last_turn':{'needs_check':check_prompt(record),'last_actor_user_id':sample_user.id}}
    await db_session.commit()
    check={'session_id':session.id,'character_id':hero.id,'check_id':record.id}
    rolled=await client.post('/game/skill-check',headers=headers,json=check)
    assert rolled.status_code==200,rolled.text
    replayed=(await client.post('/game/skill-check',headers=headers,json=check)).json()
    assert replayed['replayed'] and all(replayed[key]==rolled.json()[key] for key in ('d20','total','dc','success'))
    dm=AsyncMock(return_value={'success':True,'result':json.dumps({'narrative':'通道状况已经确认，可沿已知出口撤离。','needs_check':{'required':False},'state_delta':{}})})
    monkeypatch.setattr('services.langgraph_client.langgraph_client.call_dm_agent',dm)
    continuation={'session_id':session.id,'resolution_id':record.id,'action_source':'system_action','action_text':'继续检定结果'}
    resolved=await client.post('/game/action',headers=headers,json=continuation)
    assert resolved.status_code==200,resolved.text
    assert (await client.post('/game/action',headers=headers,json=continuation)).json()==resolved.json()
    assert dm.await_count==1
    await db_session.refresh(session)
    session.combat_active=True
    guest_headers=None
    if multiplayer:
        guest=User(id=str(uuid4()),username='rescue-guest',password_hash='unused')
        db_session.add(guest)
        ally.user_id=guest.id;ally.is_player=True
        session.is_multiplayer=True;session.host_user_id=sample_user.id
        session.game_state={**session.game_state,'companion_ids':[],
            'multiplayer':{'current_speaker_user_id':sample_user.id,
                'online_user_ids':[sample_user.id,guest.id],'game_started':True,'speak_round':1}}
        db_session.add_all([SessionMember(session_id=session.id,user_id=sample_user.id,character_id=hero.id,role='host'),
            SessionMember(session_id=session.id,user_id=guest.id,character_id=ally.id,role='player')])
        guest_headers={'Authorization':f'Bearer {create_token(guest.id,guest.username)}'}
    combat.grid_data={'_authored_objective':{'definition':{'id':'escape','title':'撤离','kind':'reach_zone','resolution':'automatic',
        'cells':[{'x':7,'y':5},{'x':7,'y':6}]},'participant_ids':[hero.id,ally.id],'scene_id':'rescue'}}
    core=read_gameplay_state(session)
    core.progression.milestones['safe']=MilestoneDefinition(id='safe',title='伙伴生还',target_level=2,
        requirements=[MilestoneRequirement(kind='fact',subject_id='ally-safe')])
    write_gameplay_state(session,core)
    await db_session.commit()
    url=f'/game/combat/{session.id}'
    rescue=await client.post(url+'/action',headers=headers,json={**command,'action_text':'rescue_drag','target_id':ally.id})
    assert rescue.status_code==200,rescue.text
    move={**command,'request_id':str(uuid4()),'to_x':7,'to_y':5}
    moved=await client.post(url+'/move',headers=headers,json=move)
    assert moved.status_code==200 and moved.json()['outcome']=='objective_success',moved.text
    assert (await client.post(url+'/move',headers=headers,json=move)).json()==moved.json()
    for viewer in [headers]+([guest_headers] if guest_headers else []):
        snapshot=await client.get(f'/game/sessions/{session.id}',headers=viewer)
        assert snapshot.status_code==200 and not snapshot.json()['combat_active']
    rest_url=f'/game/sessions/{session.id}/rest?rest_type=short'
    rest_body={'request_id':'rescue-rest','hit_dice':{hero.id:1,**({} if multiplayer else {ally.id:1})}}
    rest=await client.post(rest_url,headers=headers,json=rest_body)
    assert rest.status_code==200,rest.text
    if multiplayer:
        assert rest.json()['status']=='awaiting_consent'
        await db_session.refresh(session)
        before=read_gameplay_state(session).world.clock.elapsed_minutes
        denied=await client.post(rest_url,headers=headers,json={'proposal_id':'rescue-rest','hit_dice':{ally.id:1}})
        assert denied.status_code==403,denied.text
        rest=await client.post(rest_url,headers=guest_headers,json={'proposal_id':'rescue-rest','hit_dice':{ally.id:1}})
        assert rest.status_code==200 and rest.json()['world_time_minutes']==before+60,rest.text
    assert rest.json()['status']=='completed'
    replay=await client.post(rest_url,headers=headers,json={'request_id':'rescue-rest'})
    assert replay.json()==rest.json()
    await db_session.refresh(ally);await db_session.refresh(hero);await db_session.refresh(session)
    assert ally.hp_current>0 and 'unconscious' not in ally.conditions and not hero.class_resources.get('rescue_target')
    dm.return_value={'success':True,'result':json.dumps({'narrative':'伙伴已经安全撤离，在休息后醒了过来。',
        'needs_check':{'required':False},'state_delta':{'world_changes':{'facts':[{'id':'ally-safe','subject_id':ally.id,'text':'伙伴已经安全撤离。'}]}}})}
    report=await client.post('/game/action',headers=headers,json={'session_id':session.id,'action_text':'确认伙伴的状况。','idempotency_key':'rescue-aftermath'})
    assert report.status_code==200,report.text
    level={'request_id':'rescue-level','expected_level':1,'use_average_hp':True}
    upgraded=await client.post(f'/characters/{hero.id}/level-up',headers=headers,json=level)
    assert upgraded.status_code==200,upgraded.text
    assert (await client.post(f'/characters/{hero.id}/level-up',headers=headers,json=level)).json()==upgraded.json()
    await db_session.refresh(hero);await db_session.refresh(session)
    assert hero.level==2 and len(read_gameplay_state(session).progression.awards)==1


async def test_same_cell_move_receipt_revision_matches_snapshot_and_broadcast(client,db_session,rescue_battle,sample_user,monkeypatch):
    from unittest.mock import AsyncMock
    session,hero,ally,combat,headers,command=rescue_battle
    session.is_multiplayer=True;session.host_user_id=sample_user.id
    db_session.add(SessionMember(session_id=session.id,user_id=sample_user.id,character_id=hero.id,role='host'))
    await db_session.commit()
    broadcast=AsyncMock()
    monkeypatch.setattr('api.combat._shared.broadcast_to_session',broadcast)
    body={**command,'to_x':5,'to_y':5}
    url=f'/game/combat/{session.id}/move'
    first=await client.post(url,headers=headers,json=body)
    assert first.status_code==200,first.text
    result=first.json()
    await db_session.refresh(session)
    assert result['combat_revision']==session.combat_revision
    assert result['combat']['combat_revision']==session.combat_revision
    assert result['movement_used']==0 and result['movement_cost']==0
    assert (await client.post(url,headers=headers,json=body)).json()==result
    assert broadcast.await_count==1
    assert broadcast.call_args.args[1]['combat_revision']==session.combat_revision
