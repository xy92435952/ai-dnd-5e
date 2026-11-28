"""Native exploration Wake commands use the saved physical scene."""
from copy import deepcopy

import pytest
from sqlalchemy import select

from models import GameLog
from schemas.gameplay import WorldEntity, WorldEvent, WorldPatch
from schemas.physical_damage import TouchPosition
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from services.world_state_service import current_location_id
from tests.integration.test_exploration_approach import intent, post, view, walking  # noqa: F401
from tests.integration.test_long_casting_player import player_cast  # noqa: F401
from tests.integration.test_mending_targets import companion

pytestmark = pytest.mark.integration


@pytest.fixture
async def sleeping_scene(db_session, walking):
    session, actor, _ = walking
    buddy = await companion(db_session, session, actor)
    buddy.name = 'Sleeping ally'
    buddy.conditions = ['unconscious', 'prone']
    buddy.condition_durations = {'unconscious': 1, 'magical_sleep': {'source_id': actor.id}}
    enemy = {'id': 'actor-drowsy', 'source_monster_id': 'drowsy', 'name': 'Sleeping sentry',
        'hp_current': 5, 'conditions': ['unconscious', 'prone'],
        'condition_durations': {'unconscious': 9, 'magical_sleep': {'source_id': actor.id}}}
    session.game_state = {**session.game_state, 'companion_ids': [buddy.id], 'enemies': [enemy]}
    state = read_gameplay_state(session)
    state.world.entities['drowsy'] = WorldEntity(id='drowsy', name='Sleeping sentry', kind='npc',
        location_id=current_location_id(session), state={'hostile': False})
    state.world.physical_scene.positions[buddy.id] = TouchPosition(x=1, y=1)
    state.world.physical_scene.positions['drowsy'] = TouchPosition(x=0, y=2)
    write_gameplay_state(session, state)
    await db_session.commit()
    return walking, buddy


@pytest.mark.parametrize('world_first', [False, True])
async def test_exploration_wake_spends_one_interval_and_replays_old_revision(
        client, db_session, sleeping_scene, world_first):
    setup, buddy = sleeping_scene
    session, actor, _ = setup
    targets = [{'kind':'character','id':buddy.id}, {'kind':'world','id':'drowsy'}]
    if world_first:
        targets.reverse()
    opening = await view(client,setup)
    assert {row['name'] for row in opening['targets'] if row.get('is_magically_asleep')} == {
        'Sleeping ally', 'Sleeping sentry'}
    before_scene = read_gameplay_state(session).world.physical_scene.model_dump()
    command = {**await intent(client,setup),'operation':'wake','target':targets[0]}
    result = await post(client,setup,command)
    assert result['status']=='woken' and result['elapsed_seconds']==6 and result['distance_feet']==0
    assert '唤醒' in result['narration']
    await db_session.refresh(buddy)
    await db_session.refresh(session)
    assert world_tick(session)==1 and read_gameplay_state(session).world.physical_scene.model_dump()==before_scene
    if world_first:
        assert session.game_state['enemies'][0]['conditions']==['prone']
        assert buddy.conditions==['prone']  # The friend's last second elapsed normally.
    else:
        assert buddy.conditions==['prone']
        assert session.game_state['enemies'][0]['condition_durations']['unconscious']==8
    current = await view(client,setup)
    assert not any(row.get('is_magically_asleep') for row in current['targets'] if row['target']==targets[0])
    await post(client, setup, {**await intent(client,setup), 'target':targets[0], 'operation':'wake'}, 409)
    move = await post(client,setup,await intent(client,setup))
    assert move['status']=='moved'
    assert await post(client,setup,command)==result
    await db_session.refresh(session)
    assert world_tick(session)==2
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id==session.id))).all()
    wakes = [log for log in logs if (log.dice_result or {}).get('type')=='exploration_wake']
    assert len(wakes)==1 and wakes[0].visibility['character_ids']==[actor.id]


@pytest.mark.parametrize('reason', ['height','wall','hidden','duplicate','missing_map','busy','asleep_actor'])
async def test_exploration_wake_rejects_unconfirmed_contact_without_time(client, db_session, sleeping_scene, reason):
    setup, buddy = sleeping_scene
    session, actor, _ = setup
    request = {**await intent(client,setup), 'operation':'wake','target':{'kind':'world','id':'drowsy'}}
    state = read_gameplay_state(session)
    if reason=='height':
        state.world.physical_scene.positions['drowsy'].z=6
    elif reason=='wall':
        state.world.physical_scene.positions['drowsy']=TouchPosition(x=1,y=2)
        state.world.physical_scene.grid_data={'0_2':'wall','1_1':'wall'}
    elif reason=='hidden':
        state.world.entities['drowsy'].visibility.scope='dm'
    elif reason=='duplicate':
        enemy=deepcopy(session.game_state['enemies'][0])
        session.game_state={**session.game_state,'enemies':[*session.game_state['enemies'],{**enemy,'id':'other'}]}
    elif reason=='missing_map':
        state.world.physical_scene=None
    elif reason=='asleep_actor':
        actor.conditions=['unconscious']
    write_gameplay_state(session,state)
    if reason=='busy':
        session.game_state={**session.game_state,'pending_exploration_reaction':{'id':'busy'}}
    await db_session.commit()
    original=deepcopy(session.game_state)
    await post(client,setup,request,409)
    await db_session.refresh(session)
    assert world_tick(session)==0 and session.game_state==original
    assert 'unconscious' in (await db_session.get(type(buddy),buddy.id)).conditions


async def test_due_departure_before_exploration_wake_does_not_remove_sleep(client, db_session, sleeping_scene):
    setup, _ = sleeping_scene
    session, _, _ = setup
    state=read_gameplay_state(session)
    state.world.events['departure']=WorldEvent(id='departure',due_minute=0,description='Sentry leaves.',
        effects=WorldPatch(entities=[WorldEntity(id='drowsy',name='Sleeping sentry',kind='npc',location_id='elsewhere')]))
    write_gameplay_state(session,state)
    await db_session.commit()
    command={**await intent(client,setup,target='drowsy'),'operation':'wake'}
    result=await post(client,setup,command)
    assert result['status']=='interrupted' and result['elapsed_seconds']==0
    assert await post(client,setup,command)==result
    await db_session.refresh(session)
    assert world_tick(session)==0 and read_gameplay_state(session).world.events['departure'].fired
    assert 'unconscious' in session.game_state['enemies'][0]['conditions']


@pytest.mark.parametrize('committed', [False, True])
async def test_exploration_wake_effect_and_interval_share_the_receipt_transaction(
        client, db_session, sleeping_scene, monkeypatch, committed):
    from services import state_revision_service as revisions

    setup, _ = sleeping_scene
    session, _, headers = setup
    command = {**await intent(client, setup, target='drowsy'), 'operation': 'wake'}
    commit = revisions.commit_revisioned

    async def lose_response(*args, **kwargs):
        if committed:
            await commit(*args, **kwargs)
        raise RuntimeError('test wake interruption')

    with monkeypatch.context() as patch:
        patch.setattr(revisions, 'commit_revisioned', lose_response)
        with pytest.raises(RuntimeError, match='test wake interruption'):
            await client.post(f'/game/sessions/{session.id}/approach', headers=headers, json=command)
    await db_session.refresh(session)
    assert world_tick(session) == int(committed)
    assert ('unconscious' in session.game_state['enemies'][0]['conditions']) is not committed
    result = await post(client, setup, command)
    assert result['status'] == 'woken' and result['elapsed_seconds'] == 6
    assert await post(client, setup, command) == result
    await db_session.refresh(session)
    assert world_tick(session) == 1
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    assert len([log for log in logs if (log.dice_result or {}).get('type') == 'exploration_wake']) == 1
