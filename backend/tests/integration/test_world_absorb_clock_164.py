"""Real world commands consume a newly cast Absorb's saved lifetime."""
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import Module,CombatState
from services.dnd_rules import calc_derived
from services.long_casting_clock_service import world_tick
from services.combat_absorb_elements_service import eligible_absorb_rider
from services.location_graph_service import build_location_graph_from_module
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa:F401
from tests.integration.test_world_banishment_returns import prepare,command
from tests.integration.test_world_banishment_absorb_164 import public_only
from tests.integration.test_long_casting_player import start as start_mending
from tests.integration.test_mending_executor import equip

pytestmark=pytest.mark.integration


async def cast_world_absorb(client,db,battle,monkeypatch):
    from services import dnd_dice
    session,hero,_,headers=battle
    _,_,identity=await prepare(db,battle,saving=True)
    hero.char_class,hero.subclass,hero.level='Wizard',None,5
    hero.ability_scores={**hero.ability_scores,'int':16,'dex':20}
    hero.derived={**calc_derived('Wizard',5,hero.ability_scores),'hp_max':100}
    hero.hp_current=100
    hero.known_spells=hero.prepared_spells=['Absorb Elements']
    hero.class_resources={k:v for k,v in hero.class_resources.items() if k!='indomitable_remaining'}
    hero.spell_slots={'1st':2,'3rd':1}
    supplies=SimpleNamespace(ability_scores=hero.ability_scores)
    equip(supplies)
    hero.cantrips=supplies.cantrips; hero.equipment=supplies.equipment
    module=await db.get(Module,session.module_id)
    module.parsed_content={'setting':'Courtyard','scenes':[{'id':'court','title':'Courtyard','description':'Flat court'}],
        'monsters':[{'id':'guard','name':'Guard','hp':100,'ac':10,
        'ability_scores':{'str':10,'dex':1,'con':10,'int':10,'wis':10,'cha':10}}]}
    # Keep original return scope intact until the real return is completed.
    await db.commit()
    rolls=[]
    def die(low,high):
        assert low==1 and high in (6,20),(low,high)
        value=6 if high==6 else 1
        rolls.append((high,value)); return value
    monkeypatch.setattr(dnd_dice.random,'randint',die)
    url=f'/game/sessions/{session.id}'
    first=await client.post(url+'/banishment-returns',headers=headers,json=command(hero,identity))
    assert first.status_code==200,first.text
    assert first.json()['status']=='awaiting_choice',first.text
    view=await client.get(url,headers=headers)
    assert view.status_code==200,view.text
    prompt=view.json()['game_state']['pending_exploration_reaction']
    assert prompt['type']=='absorb_elements'
    req={'prompt_id':prompt['id'],'character_id':hero.id,'reaction_type':'absorb_elements','spell_slot_level':3}
    paid=await client.post(url+'/exploration-reaction',headers=headers,json=req)
    assert paid.status_code==200,paid.text
    for row in (session,hero): await db.refresh(row)
    assert 'fire_resistance' in hero.conditions and world_tick(session)==0
    assert hero.class_resources['absorb_elements']['damage_dice']=='3d6'
    assert not session.combat_active
    return session,hero,headers,rolls,req,paid.json()


async def test_real_six_second_activity_expires_only_saved_world_absorb(client,db_session,fighter_battle,monkeypatch):
    session,hero,headers,rolls,req,paid=await cast_world_absorb(client,db_session,fighter_battle,monkeypatch)
    url=f'/game/sessions/{session.id}'
    saved=deepcopy((hero.class_resources,hero.spell_slots,hero.hp_current,session.game_state))
    for _ in range(2):
        view=await client.get(url,headers=headers)
        assert view.status_code==200; public_only(view.json())
    await db_session.refresh(hero); await db_session.refresh(session)
    assert (hero.class_resources,hero.spell_slots,hero.hp_current,session.game_state)==saved
    before_rolls=list(rolls)
    request,started=await start_mending(client,session,hero,headers)
    assert started['credited_rounds']==1
    await db_session.refresh(hero); await db_session.refresh(session)
    assert world_tick(session)==1 and 'fire_resistance' not in hero.conditions
    assert 'absorb_elements' not in hero.class_resources and hero.spell_slots==saved[1]
    again=await client.post(url+'/casting/start',headers=headers,json=request)
    assert again.status_code==200 and again.json()==started
    old=await client.post(url+'/exploration-reaction',headers=headers,json=req)
    assert old.status_code==200 and old.json()==paid
    await db_session.refresh(hero)
    assert 'absorb_elements' not in hero.class_resources and rolls==before_rolls


async def test_real_same_tick_encounter_binds_first_own_turn_without_refreshing_deadline(client,db_session,fighter_battle,monkeypatch):
    from services.langgraph_client import langgraph_client
    from services.combat_death_save_service import turn_token
    session,hero,headers,rolls,req,paid=await cast_world_absorb(client,db_session,fighter_battle,monkeypatch)
    original=deepcopy(hero.class_resources['absorb_elements'])
    module=await db_session.get(Module,session.module_id)
    session.current_scene='Courtyard'
    session.game_state={**session.game_state,'location_graph':build_location_graph_from_module(module.parsed_content),'current_plane':'material'}
    await db_session.commit()
    monkeypatch.setattr(langgraph_client,'call_dm_agent',AsyncMock(return_value={'success':True,'result':json.dumps({
        'action_type':'exploration','narrative':'A guard enters the courtyard.','player_choices':[],
        'companion_reactions':'','needs_check':{'required':False},'state_delta':{'combat_trigger':True,
        'initial_enemies':[{'monster_id':'guard'}],'time_cost_minutes':0}})}))
    body={'session_id':session.id,'character_id':hero.id,'action_text':'Watch the guard arrive.','idempotency_key':str(uuid4())}
    entered=await client.post('/game/action',headers=headers,json=body)
    assert entered.status_code==200 and entered.json().get('combat_triggered'),entered.text
    for row in (session,hero): await db_session.refresh(row)
    combat=await db_session.scalar(select(CombatState).where(CombatState.session_id==session.id))
    assert combat.turn_order[combat.current_turn_index]['character_id']==hero.id
    assert world_tick(session)==0 and 'fire_resistance' not in hero.conditions
    rider=eligible_absorb_rider(hero,combat)
    assert rider and rider['cast_id']==original['cast_id'] and rider['damage_dice']=='3d6'
    assert rider['_world_absorb_origin']==original['_world_absorb_origin']
    frozen=deepcopy((hero.class_resources,hero.spell_slots,hero.hp_current,combat.turn_states))
    count=len(rolls)
    replay=await client.post('/game/action',headers=headers,json=body)
    assert replay.status_code==200 and replay.json()==entered.json(),replay.text
    view=await client.get(f'/game/combat/{session.id}',headers=headers)
    assert view.status_code==200; public_only(view.json())
    for row in (hero,combat): await db_session.refresh(row)
    assert (hero.class_resources,hero.spell_slots,hero.hp_current,combat.turn_states)==frozen
    assert len(rolls)==count
    ended=await client.post(f'/game/combat/{session.id}/end-turn',headers=headers,json={
        'combat_id':combat.id,'expected_turn_token':turn_token(combat),'request_id':str(uuid4())})
    assert ended.status_code==200,ended.text
    await db_session.refresh(hero)
    assert 'absorb_elements' not in hero.class_resources
