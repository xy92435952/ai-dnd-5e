"""A paid directional search discovers touch, never hidden save-state data."""
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models import Character, GameLog
from schemas.physical_damage import TouchPosition
from services.gameplay_domain import read_gameplay_state, write_gameplay_state, public_gameplay_state
from services.long_casting_clock_service import world_tick, enter_combat_clock
from tests.integration.test_long_casting_player import player_cast, view, body, post  # noqa: F401
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_mending_perception import arrange
from tests.integration.test_mending_precontact import start_and_finish
from tests.integration.test_mending_contact_walk import walking_scene, contacts
from tests.integration.test_exploration_approach import intent, post as approach
from tests.integration.test_mending_fragments import fragments  # noqa: F401

pytestmark = pytest.mark.integration


async def search(client, setup, direction='east'):
    s, c, h = setup
    req = body(c, await view(client, s, c, h), direction=direction)
    return req, await post(client, s, h, 'search', req)


@pytest.mark.parametrize('holder', ['world', 'peer', 'ground'])
@pytest.mark.parametrize('obscurity', ['blinded', 'darkness', 'invisible'])
async def test_search_discovers_physical_objects_then_repairs_blind_with_one_cost(client, db_session, player_cast, holder, obscurity):
    s, c, h = player_cast
    target = await arrange(db_session, s, c, holder)
    state = read_gameplay_state(s)
    if obscurity == 'blinded': c.conditions = ['blinded']
    if obscurity == 'darkness': state.world.physical_scene.grid_data = {'6_5': 'darkness'}
    if obscurity == 'invisible':
        if holder == 'world': state.world.entities['physical-1'].state['invisible'] = True
        elif holder == 'peer':
            peer = await db_session.scalar(select(Character).where(Character.session_id == s.id, Character.id != c.id))
            peer.conditions = ['invisible']
        else:
            ground = deepcopy(s.game_state['ground_items']); ground[0]['item']['invisible'] = True
            s.game_state = {**s.game_state, 'ground_items': ground}
    write_gameplay_state(s, state)
    await db_session.commit()
    before = deepcopy((s.game_state, c.equipment, c.spell_slots))
    assert not (await view(client, s, c, h))['targets']
    await db_session.refresh(s)
    assert s.game_state == before[0] and world_tick(s) == 0
    req, result = await search(client, player_cast)
    assert result['status'] == 'found' and len(result['found_objects']) == 1 and result['elapsed_seconds'] == 6
    assert await post(client, s, h, 'search', req) == result
    for entity in (s, c): await db_session.refresh(entity)
    assert world_tick(s) == 1 and (c.equipment, c.spell_slots) == before[1:]
    private = read_gameplay_state(s).adjudication.mending_contacts[c.id]
    assert private.purpose == 'search' and private.target is None and len(private.contacts) == 1
    assert 'mending_contacts' not in str(public_gameplay_state(s, viewer_character_id=c.id))
    async with AsyncSession(db_session.bind, expire_on_commit=False) as cold:
        saved = await cold.get(type(s), s.id)
        assert read_gameplay_state(saved).adjudication.mending_contacts[c.id] == private
    fresh = await view(client, s, c, h)
    assert next(row for row in fresh['targets'] if row['target'] == target)['touch_prepared']
    assert (await start_and_finish(client, player_cast, target))['phase'] == 'completed'
    await db_session.refresh(s)
    assert world_tick(s) == 11
    # Search knows the physical object, independently of one repaired break.
    retained = deepcopy(s.game_state)
    assert (await post(client, s, h, 'search', req))['found_objects'] == result['found_objects']
    await db_session.refresh(s)
    assert s.game_state == retained
    state = read_gameplay_state(s)
    state.world.physical_scene.positions[c.id].x = 4
    write_gameplay_state(s, state)
    await db_session.commit()
    await post(client, s, h, 'search', req)
    await db_session.refresh(s)
    assert not read_gameplay_state(s).adjudication.mending_contacts


@pytest.mark.parametrize('concealed', ['private', 'hidden', 'inaccessible', 'wall', 'out_of_reach', 'hidden_holder', 'packed'])
async def test_search_never_discloses_secret_or_unreachable_names(client, db_session, player_cast, concealed):
    s, c, h = player_cast
    target = await arrange(db_session, s, c, 'peer' if concealed in {'hidden_holder','packed'} else 'world')
    state = read_gameplay_state(s)
    if concealed in {'hidden_holder','packed'}:
        peer = await db_session.scalar(select(Character).where(Character.session_id == s.id, Character.id != c.id))
        peer.equipment = {'gear': [{**peer.equipment['gear'][0], 'name': 'Secret inventory object', 'exposed': concealed != 'packed'}]}
        if concealed == 'hidden_holder': peer.conditions = ['hidden']
    else:
        obj = state.world.entities['physical-1']; obj.name = 'Secret hidden chamber object'
        if concealed == 'private': obj.visibility.scope = 'dm'
        if concealed in {'hidden','inaccessible'}: obj.state[concealed] = True
        if concealed == 'wall': state.world.physical_scene.grid_data = {'6_5':'wall'}
        if concealed == 'out_of_reach': state.world.physical_scene.positions['physical-1'].x = 8
    c.conditions = ['blinded']
    write_gameplay_state(s, state)
    await db_session.commit()
    req, result = await search(client, player_cast)
    assert result['status'] == 'empty' and result['found_objects'] == []
    assert 'Secret' not in str(result) and 'physical-1' not in str(result) and 'key-1' not in str(result)
    assert result['elapsed_seconds'] == 6
    assert await post(client, s, h, 'search', req) == result
    assert not (await view(client, s, c, h))['targets']
    await db_session.refresh(s)
    assert world_tick(s) == 1 and not read_gameplay_state(s).adjudication.mending_contacts


async def test_search_is_one_cell_not_a_repairable_object_radar(client, db_session, player_cast):
    from schemas.gameplay import WorldEntity
    s, c, h = player_cast
    await arrange(db_session, s, c, 'world')
    state = read_gameplay_state(s)
    state.world.entities['physical-1'].physical_damage = None
    state.world.entities['other'] = WorldEntity(id='other',kind='object',name='Other direction',
        location_id=state.world.entities['physical-1'].location_id)
    state.world.physical_scene.positions['other'] = TouchPosition(x=5,y=6)
    state.world.physical_scene.positions['physical-1'].z = 3
    write_gameplay_state(s,state)
    c.conditions = ['blinded']
    await db_session.commit()
    _, result = await search(client, player_cast)
    assert result['found_objects'] == ['Broken statue']
    assert not (await view(client,s,c,h))['targets']
    _, empty = await search(client, player_cast, 'west')
    assert empty['status'] == 'empty'
    await db_session.refresh(s)
    assert world_tick(s)==2 and len(read_gameplay_state(s).adjudication.mending_contacts[c.id].contacts)==1


async def test_searches_can_locate_separate_fragments_without_guessing_relationship(client,db_session,fragments):
    setup,target=fragments
    s,c,h=setup
    c.conditions=['blinded']; await db_session.commit()
    _,first=await search(client,setup,'east')
    assert first['found_objects']==['Broken statue']
    assert target not in [row['target'] for row in (await view(client,s,c,h))['targets']]
    _,second=await search(client,setup,'south')
    assert second['found_objects']==['Matching piece']
    await db_session.refresh(s)
    assert {row.target_key for row in contacts(s,c)}=={'world:physical-1','part:fragment-1'}
    assert target in [row['target'] for row in (await view(client,s,c,h))['targets']]
    assert (await start_and_finish(client,setup,target))['phase']=='completed'
    await db_session.refresh(s)
    assert world_tick(s)==12 and read_gameplay_state(s).world.entities['fragment-1'].physical_part.joined


async def test_formal_control_handoff_keeps_search_private_and_new_controller_can_repair(client,db_session,player_cast,sample_user):
    from datetime import datetime
    from api.auth import create_token
    from models import User,SessionMember
    from services.character_control_service import set_character_control
    s,c,h=player_cast
    target=await arrange(db_session,s,c,'world')
    guest=User(id=str(uuid4()),username='search-guest',password_hash='unused')
    db_session.add(guest); await db_session.flush()
    s.is_multiplayer,s.host_user_id=True,sample_user.id
    host=SessionMember(session_id=s.id,user_id=sample_user.id,character_id=c.id,role='host',last_seen_at=datetime.utcnow())
    seat=SessionMember(session_id=s.id,user_id=guest.id,role='player',last_seen_at=datetime.utcnow())
    db_session.add_all([host,seat]); c.conditions=['blinded']; await db_session.commit()
    req,result=await search(client,player_cast)
    for obj in (s,c): await db_session.refresh(obj)
    set_character_control(s,c,user_id=guest.id); host.character_id,seat.character_id=None,c.id
    await db_session.commit()
    assert (await client.post(f'/game/sessions/{s.id}/casting/search',headers=h,json=req)).status_code==403
    other=(s,c,{'Authorization':f'Bearer {create_token(guest.id,guest.username)}'})
    assert (await post(client,s,other[2],'search',req))['found_objects']==result['found_objects']
    assert (await start_and_finish(client,other,target))['phase']=='completed'


async def test_generic_contact_forgets_only_the_item_actually_sold(client,db_session,player_cast):
    from api.character_inventory_shop import sell_character_item
    s,c,h=player_cast
    target=await arrange(db_session,s,c,'peer')
    peer=await db_session.scalar(select(Character).where(Character.session_id==s.id,Character.id!=c.id))
    state=read_gameplay_state(s)
    from schemas.gameplay import WorldEntity
    state.world.entities['plain']=WorldEntity(id='plain',kind='object',name='A plain box',location_id=state.world.physical_scene.location_id)
    state.world.physical_scene.positions['plain']=TouchPosition(x=6,y=5)
    write_gameplay_state(s,state); c.conditions=['blinded']; await db_session.commit()
    await search(client,player_cast)
    for obj in (s,c,peer): await db_session.refresh(obj)
    assert len(contacts(s,c))==2
    await sell_character_item(db=db_session,character_id=peer.id,item_name='Broken magic key',item_category='gear',item_index=0)
    await db_session.refresh(s)
    assert [row.target_key for row in contacts(s,c)]==['world:plain']
    assert target not in [row['target'] for row in (await view(client,s,c,h))['targets']]


@pytest.mark.parametrize('invalid', ['clock','direction','target','geometry','incapacitated','casting'])
async def test_invalid_search_never_consumes_a_new_action(client, db_session, player_cast, invalid):
    s,c,h=player_cast
    target=await arrange(db_session,s,c,'world')
    if invalid=='geometry':
        state=read_gameplay_state(s); state.world.physical_scene=None; write_gameplay_state(s,state)
    if invalid=='incapacitated': c.conditions=['incapacitated']
    await db_session.commit()
    if invalid=='casting':
        await post(client,s,h,'start',body(c,await view(client,s,c,h),spell_name='Mending',target=target))
    fresh=await view(client,s,c,h)
    req=body(c,fresh,direction='east')
    if invalid=='clock': req['expected_world_tick'] += 1
    if invalid=='direction': req['direction']='anywhere'
    if invalid=='target': req['target_key']='world:private'
    await db_session.refresh(s)
    before=deepcopy(s.game_state)
    response=await client.post(f'/game/sessions/{s.id}/casting/search',headers=h,json=req)
    assert response.status_code in (409,422),response.text
    await db_session.refresh(s)
    assert s.game_state==before


@pytest.mark.parametrize('after_commit',[False,True])
async def test_search_uncertain_commit_recovers_original_direction_without_duplicate_time(client,db_session,player_cast,monkeypatch,after_commit):
    s,c,h=player_cast
    await arrange(db_session,s,c,'world'); c.conditions=['blinded']
    await db_session.commit()
    req=body(c,await view(client,s,c,h),direction='east')
    commit=AsyncSession.commit
    async def fail(db):
        if after_commit: await commit(db)
        raise RuntimeError('search commit failure')
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession,'commit',fail)
        with pytest.raises(RuntimeError,match='search commit failure'):
            await client.post(f'/game/sessions/{s.id}/casting/search',headers=h,json=req)
    for obj in (s,c): await db_session.refresh(obj)
    assert world_tick(s)==int(after_commit)
    result=await post(client,s,h,'search',req)
    assert result['status']=='found'
    assert (await client.post(f'/game/sessions/{s.id}/casting/search',headers=h,json={**req,'direction':'west'})).status_code==409
    await db_session.refresh(s)
    assert world_tick(s)==1
    logs=list(await db_session.scalars(select(GameLog).where(GameLog.session_id==s.id)))
    assert len([row for row in logs if (row.dice_result or {}).get('type')=='tactile_search'])==1


async def test_search_contact_uses_walk_events_then_loses_touch_after_real_target_change(client,db_session,player_cast):
    s,c,h=player_cast
    target=await walking_scene(db_session,s,c)
    c.conditions=['blinded']; await db_session.commit()
    original,_=await search(client,player_cast)
    request=await intent(client,player_cast,target='waypoint')
    assert (await approach(client,player_cast,request))['status']=='moved'
    await db_session.refresh(s)
    assert contacts(s,c)[0].origin==TouchPosition(x=6,y=6)
    assert target in [row['target'] for row in (await view(client,s,c,h))['targets']]
    state=read_gameplay_state(s); old=state.model_copy(deep=True)
    state.world.physical_scene.positions['physical-1'].x=7
    write_gameplay_state(s,state)
    assert not contacts(s,c)
    write_gameplay_state(s,old)
    await db_session.commit()
    await post(client,s,h,'search',original)
    assert not (await view(client,s,c,h))['targets']


async def test_combat_search_spends_whole_action_and_preserves_spells_and_movement(client,db_session,fighter_battle):
    s,c,combat,h=fighter_battle
    await arrange(db_session,s,c,'world')
    combat.entity_positions={c.id:{'x':5,'y':5},'physical-1':{'x':6,'y':5}}
    enter_combat_clock(s,combat)
    c.conditions=['blinded']; c.equipment={'gear':[]}
    await db_session.commit()
    req,result=await search(client,(s,c,h))
    assert result['status']=='found' and result['elapsed_seconds']==0
    assert await post(client,s,h,'search',req)==result
    for obj in (s,c,combat): await db_session.refresh(obj)
    assert combat.turn_states[c.id]['action_used'] and combat.turn_states[c.id].get('movement_used',0)==0
    assert c.spell_slots=={'1st':4,'2nd':2} and c.concentration is None
    assert (await client.post(f'/game/sessions/{s.id}/casting/search',headers=h,json={**req,'request_id':str(uuid4())})).status_code==409
