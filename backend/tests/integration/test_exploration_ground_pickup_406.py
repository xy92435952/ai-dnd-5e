"""Ground belongings remain physical across cast, approach, pickup and replay."""
from copy import deepcopy

import pytest

from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from tests.integration.test_exploration_approach import intent, post, view
from tests.integration.test_sleep_equipment import sleep_targets, spell_battle  # noqa: F401
from tests.integration.test_exploration_sleep_aim_405 import (
    cast, cast_body, player_cast, sleep_aim_scene,  # noqa: F401
)

pytestmark = pytest.mark.integration


@pytest.fixture
async def dropped_sentry_item(client, db_session, sleep_aim_scene, combat_server_dice):
    session, caster, _, headers = sleep_aim_scene
    raw = deepcopy(session.game_state['enemies'])
    raw[0]['equipment'] = {'weapons':[{'name':'Dagger', 'equipped':True, 'instance_id':'real-dagger',
        'physical_damage':{'breaks':[]}}]}
    session.game_state = {**session.game_state, 'enemies':raw}
    state = read_gameplay_state(session)
    state.world.physical_scene.positions[caster.id].x = 22
    state.world.physical_scene.positions[caster.id].y = 2
    write_gameplay_state(session,state)
    await db_session.commit()
    combat_server_dice(damage=[2])
    original = await cast_body(client,sleep_aim_scene,level=2)
    casted = await cast(client,sleep_aim_scene,original)
    await db_session.refresh(session)
    entry, = session.game_state['ground_items']
    assert entry['item']['instance_id']=='real-dagger'
    return (session,caster,headers), entry, original, casted


async def test_real_sleep_drop_can_be_approached_and_picked_up_once(client, db_session, dropped_sentry_item):
    setup, entry, _, _ = dropped_sentry_item
    session,caster,_ = setup
    track = {'kind':'ground', 'id':entry['id']}
    first = await view(client,setup)
    target, = [row for row in first['targets'] if row['target'] == track]
    assert target['name']=='Dagger' and not target['within_touch']
    assert 'real-dagger' not in str(first) and 'gallery-guard' not in str(target)
    command = {**await intent(client,setup), 'target':track, 'operation':'collect_ground'}
    await post(client,setup,command,409)
    assert world_tick(session)==1
    moved = await post(client,setup,{**await intent(client,setup),'target':track})
    assert moved['status']=='moved' and moved['reached'] and moved['elapsed_seconds']==6
    assert moved['distance_feet']>0
    command = {**await intent(client,setup), 'target':track, 'operation':'collect_ground'}
    completed = await post(client,setup,command)
    assert completed['status']=='collected' and completed['elapsed_seconds']==6
    assert await post(client,setup,command)==completed
    await post(client,setup,{**await intent(client,setup), 'target':track, 'operation':'collect_ground'},409)
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert world_tick(session)==3
    claimant, = caster.equipment['weapons']
    assert claimant['instance_id']=='real-dagger' and claimant['equipped'] and claimant['quantity']==1
    assert claimant['physical_damage']=={'breaks':[]}
    assert session.game_state['ground_items'][0]['status']=='picked_up'
    assert session.game_state['ground_items'][0]['recovered_by_character_id']==caster.id
    assert not session.game_state['enemies'][0]['equipment']['weapons']
    assert not any(row['target']==track for row in (await view(client,setup))['targets'])


@pytest.mark.parametrize('reason',['plane','scene','far_above','hands','duplicate','other_inventory'])
async def test_stale_inaccessible_or_duplicate_ground_item_costs_nothing(
        client, db_session, dropped_sentry_item, reason):
    setup, old_entry, _, _ = dropped_sentry_item
    session,caster,_ = setup
    entries = deepcopy(session.game_state['ground_items'])
    entry, = entries
    state = read_gameplay_state(session)
    start = state.world.physical_scene.positions[caster.id]
    start.x,start.y = 23,4
    if reason=='plane':
        entry['plane']='ethereal'
    if reason=='scene':
        entry['scene']='Another gallery'
    if reason=='far_above':
        entry['position']['z']=6
    if reason=='hands':
        caster.equipment={'weapons':[{'name':'Rapier','equipped':True,'instance_id':'occupied-rapier'}],
            'shield':{'name':'Shield','equipped':True}}
    if reason=='duplicate':
        entries.append({**deepcopy(entry),'id':'another-drop'})
    if reason=='other_inventory':
        from models import Character
        ally = await db_session.get(Character,session.game_state['companion_ids'][0])
        ally.equipment={'weapons':[deepcopy(entry['item'])]}
    write_gameplay_state(session,state)
    session.game_state={**session.game_state,'ground_items':entries}
    await db_session.commit()
    command={**await intent(client,setup),'target':{'kind':'ground','id':old_entry['id']},'operation':'collect_ground'}
    await post(client,setup,command,409)
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert world_tick(session)==1 and session.game_state['ground_items']==entries
    assert not any(row.get('instance_id')=='real-dagger' for row in (caster.equipment or {}).get('weapons',[]))



@pytest.mark.parametrize('same_scene', [True, False])
async def test_battle_drop_releases_only_with_confirmed_exit_layout(
        client, db_session, sleep_targets, combat_server_dice, monkeypatch, same_scene):
    from unittest.mock import AsyncMock
    from uuid import uuid4
    from schemas.gameplay import WorldEntity
    from services.long_casting_clock_service import enter_combat_clock
    from tests.integration.test_slow_ai_spell_delay import post as combat_post

    session,caster,combat,headers,body,_ = sleep_targets
    raw=deepcopy(session.game_state['enemies'])
    session.game_state={**session.game_state,'location_graph':{'current_location_id':'room'},'enemies':raw}
    state=read_gameplay_state(session)
    for actor,identity in zip(raw,['sentry','skeleton']):
        actor['source_monster_id']=identity
        state.world.entities[identity]=WorldEntity(id=identity,kind='npc',name=actor['name'],
            location_id='room',state={'hostile':False})
    write_gameplay_state(session,state)
    enter_combat_clock(session,combat)
    await db_session.commit()
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action',AsyncMock(return_value=None))
    combat_server_dice(damage=[2])
    url=f'/game/combat/{session.id}'
    await combat_post(client,url,headers,'spell',{**body,'spell_name':'Sleep','aoe_center':'6_5'})
    await db_session.refresh(session)
    entry=next(row for row in session.game_state['ground_items'] if row['item']['name']=='Dagger')
    assert 'scene' not in entry and entry['combat_id']==combat.id
    if not same_scene:
        session.current_scene='Unrelated room'
        await db_session.commit()
    end={'combat_id':combat.id,'request_id':str(uuid4())}
    terminal=await combat_post(client,url,headers,'end',end)
    assert await combat_post(client,url,headers,'end',end)==terminal
    await db_session.refresh(session)
    setup=(session,caster,headers)
    target={'kind':'ground','id':entry['id']}
    shown=[row for row in (await view(client,setup))['targets'] if row['target']==target]
    operation={**await intent(client,setup),'target':target,'operation':'collect_ground'}
    if same_scene:
        assert len(shown)==1 and shown[0]['within_touch']
        assert (await post(client,setup,operation))['status']=='collected'
        await db_session.refresh(caster)
        assert caster.equipment['weapons'][0]['instance_id']=='sleep-bound'
    else:
        assert not shown
        await post(client,setup,operation,409)


@pytest.mark.parametrize('variant',['departure','before_commit','after_commit'])
async def test_ground_pickup_scene_and_commit_boundaries(
        client,db_session,dropped_sentry_item,monkeypatch,variant):
    from fastapi import HTTPException
    from schemas.gameplay import WorldEntity, WorldEvent, WorldPatch
    from services import state_revision_service

    setup,entry,_,_=dropped_sentry_item
    session,caster,_=setup
    state=read_gameplay_state(session)
    point=state.world.physical_scene.positions[caster.id]
    point.x,point.y=23,4
    if variant=='departure':
        state.world.events['departure']=WorldEvent(id='departure',due_minute=0,description='Guard leaves.',
            effects=WorldPatch(entities=[WorldEntity(id='guard',kind='npc',name='Seen sentry',location_id='elsewhere')]))
    write_gameplay_state(session,state)
    await db_session.commit()
    command={**await intent(client,setup),'target':{'kind':'ground','id':entry['id']},'operation':'collect_ground'}
    if variant!='departure':
        commit=state_revision_service.commit_revisioned
        failed=False

        async def uncertain(db,current,**changes):
            nonlocal failed
            if not failed:
                failed=True
                if variant=='after_commit':
                    await commit(db,current,**changes)
                raise HTTPException(503,'Injected commit uncertainty')
            return await commit(db,current,**changes)
        monkeypatch.setattr(state_revision_service,'commit_revisioned',uncertain)
        await post(client,setup,command,503)
        await db_session.refresh(session)
        assert world_tick(session)==1+int(variant=='after_commit')
    outcome=await post(client,setup,command)
    assert await post(client,setup,command)==outcome
    await db_session.refresh(caster)
    await db_session.refresh(session)
    if variant=='departure':
        assert outcome['status']=='interrupted' and outcome['elapsed_seconds']==0
        assert world_tick(session)==1 and session.game_state['ground_items']==[entry]
    else:
        assert outcome['status']=='collected'
        assert world_tick(session)==2 and len(caster.equipment['weapons'])==1
        assert session.game_state['ground_items'][0]['status']=='picked_up'
