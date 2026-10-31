"""Real fragments, inventory transfers, atomic joining and original receipts."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models import GameLog
from schemas.gameplay import WorldEntity, WorldPatch
from schemas.physical_damage import PhysicalPart, TouchPosition
from services.gameplay_domain import read_gameplay_state, write_gameplay_state, public_gameplay_state
from services.long_casting_clock_service import world_tick
from tests.integration.test_long_casting_player import player_cast, body, post as cast, view as casting_view  # noqa: F401
from tests.integration.test_mending_targets import world_target, companion
from tests.integration.test_mending_executor import equip
from tests.integration.test_exploration_approach import intent, post, view
from tests.integration.test_authored_physical_space import imported, create, repair, package, auth
from tests.integration.test_authored_module_import import upload_env, upload  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def fragments(db_session, player_cast):
    s, c, headers = player_cast
    target = world_target(s, c)
    state = read_gameplay_state(s)
    fracture = state.world.entities['physical-1'].physical_damage.breaks[0]
    fracture.parts_present, fracture.required_part_ids = False, ['fragment-1']
    state.world.entities['fragment-1'] = WorldEntity(id='fragment-1', kind='object', name='Matching piece',
        location_id=state.world.entities['physical-1'].location_id,
        physical_part=PhysicalPart(target=target, weight_lb=0.25))
    scene = state.world.physical_scene
    scene.width, scene.height = 16, 12
    scene.positions['fragment-1'] = TouchPosition(x=5, y=6)
    write_gameplay_state(s, state)
    await db_session.commit()
    return (s, c, headers), target


async def pickup(client, setup, identity='fragment-1', status=200):
    req = {**await intent(client, setup, target=identity), 'operation':'collect_part'}
    return req, await post(client, setup, req, status)


async def begin(client, setup, target):
    s, c, headers = setup
    req = body(c, await casting_view(client, *setup), spell_name='Mending', target=target)
    return req, await cast(client, s, headers, 'start', req)


async def finish(client, setup, first):
    s, c, headers = setup
    for _ in range(9):
        current = await casting_view(client, *setup)
        result = await cast(client, s, headers, 'continue', body(c, current, casting_id=first['casting_id']))
    return result


async def test_loose_parts_are_joined_without_an_unnecessary_pickup(client, db_session, fragments):
    setup, target = fragments
    s, c, _ = setup
    original, first = await begin(client, setup, target)
    assert (await finish(client, setup, first))['phase'] == 'completed'
    await db_session.refresh(s)
    world = read_gameplay_state(s).world
    assert world.entities['physical-1'].physical_damage.breaks[0].repaired
    assert world.entities['fragment-1'].physical_part.joined
    assert 'fragment-1' not in world.physical_scene.positions
    assert 'Matching piece' not in str(await view(client, setup))
    assert await cast(client, s, setup[2], 'start', original)
    assert world_tick(s) == 10


async def test_pickup_and_repair_consumes_only_exact_fragment_once(client, db_session, fragments):
    setup, target = fragments
    s, c, _ = setup
    req, result = await pickup(client, setup)
    assert result['status'] == 'collected' and result['elapsed_seconds'] == 6
    assert await post(client, setup, req) == result
    await db_session.refresh(c)
    part = c.equipment['gear'][-1]
    assert part['physical_part_id'] == 'fragment-1' and part['quantity'] == 1
    c.equipment = {**c.equipment, 'gear': [*c.equipment['gear'], {'name':'Matching piece','instance_id':'unrelated','quantity':1}]}
    await db_session.commit()
    original, first = await begin(client, setup, target)
    finished = await finish(client, setup, first)
    assert finished['phase'] == 'completed'
    assert await cast(client, s, setup[2], 'start', original) == finished
    await db_session.refresh(c)
    await db_session.refresh(s)
    assert [item['instance_id'] for item in c.equipment['gear'] if item.get('name') == 'Matching piece'] == ['unrelated']
    assert c.spell_slots == {'1st':4,'2nd':2} and c.equipment['gold'] == 5 and c.equipment['gear'][0]['quantity'] == 2
    assert world_tick(s) == 11
    assert 'physical_part' not in str(public_gameplay_state(s, viewer_character_id=c.id))
    assert 'fragment-1' not in public_gameplay_state(s)['world']['entities']
    await pickup(client, setup, status=409)


@pytest.mark.parametrize('change', ['far','hidden','wrong_parent','missing','duplicate_inventory','lost_item','quantity','private_inventory'])
async def test_unavailable_fragments_do_not_start_or_disclose_their_location(client, db_session, fragments, change):
    setup, target = fragments
    s, c, _ = setup
    if change in ('duplicate_inventory','lost_item','quantity','private_inventory'):
        await pickup(client, setup)
        await db_session.refresh(c)
    await db_session.refresh(s)
    state = read_gameplay_state(s)
    part = state.world.entities['fragment-1'].physical_part
    if change == 'far': state.world.physical_scene.positions['fragment-1'].x = 14
    if change == 'hidden': state.world.entities['fragment-1'].visibility.scope = 'dm'
    if change == 'wrong_parent': part.target.break_id = 'dent'
    if change == 'missing': state.world.entities.pop('fragment-1')
    if change == 'duplicate_inventory': c.equipment = {**c.equipment,'gear':[*c.equipment['gear'],deepcopy(c.equipment['gear'][-1])]}
    if change == 'lost_item': c.equipment = {**c.equipment,'gear':c.equipment['gear'][:-1]}
    if change == 'quantity':
        gear = deepcopy(c.equipment['gear']); gear[-1]['quantity'] = 2
        c.equipment = {**c.equipment,'gear':gear}
    if change == 'private_inventory':
        peer = await companion(db_session, s, c)
        peer.equipment = {'gear':[c.equipment['gear'][-1]]}
        c.equipment = {**c.equipment,'gear':c.equipment['gear'][:-1]}
        state.world.physical_scene.positions[peer.id] = TouchPosition(x=5,y=6)
    write_gameplay_state(s, state)
    await db_session.commit()
    before = world_tick(s)
    visible = await casting_view(client, *setup)
    assert target not in [row['target'] for row in visible['targets']]
    req = body(c, visible, spell_name='Mending', target=target)
    response = await client.post(f'/game/sessions/{s.id}/casting/start', headers=setup[2], json=req)
    assert response.status_code in (400,409) and 'Matching piece' not in response.text
    await db_session.refresh(s)
    assert world_tick(s) == before


async def test_transfer_during_cast_uses_current_exposed_holder_and_keeps_parent_damage(client, db_session, fragments):
    from services.inventory_trade_service import transfer_item
    setup, target = fragments
    s, c, _ = setup
    await pickup(client, setup)
    original, first = await begin(client, setup, target)
    await db_session.refresh(c)
    await db_session.refresh(s)
    peer = await companion(db_session, s, c)
    moved = transfer_item(c.equipment, {}, item_name='Matching piece', item_category='gear')
    c.equipment, peer.equipment = moved['source_equipment'], moved['target_equipment']
    peer.equipment['gear'][0]['exposed'] = True
    state = read_gameplay_state(s)
    state.world.physical_scene.positions[peer.id] = TouchPosition(x=5,y=6)
    write_gameplay_state(s, state)
    await db_session.commit()
    result = await finish(client, setup, first)
    assert result['phase'] == 'completed'
    await db_session.refresh(peer)
    await db_session.refresh(s)
    assert not peer.equipment['gear']
    assert [row.repaired for row in read_gameplay_state(s).world.entities['physical-1'].physical_damage.breaks] == [True,False]
    assert (await cast(client, s, setup[2], 'start', original))['phase'] == 'completed'


@pytest.mark.parametrize('phase', ['pickup','finish'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_commit_fault_preserves_one_pickup_or_join(client, db_session, fragments, monkeypatch, phase, after_commit):
    setup, target = fragments
    s, c, headers = setup
    if phase == 'finish':
        await pickup(client, setup)
        _, first = await begin(client, setup, target)
        for _ in range(8):
            await cast(client,s,headers,'continue',body(c,await casting_view(client,*setup),casting_id=first['casting_id']))
        req = body(c,await casting_view(client,*setup),casting_id=first['casting_id'])
        async def send(): return await cast(client,s,headers,'continue',req)
    else:
        req = {**await intent(client,setup,target='fragment-1'),'operation':'collect_part'}
        async def send(): return await post(client,setup,req)
    original_commit = AsyncSession.commit
    async def fault(db):
        if after_commit: await original_commit(db)
        raise RuntimeError('fragment commit fault')
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession,'commit',fault)
        with pytest.raises(RuntimeError,match='fragment commit fault'): await send()
    a,b = await asyncio.gather(send(),send())
    assert a == b
    await db_session.refresh(c); await db_session.refresh(s)
    parts = [item for item in c.equipment['gear'] if item.get('physical_part_id') == 'fragment-1']
    assert len(parts) == (1 if phase == 'pickup' else 0)
    assert world_tick(s) == (1 if phase == 'pickup' else 11)
    assert read_gameplay_state(s).world.entities['fragment-1'].physical_part.joined == (phase == 'finish')


async def test_old_active_snapshot_without_new_optional_field_still_finishes(client, db_session, player_cast):
    from tests.integration.test_long_casting_player import start
    s,c,headers = player_cast
    original,first = await start(client,s,c,headers)
    await db_session.refresh(s)
    state = read_gameplay_state(s)
    state.adjudication.long_castings[first['casting_id']].execution.target_snapshot.pop('required_part_ids',None)
    write_gameplay_state(s,state)
    await db_session.commit()
    assert (await finish(client,player_cast,first))['phase'] == 'completed'
    assert (await cast(client,s,headers,'start',original))['phase'] == 'completed'


@pytest.mark.parametrize('invalid', ['missing_link','wrong_break','self','prejoined','inventory_id','not_object','unlisted','duplicate'])
async def test_authored_relationship_validation_rejects_ambiguous_parts(client, sample_user, upload_env, invalid):
    import json
    raw = package()
    entities = raw['content']['gameplay_world']['entities']
    part = entities['rope-end']['physical_part']
    fracture = entities['rope']['physical_damage']['breaks'][0]
    if invalid == 'missing_link': entities['rope-end'].pop('physical_part')
    if invalid == 'wrong_break': part['target']['break_id'] = 'other'
    if invalid == 'self': part['target']['entity_id'] = 'rope-end'
    if invalid == 'prejoined': part['joined'] = True
    if invalid == 'inventory_id': part['item_id'] = 'invented-save-id'
    if invalid == 'not_object': entities['rope-end']['kind'] = 'npc'
    if invalid == 'unlisted': fracture['required_part_ids'] = []
    if invalid == 'duplicate': fracture['required_part_ids'].append('rope-end')
    response = await upload(client,sample_user,json.dumps(raw).encode())
    assert response.status_code == 422, response.text


async def test_real_uploaded_missing_rope_end_can_be_found_carried_and_repaired(client, db_session, sample_user, sample_character, upload_env):
    module = await imported(client,sample_user)
    s = await create(client,db_session,sample_user,sample_character,module)
    setup = s,sample_character,auth(sample_user)
    assert not any(row['target'].get('entity_id') == 'rope' for row in (await casting_view(client,*setup))['targets'])
    for identity in ('rope-end','rope'):
        for _ in range(5):
            moved = await post(client,setup,await intent(client,setup,target=identity))
            if moved['reached']: break
        assert moved['reached']
        if identity == 'rope-end':
            req,collected = await pickup(client,setup,identity)
            assert collected['status'] == 'collected' and await post(client,setup,req) == collected
    target = {'kind':'world','entity_id':'rope','break_id':'missing-end'}
    assert target in [row['target'] for row in (await casting_view(client,*setup))['targets']]
    await repair(client,s,sample_character,setup[2],target)
    await db_session.refresh(s); await db_session.refresh(sample_character)
    world = read_gameplay_state(s).world
    assert world.entities['rope'].physical_damage.breaks[0].repaired and world.entities['rope-end'].physical_part.joined
    assert not any(item.get('physical_part_id') == 'rope-end' for item in sample_character.equipment['gear'])
    assert len([log for log in await db_session.scalars(select(GameLog).where(GameLog.session_id == s.id))
        if (log.dice_result or {}).get('type') == 'mending']) == 1


def test_narrative_cannot_invent_or_reset_physical_part():
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        WorldPatch(entities=[WorldEntity(id='part',kind='object',name='piece',physical_part=PhysicalPart(
            target={'kind':'world','entity_id':'parent','break_id':'split'},weight_lb=0.1))])


async def test_inventory_parent_is_not_overwritten_when_its_fragment_is_removed(client, db_session, fragments):
    setup, _ = fragments
    s,c,_ = setup
    equip(c)
    target = {'item_id':'key-1','break_id':'split'}
    gear = deepcopy(c.equipment['gear'])
    gear[1]['physical_damage']['breaks'][0].update(parts_present=False, required_part_ids=['fragment-1'])
    c.equipment = {**c.equipment,'gear':gear}
    state = read_gameplay_state(s)
    state.world.entities['fragment-1'].physical_part = PhysicalPart(target=target,weight_lb=0.25)
    write_gameplay_state(s,state)
    await db_session.commit()
    await pickup(client,setup)
    _,first = await begin(client,setup,target)
    assert (await finish(client,setup,first))['phase'] == 'completed'
    await db_session.refresh(c)
    assert len(c.equipment['gear']) == 2 and c.equipment['gear'][1]['physical_damage']['breaks'][0]['repaired']
    assert not c.equipment['gear'][1]['physical_damage']['breaks'][1]['repaired']


async def test_lost_part_interrupts_saved_cast_without_new_time_or_repair(client, db_session, fragments):
    setup,target = fragments
    s,c,headers = setup
    await pickup(client,setup)
    _,first = await begin(client,setup,target)
    await db_session.refresh(c); await db_session.refresh(s)
    c.equipment = {**c.equipment,'gear':[item for item in c.equipment['gear'] if not item.get('physical_part_id')]}
    await db_session.commit()
    current = await casting_view(client,*setup)
    result = await cast(client,s,headers,'continue',body(c,current,casting_id=first['casting_id']))
    assert result['phase'] == 'interrupted'
    await db_session.refresh(s)
    assert world_tick(s) == 2 and not read_gameplay_state(s).world.entities['physical-1'].physical_damage.breaks[0].repaired


@pytest.mark.parametrize('condition,allowed', [('restrained',True),('incapacitated',False),('paralyzed',False)])
async def test_collection_uses_object_interaction_not_walking_permission(client, db_session, fragments, condition, allowed):
    setup,_ = fragments
    setup[1].conditions = [condition]
    await db_session.commit()
    _,result = await pickup(client,setup,status=200 if allowed else 409)
    if allowed: assert result['status'] == 'collected'


async def test_picked_up_part_does_not_respawn_on_scene_reentry(client, db_session, sample_user, sample_character, upload_env):
    from models import Module
    from services.physical_space_service import bind_authored_physical_scene
    raw = package()
    raw['content']['scenes'][0]['physical_space']['entities']['rope-end'] = {'x':2,'y':1}
    module_id = await imported(client,sample_user,raw)
    s = await create(client,db_session,sample_user,sample_character,module_id)
    setup = s,sample_character,auth(sample_user)
    await pickup(client,setup,'rope-end')
    await db_session.refresh(s)
    state = read_gameplay_state(s); state.world.physical_scene = None
    write_gameplay_state(s,state)
    assert bind_authored_physical_scene(s,await db_session.get(Module,module_id),[sample_character])
    assert 'rope-end' not in read_gameplay_state(s).world.physical_scene.positions


@pytest.mark.parametrize('boundary', [False,True])
async def test_event_departure_prevents_pickup_without_resurrecting_part(client, db_session, fragments, boundary):
    from schemas.gameplay import WorldEvent
    setup,_ = fragments
    s,c,_ = setup
    state = read_gameplay_state(s)
    state.world.clock.subminute_rounds = 9 if boundary else 0
    state.world.events['departure'] = WorldEvent(id='departure',due_minute=1 if boundary else 0,description='Part leaves',
        effects=WorldPatch(entities=[WorldEntity(id='fragment-1',kind='object',name='Matching piece',location_id='elsewhere')]))
    write_gameplay_state(s,state)
    await db_session.commit()
    req,result = await pickup(client,setup)
    assert result['status'] == 'interrupted' and result['elapsed_seconds'] == (6 if boundary else 0)
    assert await post(client,setup,req) == result
    await db_session.refresh(s); await db_session.refresh(c)
    assert world_tick(s) == (10 if boundary else 0)
    assert not any(item.get('physical_part_id') for item in c.equipment['gear'])


async def test_multiple_parts_in_one_inventory_are_joined_without_index_drift(client, db_session, fragments):
    setup,target = fragments
    s,c,_ = setup
    state = read_gameplay_state(s)
    state.world.entities['physical-1'].physical_damage.breaks[0].required_part_ids.append('fragment-2')
    second = state.world.entities['fragment-1'].model_copy(deep=True)
    second.id,second.name = 'fragment-2','Second piece'
    state.world.entities[second.id] = second
    state.world.physical_scene.positions[second.id] = TouchPosition(x=5,y=6)
    write_gameplay_state(s,state)
    await db_session.commit()
    await pickup(client,setup)
    await pickup(client,setup,'fragment-2')
    _,first = await begin(client,setup,target)
    assert (await finish(client,setup,first))['phase'] == 'completed'
    await db_session.refresh(c); await db_session.refresh(s)
    assert not any(item.get('physical_part_id') for item in c.equipment['gear'])
    assert all(read_gameplay_state(s).world.entities[key].physical_part.joined for key in ('fragment-1','fragment-2'))


def test_untrusted_module_output_cannot_add_part_mechanics(sample_session):
    from services.world_state_service import initialize_module_world
    initialize_module_world(sample_session,package()['content'],authored_physical=False)
    assert all(entity.physical_part is None and entity.physical_damage is None
        for entity in read_gameplay_state(sample_session).world.entities.values())


async def test_pickup_replay_follows_current_controller_after_handoff(client, db_session, fragments, sample_user):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    setup, _ = fragments
    s, c, headers = setup
    guest = User(id=str(uuid4()), username='fragment-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    s.is_multiplayer, s.host_user_id = True, sample_user.id
    host = SessionMember(session_id=s.id, user_id=sample_user.id, character_id=c.id,
        role='host', last_seen_at=datetime.utcnow())
    seat = SessionMember(session_id=s.id, user_id=guest.id, role='player', last_seen_at=datetime.utcnow())
    db_session.add_all([host, seat])
    await db_session.commit()
    req, result = await pickup(client, setup)
    await db_session.refresh(s)
    set_character_control(s, c, user_id=guest.id)
    host.character_id, seat.character_id = None, c.id
    await db_session.commit()
    assert (await client.get(f'/game/sessions/{s.id}/approach/{c.id}', headers=headers)).status_code == 403
    await post(client, setup, req, 403)
    guest_setup = s, c, {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    assert (await post(client, guest_setup, req))['status'] == result['status'] == 'collected'
    await db_session.refresh(c); await db_session.refresh(s)
    assert len([item for item in c.equipment['gear'] if item.get('physical_part_id')]) == 1
    assert world_tick(s) == 1


async def test_pickup_shares_one_interval_with_both_existing_casts(client, db_session, fragments):
    from tests.integration.test_long_casting_clock import two_casts, saved
    setup, _ = fragments
    s, c, _ = setup
    _, first, second = await two_casts(db_session, s, c)
    req, result = await pickup(client, setup)
    assert result['elapsed_seconds'] == 6 and await post(client, setup, req) == result
    await db_session.refresh(s)
    assert world_tick(s) == 3
    assert saved(s, first).credited_rounds == 3 and saved(s, second).credited_rounds == 2
