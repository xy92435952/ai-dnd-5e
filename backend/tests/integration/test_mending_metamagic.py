"""Paid long-casting options through public HTTP, current state and original replay."""
from copy import deepcopy
from uuid import uuid4
import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_long_casting_player import player_cast, view, body, post, start  # noqa: F401
from tests.integration.test_mending_executor import world_tick, broken
from tests.integration.test_mending_targets import world_target, scene
from tests.integration.test_exploration_counterspell import pair  # noqa: F401
from tests.integration.test_mending_fragments import fragments  # noqa: F401
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark=pytest.mark.integration

def sorcerer(c, points=1):
    c.char_class='Sorcerer';c.level=3
    c.class_resources={**(c.class_resources or {}),'sorcery_points':points,'metamagic_known':['distant','subtle']}

async def cast(client,s,c,h,option,target=None):
    state=await view(client,s,c,h,'?metamagic='+option)
    req=body(c,state,spell_name='Mending',target=target or {'item_id':'key-1','break_id':'split'},metamagic=option)
    return req,await post(client,s,h,'start',req)

async def finish(client,s,c,h,first,rounds=9):
    result=first
    for _ in range(rounds):
        result=await post(client,s,h,'continue',body(c,await view(client,s,c,h),casting_id=first['casting_id']))
    return result

@pytest.mark.parametrize('kind',['object','npc'])
async def test_distant_completes_at_thirty_feet_pays_once_and_keeps_current_state_on_replay(client,db_session,player_cast,kind):
    s,c,h=player_cast;target=world_target(s,c,kind);scene(s,c,{'physical-1':{'x':11,'y':5}});sorcerer(c)
    await db_session.commit()
    before=await view(client,s,c,h);assert not before['targets']
    ranged=await view(client,s,c,h,'?metamagic=distant');assert ranged['targets'] and not ranged['start_disabled_reason']
    req,first=await cast(client,s,c,h,'distant',target)
    await db_session.refresh(c);assert c.class_resources['sorcery_points']==0
    assert (await view(client,s,c,h))['casting']['sorcery_points_paid']==1
    assert (await finish(client,s,c,h,first))['phase']=='completed'
    for row in (s,c): await db_session.refresh(row)
    world=read_gameplay_state(s).world.entities['physical-1']
    assert world.physical_damage.breaks[0].repaired and world.state['hp_current']==3
    snapshot=deepcopy((s.game_state,c.class_resources,c.equipment,c.spell_slots))
    assert (await post(client,s,h,'start',req))['phase']=='completed'
    for row in (s,c): await db_session.refresh(row)
    assert (s.game_state,c.class_resources,c.equipment,c.spell_slots)==snapshot and world_tick(s)==10

@pytest.mark.parametrize('change',['range','height','wall','corner'])
async def test_distant_rejects_out_of_range_and_total_cover_before_payment(client,db_session,player_cast,change):
    s,c,h=player_cast;target=world_target(s,c);sorcerer(c)
    scene(s,c,{'physical-1':{'x':12 if change=='range' else 11,'y':5,'z':35 if change=='height' else 0}})
    state=read_gameplay_state(s)
    if change=='wall': state.world.physical_scene.grid_data={'8_5':'wall'}
    if change=='corner':
        state.world.physical_scene.positions['physical-1'].x=11;state.world.physical_scene.positions['physical-1'].y=11
        state.world.physical_scene.grid_data={'6_5':'wall','5_6':'wall'}
    write_gameplay_state(s,state);await db_session.commit()
    initial=await view(client,s,c,h,'?metamagic=distant');assert not initial['targets']
    response=await client.post(f'/game/sessions/{s.id}/casting/start',headers=h,
        json=body(c,initial,spell_name='Mending',target=target,metamagic='distant'))
    assert response.status_code==409,response.text
    for row in (s,c): await db_session.refresh(row)
    assert c.class_resources['sorcery_points']==1 and world_tick(s)==0 and not c.concentration

@pytest.mark.parametrize('option',['distant','subtle'])
@pytest.mark.parametrize('failure',['unlearned','points','wrong_class','stale_clock'])
async def test_illegal_metamagic_start_keeps_every_resource(client,db_session,player_cast,option,failure):
    s,c,h=player_cast;sorcerer(c)
    if failure=='unlearned':c.class_resources={**c.class_resources,'metamagic_known':['quickened','extended']}
    if failure=='points':c.class_resources={**c.class_resources,'sorcery_points':0}
    if failure=='wrong_class':c.char_class='Wizard'
    await db_session.commit();state=await view(client,s,c,h,'?metamagic='+option)
    req=body(c,state,spell_name='Mending',target={'item_id':'key-1','break_id':'split'},metamagic=option)
    if failure=='stale_clock':req['expected_world_tick']=999
    snapshot=deepcopy((s.game_state,c.class_resources,c.equipment,c.spell_slots,c.concentration))
    response=await client.post(f'/game/sessions/{s.id}/casting/start',headers=h,json=req)
    assert response.status_code in (400,409),response.text
    for row in (s,c):await db_session.refresh(row)
    assert (s.game_state,c.class_resources,c.equipment,c.spell_slots,c.concentration)==snapshot

@pytest.mark.parametrize('condition',['silenced','gagged'])
async def test_subtle_removes_verbal_and_somatic_and_completes_with_material(client,db_session,player_cast,condition):
    s,c,h=player_cast;sorcerer(c);c.conditions=[condition];await db_session.commit()
    assert (await view(client,s,c,h))['start_disabled_reason']
    assert not (await view(client,s,c,h,'?metamagic=subtle'))['start_disabled_reason']
    req,first=await cast(client,s,c,h,'subtle')
    assert (await finish(client,s,c,h,first))['phase']=='completed'
    for row in (s,c):await db_session.refresh(row)
    assert broken(c)[0]['repaired'] and c.class_resources['sorcery_points']==0 and world_tick(s)==10
    assert c.equipment['gear'][0]['quantity']==2
    changed=await client.post(f'/game/sessions/{s.id}/casting/start',headers=h,json={**req,'metamagic':'distant'})
    assert changed.status_code==409

@pytest.mark.parametrize('failure',['missing','occupied','lost_material','lost_learning'])
async def test_subtle_keeps_material_requirements_and_revalidates_each_step(client,db_session,player_cast,failure):
    s,c,h=player_cast;sorcerer(c);c.conditions=['silenced']
    if failure=='missing':c.equipment={**c.equipment,'gear':c.equipment['gear'][1:]}
    if failure=='occupied':c.equipment={**c.equipment,'weapons':[{'name':'Mace','equipped':True}], 'shield':{'name':'Shield','equipped':True}}
    await db_session.commit()
    if failure in ('missing','occupied'):
        state=await view(client,s,c,h,'?metamagic=subtle');assert state['start_disabled_reason']
        result=await client.post(f'/game/sessions/{s.id}/casting/start',headers=h,
            json=body(c,state,spell_name='Mending',target={'item_id':'key-1','break_id':'split'},metamagic='subtle'))
        assert result.status_code==400,result.text
        await db_session.refresh(c);assert c.class_resources['sorcery_points']==1
        return
    req,first=await cast(client,s,c,h,'subtle');await db_session.refresh(c)
    if failure=='lost_material':c.equipment={**c.equipment,'gear':c.equipment['gear'][1:]}
    else:c.class_resources={**c.class_resources,'metamagic_known':['quickened','extended']}
    await db_session.commit()
    result=await finish(client,s,c,h,first,rounds=1);assert result['phase']=='interrupted'
    for row in (s,c):await db_session.refresh(row)
    assert world_tick(s)==1 and c.class_resources['sorcery_points']==0 and not c.concentration
    assert (await post(client,s,h,'start',req))['phase']=='interrupted'

@pytest.mark.parametrize('fault',['before','after'])
async def test_metamagic_cost_first_action_and_original_receipt_are_one_commit(client,db_session,player_cast,monkeypatch,fault):
    s,c,h=player_cast;sorcerer(c);await db_session.commit()
    state=await view(client,s,c,h,'?metamagic=subtle')
    req=body(c,state,spell_name='Mending',target={'item_id':'key-1','break_id':'split'},metamagic='subtle')
    original=AsyncSession.commit;fired=False
    async def commit(db):
        nonlocal fired
        if not fired:
            fired=True
            if fault=='after':await original(db)
            raise HTTPException(503,'test commit fault')
        await original(db)
    monkeypatch.setattr(AsyncSession,'commit',commit)
    result=await client.post(f'/game/sessions/{s.id}/casting/start',headers=h,json=req)
    assert result.status_code==503,result.text
    monkeypatch.setattr(AsyncSession,'commit',original)
    for row in (s,c):await db_session.refresh(row)
    assert world_tick(s)==(1 if fault=='after' else 0)
    assert c.class_resources['sorcery_points']==(0 if fault=='after' else 1)
    first=await post(client,s,h,'start',req)
    assert first['credited_rounds']==1
    assert (await finish(client,s,c,h,first))['phase']=='completed'
    await db_session.refresh(c);assert c.class_resources['sorcery_points']==0

async def test_subtle_material_spell_still_offers_counterspell(client,db_session,pair):
    s,c,peer,h=pair;sorcerer(c);c.conditions=['gagged'];await db_session.commit()
    _,first=await cast(client,s,c,h,'subtle')
    assert first['awaiting_reaction'] and (await view(client,s,peer,h))['reaction']
    await db_session.refresh(c);assert c.class_resources['sorcery_points']==0

async def test_old_start_without_optional_metamagic_can_replay_as_explicit_null(client,db_session,player_cast):
    s,c,h=player_cast;req,first=await start(client,s,c,h)
    assert (await post(client,s,h,'start',{**req,'metamagic':None}))==first

@pytest.mark.parametrize('too_far',[False,True])
async def test_distant_applies_to_real_required_fragments_and_final_join(client,db_session,fragments,too_far):
    (s,c,h),target=fragments;sorcerer(c)
    state=read_gameplay_state(s)
    state.world.physical_scene.positions['physical-1'].x=11
    state.world.physical_scene.positions['fragment-1'].x=12 if too_far else 11
    write_gameplay_state(s,state);await db_session.commit()
    preview=await view(client,s,c,h,'?metamagic=distant')
    if too_far:
        assert all(item['target']['break_id']!='split' for item in preview['targets'])
        response=await client.post(f'/game/sessions/{s.id}/casting/start',headers=h,
            json=body(c,preview,spell_name='Mending',target=target,metamagic='distant'))
        assert response.status_code==409
        await db_session.refresh(c);assert c.class_resources['sorcery_points']==1
        return
    _,first=await cast(client,s,c,h,'distant',target)
    assert (await finish(client,s,c,h,first))['phase']=='completed'
    await db_session.refresh(s)
    world=read_gameplay_state(s).world
    assert world.entities['fragment-1'].physical_part.joined
    assert world.entities['physical-1'].physical_damage.breaks[0].repaired
    assert 'fragment-1' not in world.physical_scene.positions

async def test_final_distant_range_is_rechecked_and_paid_point_is_not_refunded(client,db_session,player_cast):
    s,c,h=player_cast;target=world_target(s,c);sorcerer(c)
    scene(s,c,{'physical-1':{'x':11,'y':5}});await db_session.commit()
    req,first=await cast(client,s,c,h,'distant',target)
    await finish(client,s,c,h,first,rounds=8)
    await db_session.refresh(s);state=read_gameplay_state(s)
    state.world.physical_scene.positions['physical-1'].x=12
    write_gameplay_state(s,state);await db_session.commit()
    assert (await finish(client,s,c,h,first,rounds=1))['phase']=='interrupted'
    for row in (s,c):await db_session.refresh(row)
    assert not read_gameplay_state(s).world.entities['physical-1'].physical_damage.breaks[0].repaired
    assert c.class_resources['sorcery_points']==0
    assert (await post(client,s,h,'start',req))['phase']=='interrupted'

@pytest.mark.parametrize('option',['distant','subtle'])
async def test_ai_continues_saved_metamagic_for_real_rounds_without_a_second_payment(client,db_session,fighter_battle,monkeypatch,option):
    from tests.integration.test_mending_executor import equip
    from tests.integration.test_ai_long_casting import mock_enemy_turn, ai
    from tests.integration.test_long_casting_handoff import control, reload
    from services.long_casting_clock_service import enter_combat_clock
    s,c,b,h=fighter_battle;equip(c);sorcerer(c)
    if option=='subtle':c.conditions=['gagged']
    enter_combat_clock(s,b);await db_session.commit()
    decision=mock_enemy_turn(monkeypatch,c.id)
    req,first=await cast(client,s,c,h,option)
    await control(client,s,c,h)
    for round_number in range(1,11):
        request,result=await ai(client,db_session,s,b,h)
        assert result['spell_result']['credited_rounds']==round_number
        _,replayed=await ai(client,db_session,s,b,h,request);assert replayed==result
        await ai(client,db_session,s,b,h)
    await reload(db_session,s,c,b)
    assert broken(c)[0]['repaired'] and c.class_resources['sorcery_points']==0 and decision.await_count==10
    await control(client,s,c,h,'human')
    assert (await post(client,s,h,'start',req))['phase']=='completed'

async def test_formal_leave_claim_preserves_option_and_checks_permission_before_replay(client,db_session,fighter_battle,sample_user):
    from tests.integration.test_long_casting_handoff import multiplayer
    s,c,b,h,host,hh=await multiplayer(db_session,fighter_battle,sample_user)
    sorcerer(c)
    s.game_state={**s.game_state,'enemies':[{**enemy,'class_resources':{'counterspell_policy':'never'}} for enemy in s.game_state['enemies']]}
    await db_session.commit()
    req,first=await cast(client,s,c,h,'distant')
    url=f'/game/sessions/{s.id}/casting/start'
    assert (await client.post(url,headers=hh,json=req)).status_code==403
    response=await client.post(f'/game/rooms/{s.id}/leave',headers=h);assert response.status_code==200,response.text
    assert (await client.post(url,headers=h,json=req)).status_code==403
    response=await client.post(f'/game/rooms/{s.id}/claim-character',headers=hh,json={'character_id':c.id})
    assert response.status_code==200,response.text
    recovered=await post(client,s,hh,'start',req)
    assert recovered['casting_id']==first['casting_id'] and recovered['credited_rounds']==1
    assert (await view(client,s,c,hh))['casting']['metamagic']=='distant'
    await db_session.refresh(c);assert c.class_resources['sorcery_points']==0

async def test_subtle_is_countered_in_combat_and_keeps_first_action_cost(client,db_session,fighter_battle):
    from tests.integration.test_long_casting_counterspell import setup
    s,c,b,h=await setup(db_session,fighter_battle,defend=False);sorcerer(c);c.conditions=['gagged']
    await db_session.commit()
    req,result=await cast(client,s,c,h,'subtle')
    assert result['phase']=='interrupted'
    for row in (s,c):await db_session.refresh(row)
    assert c.class_resources['sorcery_points']==0 and s.game_state['enemies'][0]['spell_slots']['3rd']==1
    assert (await post(client,s,h,'start',req))['phase']=='interrupted'
