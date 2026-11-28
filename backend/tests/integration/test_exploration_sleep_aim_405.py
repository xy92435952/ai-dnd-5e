"""Exploration Sleep aim uses the real spatial scene and a private creature roster."""
from copy import deepcopy

import pytest

from schemas.gameplay import WorldEntity
from schemas.physical_damage import PhysicalScene
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from tests.integration.test_long_casting_player import player_cast  # noqa: F401
from tests.integration.test_mending_targets import companion

pytestmark = pytest.mark.integration


@pytest.fixture
async def sleep_aim_scene(db_session, player_cast):
    session, caster, headers = player_cast
    ally = await companion(db_session, session, caster)
    caster.char_class = 'Wizard'
    caster.known_spells = caster.prepared_spells = ['Sleep']
    caster.spell_slots = {'1st': 2, '2nd': 1}
    caster.equipment = {'gear': ['Component Pouch']}
    ally.name, ally.hp_current = 'Visible ally', 7
    session.current_scene = 'Wide gallery'
    session.game_state = {**session.game_state, 'companion_ids': [ally.id], 'location_graph': {
        'current_location_id': 'gallery'}, 'enemies': [
        {'id':'guard-actor', 'source_monster_id':'guard', 'name':'Seen sentry', 'hp_current':5},
        {'id':'hidden-actor', 'source_monster_id':'hidden', 'name':'Hidden sentry', 'hp_current':1},
        {'id':'blocked-actor', 'source_monster_id':'blocked', 'name':'Behind wall', 'hp_current':2},
    ]}
    state = read_gameplay_state(session)
    for identity, name in [('guard','Seen sentry'),('hidden','Hidden sentry'),('blocked','Behind wall')]:
        state.world.entities[identity] = WorldEntity(id=identity, kind='npc', name=name,
            location_id='gallery', state={'hidden': identity == 'hidden'})
    state.world.physical_scene = PhysicalScene(scene=session.current_scene, location_id='gallery',
        plane='material', width=32, height=7, positions={
            caster.id:{'x':11,'y':3}, ally.id:{'x':25,'y':3}, 'guard':{'x':24,'y':4},
            'hidden':{'x':23,'y':3}, 'blocked':{'x':25,'y':5},
        }, grid_data={'25_4':'wall'})
    write_gameplay_state(session,state)
    await db_session.commit()
    return session,caster,ally,headers


async def aim(client, setup, query='', *, headers=None):
    session,caster,_,authorized=setup
    return await client.get(f'/game/sessions/{session.id}/sleep/{caster.id}{query}',headers=headers or authorized)


async def test_preview_wide_map_includes_allies_and_keeps_private_npcs_private(
        client, db_session, sleep_aim_scene):
    session,caster,ally,_=sleep_aim_scene
    before=deepcopy(session.game_state)
    response=await aim(client,sleep_aim_scene,'?x=25&y=3')
    assert response.status_code==200,response.text
    result=response.json()
    assert result['board']=={'width':32,'height':7,'origin':{'x':11,'y':3,'z':0}}
    assert result['preview']['actual_center']=={'x':25,'y':3,'z':0}
    assert {target['name'] for target in result['preview']['targets']}=={'Visible ally','Seen sentry'}
    assert 'Hidden sentry' not in response.text and 'hidden-actor' not in response.text
    assert 'grid_data' not in response.text and 'condition_durations' not in response.text
    assert result['slot_levels']==[1,2]
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert session.game_state==before and world_tick(session)==0 and caster.spell_slots=={'1st':2,'2nd':1}
    wall=await aim(client,sleep_aim_scene,'?x=25&y=4')
    assert wall.status_code==200,wall.text
    assert wall.json()['preview']['actual_center']!={'x':25,'y':4,'z':0}


@pytest.mark.parametrize('query', ['?x=29&y=3&z=91','?x=32&y=3','?x=13','?x=-1&y=3'])
async def test_invalid_point_is_rejected_before_any_spell_payment(client, db_session, sleep_aim_scene, query):
    session,caster,_,_=sleep_aim_scene
    response=await aim(client,sleep_aim_scene,query)
    assert response.status_code in {400,422},response.text
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert world_tick(session)==0 and caster.spell_slots=={'1st':2,'2nd':1}


async def test_aim_fails_closed_if_authoritative_npc_in_the_area_has_no_combat_facts(
        client, db_session, sleep_aim_scene):
    session,_,_,_=sleep_aim_scene
    session.game_state={**session.game_state, 'enemies':session.game_state['enemies'][1:]}
    await db_session.commit()
    response=await aim(client,sleep_aim_scene,'?x=25&y=3')
    assert response.status_code==409,response.text
    assert 'Seen sentry' not in response.text



async def cast_body(client, setup, *, level=1):
    from uuid import uuid4

    _, caster, _, _ = setup
    view = (await aim(client, setup)).json()
    return {'character_id':caster.id, 'request_id':str(uuid4()), 'spell_level':level,
        'expected_world_tick':view['world_tick'], 'expected_session_revision':view['session_revision'],
        'center':{'x':25,'y':3}}


async def cast(client, setup, command, *, status=200, headers=None):
    session, _, _, authorized = setup
    response = await client.post(f'/game/sessions/{session.id}/sleep', headers=headers or authorized, json=command)
    assert response.status_code == status, response.text
    return response.json()


async def test_native_sleep_upcast_replays_and_resolves_private_roster_and_drops(
        client, db_session, sleep_aim_scene, combat_server_dice):
    session, caster, ally, _ = sleep_aim_scene
    actors = deepcopy(session.game_state['enemies'])
    actors[0]['equipment'] = {'weapons':[{'name':'Dagger','equipped':True,'instance_id':'sentry-dagger'}]}
    session.game_state = {**session.game_state, 'enemies':actors}
    ally.equipment = {'gear':[{'name':'Torch','held':True,'quantity':2}]}
    await db_session.commit()
    combat_server_dice(damage=[2])
    command = await cast_body(client, sleep_aim_scene, level=2)
    result = await cast(client, sleep_aim_scene, command)
    assert result['status'] == 'resolved' and result['elapsed_seconds'] == 6 and result['world_tick'] == 1
    assert result['rolls'] == [2] * 7
    assert result['remaining_slots'] == {'1st':2, '2nd':0}
    assert result['affected_names'] == ['Seen sentry','Visible ally']
    assert await cast(client, sleep_aim_scene, command) == result
    await cast(client, sleep_aim_scene, {**command, 'spell_level':1}, status=409)
    await db_session.refresh(session)
    await db_session.refresh(caster)
    await db_session.refresh(ally)
    assert caster.spell_slots == {'1st':2, '2nd':0} and world_tick(session) == 1
    assert ally.conditions == ['unconscious','prone'] and ally.condition_durations['unconscious'] == 10
    sentry, concealed, blocked = session.game_state['enemies']
    assert sentry['condition_durations']['unconscious'] == concealed['condition_durations']['unconscious'] == 10
    assert not blocked.get('conditions')
    assert ally.equipment['gear'] == [{'name':'Torch','held':False,'equipped':False,'quantity':1}]
    assert not sentry['equipment']['weapons']
    drops = {entry['item']['name']:entry for entry in session.game_state['ground_items']}
    assert set(drops) == {'Torch','Dagger'}
    assert drops['Torch']['position'] == {'x':25,'y':3,'z':0}
    assert drops['Dagger']['position'] == {'x':24,'y':4,'z':0}
    assert all(entry['combat_id'] is None and entry['scene'] == 'Wide gallery' for entry in drops.values())


@pytest.mark.parametrize('change,status', [('components',400),('stale',409),('departure',200)])
async def test_native_sleep_revalidates_initial_authority_before_charging(
        client, db_session, sleep_aim_scene, change, status):
    from schemas.gameplay import WorldEvent, WorldPatch

    session, caster, _, _ = sleep_aim_scene
    command = await cast_body(client, sleep_aim_scene)
    if change == 'components':
        caster.equipment = {}
    elif change == 'stale':
        command['expected_session_revision'] += 1
    else:
        state = read_gameplay_state(session)
        state.world.events['relocation'] = WorldEvent(id='relocation', due_minute=0, description='Sentry leaves',
            effects=WorldPatch(entities=[WorldEntity(id='guard',name='Seen sentry',kind='npc',location_id='elsewhere')]))
        write_gameplay_state(session,state)
    await db_session.commit()
    result = await cast(client, sleep_aim_scene, command, status=status)
    if change == 'departure':
        assert result['status'] == 'interrupted' and result['elapsed_seconds'] == 0 and result['rolls'] == []
        assert await cast(client, sleep_aim_scene, command) == result
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st':2,'2nd':1} and world_tick(session) == 0


@pytest.mark.parametrize('response_type', ['counterspell','decline'])
async def test_paid_sleep_counterspell_resumes_through_real_exploration_prompt(
        client, db_session, sleep_aim_scene, sample_user, combat_server_dice, response_type):
    from datetime import UTC, datetime
    from uuid import uuid4

    from api.auth import create_token
    from models import SessionMember, User
    from schemas.physical_damage import TouchPosition
    from services.character_control_service import set_character_control

    session, caster, reactor, headers = sleep_aim_scene
    guest = User(id=str(uuid4()),username='sleep-counter-'+uuid4().hex[:8],password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    reactor.is_player, reactor.user_id, reactor.char_class = True, guest.id, 'Wizard'
    reactor.known_spells = reactor.prepared_spells = ['Counterspell']
    reactor.spell_slots = {'3rd':1}
    session.is_multiplayer, session.host_user_id, session.room_code = True, sample_user.id, 'SLEEP5'
    session.game_state = {**session.game_state,
        'multiplayer':{'game_started':True,'current_speaker_user_id':sample_user.id}}
    set_character_control(session, reactor, user_id=guest.id)
    seen = datetime.now(UTC).replace(tzinfo=None)
    db_session.add_all([
        SessionMember(session_id=session.id,user_id=sample_user.id,character_id=caster.id,role='host',last_seen_at=seen),
        SessionMember(session_id=session.id,user_id=guest.id,character_id=reactor.id,role='player',last_seen_at=seen),
    ])
    state = read_gameplay_state(session)
    state.world.physical_scene.positions[reactor.id] = TouchPosition(x=20,y=3)
    write_gameplay_state(session,state)
    await db_session.commit()
    combat_server_dice(damage=[2])
    command = await cast_body(client, sleep_aim_scene)
    waiting = await cast(client, sleep_aim_scene, command)
    assert waiting['status'] == 'pending_counterspell' and waiting['elapsed_seconds'] == 0
    assert waiting['remaining_slots'] == {'1st':1,'2nd':1} and not waiting['rolls']
    assert await cast(client, sleep_aim_scene, command) == waiting
    path = f'/game/sessions/{session.id}'
    guest_headers = {'Authorization':f'Bearer {create_token(guest.id,guest.username)}'}
    host = await client.get(path, headers=headers)
    guest_view = await client.get(path, headers=guest_headers)
    assert not host.json()['game_state'].get('pending_exploration_reaction')
    assert guest_view.status_code == 200,guest_view.text
    prompt = guest_view.json()['game_state']['pending_exploration_reaction']
    assert prompt['reactor_character_id'] == reactor.id and prompt['type'] == 'counterspell'
    assert '_exploration_sleep_counterspell' not in guest_view.text and 'instant_spell_id' not in str(prompt)
    reaction = {'prompt_id':prompt['id'], 'character_id':reactor.id, 'reaction_type':response_type}
    if response_type == 'counterspell':
        reaction['spell_slot_level'] = 3
    forbidden = await client.post(path+'/exploration-reaction', headers=headers, json=reaction)
    assert forbidden.status_code == 403,forbidden.text
    real = await client.post(path+'/exploration-reaction', headers=guest_headers, json=reaction)
    assert real.status_code == 200,real.text
    repeat = await client.post(path+'/exploration-reaction', headers=guest_headers, json=reaction)
    assert repeat.json() == real.json(), repeat.text
    terminal = await cast(client, sleep_aim_scene, command)
    await db_session.refresh(session)
    await db_session.refresh(reactor)
    assert terminal['elapsed_seconds'] == 6 and terminal['world_tick'] == world_tick(session) == 1
    if response_type == 'counterspell':
        assert terminal['status'] == 'countered' and terminal['rolls'] == []
        assert reactor.spell_slots == {'3rd':0}
        assert not session.game_state['enemies'][0].get('conditions')
    else:
        assert terminal['status'] == 'resolved' and terminal['rolls'] == [2] * 5
        assert reactor.spell_slots == {'3rd':1}
        assert session.game_state['enemies'][0]['condition_durations']['unconscious'] == 10



@pytest.mark.parametrize('after_commit', [False, True])
async def test_native_sleep_commit_fault_keeps_one_effect(
        client, db_session, sleep_aim_scene, combat_server_dice, monkeypatch, after_commit):
    from fastapi import HTTPException
    from services import state_revision_service

    session,caster,_,_ = sleep_aim_scene
    command = await cast_body(client,sleep_aim_scene)
    commit = state_revision_service.commit_revisioned
    failed = False

    async def uncertain(db, current, **changes):
        nonlocal failed
        if not failed:
            failed = True
            if after_commit:
                await commit(db,current,**changes)
            raise HTTPException(503,'Injected commit uncertainty')
        return await commit(db,current,**changes)

    monkeypatch.setattr(state_revision_service,'commit_revisioned',uncertain)
    combat_server_dice(damage=[2])
    await cast(client,sleep_aim_scene,command,status=503)
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert world_tick(session) == int(after_commit)
    assert caster.spell_slots == {'1st':2-int(after_commit),'2nd':1}
    original = await cast(client,sleep_aim_scene,command)
    assert original['status'] == 'resolved' and original['rolls'] == [2]*5
    assert await cast(client,sleep_aim_scene,command) == original
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert world_tick(session) == 1 and caster.spell_slots == {'1st':1,'2nd':1}
