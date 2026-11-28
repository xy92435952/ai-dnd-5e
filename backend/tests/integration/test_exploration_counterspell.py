"""Real exploration start/reaction APIs, shared time and exact recovery."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.dnd_rules import calc_derived
from services.exploration_counter_context import budget
from tests.integration.test_long_casting_player import player_cast, body, post, view, start  # noqa: F401
from tests.integration.test_mending_targets import companion, scene
from tests.integration.test_mending_executor import broken, equip, world_tick
from tests.integration.test_long_casting_handoff import control

pytestmark = pytest.mark.integration


def counter(actor):
    actor.char_class, actor.level = 'Wizard', 7
    actor.derived = calc_derived('Wizard', 7, actor.ability_scores, None)
    actor.known_spells = actor.prepared_spells = ['Counterspell']
    actor.spell_slots = {'3rd': 2, '4th': 1}


@pytest.fixture
async def pair(db_session, player_cast):
    s,c,headers = player_cast
    counter(c)
    peer = await companion(db_session,s,c)
    peer.name, peer.is_player, peer.user_id = '同行法师', True, s.user_id
    counter(peer)
    s.game_state = {**s.game_state, 'companion_ids': [peer.id]}
    scene(s,c,{peer.id:{'x':6,'y':5}})
    await db_session.commit()
    return s,c,peer,headers


async def response_choice(client,s,actor,headers,kind='counterspell',slot=3):
    fresh = await view(client,s,actor,headers)
    reaction = fresh['reaction']
    assert reaction
    return {'request_id':str(uuid4()), 'character_id':actor.id, 'casting_id':reaction['casting_id'],
        'pending_reaction_id':reaction['pending_reaction_id'], 'expected_world_tick':reaction['expected_world_tick'],
        'reaction_type':kind, 'spell_slot_level':slot if kind == 'counterspell' else None}


async def reload(db,*rows):
    for row in rows: await db.refresh(row)


async def test_same_side_human_can_counter_and_caster_can_counter_back_without_extra_time(client,db_session,pair):
    s,c,peer,headers = pair
    original,first = await start(client,s,c,headers)
    assert first['awaiting_reaction'] and first['credited_rounds'] == 1
    private = await view(client,s,peer,headers)
    assert not private['known'] and private['reaction'] and not private['casting']
    assert not (await view(client,s,c,headers))['reaction']
    assert await view(client,s,peer,headers) == private
    await db_session.refresh(s)
    # GET must not change the committed ledger (refresh the initially stale ORM).
    committed = deepcopy(s.game_state)
    await view(client,s,peer,headers); await db_session.refresh(s)
    assert s.game_state == committed
    request = await response_choice(client,s,peer,headers)
    result = await post(client,s,headers,'reaction',request)
    assert result['awaiting_reaction']
    reply = await response_choice(client,s,c,headers,slot=4)
    saved = await post(client,s,headers,'reaction',reply)
    assert saved['phase'] == 'casting' and not saved['awaiting_reaction']
    assert await post(client,s,headers,'reaction',reply) == saved
    assert (await post(client,s,headers,'start',original))['phase'] == 'casting'
    await reload(db_session,s,c,peer)
    assert c.spell_slots == {'3rd':2,'4th':0} and peer.spell_slots == {'3rd':1,'4th':1}
    assert world_tick(s) == 1 and set(budget(s).used) == {c.id,peer.id}
    assert not broken(c)[0].get('repaired')
    public = await client.get(f'/game/sessions/{s.id}',headers=headers)
    assert all(secret not in public.text for secret in ['counter_window','exploration_reaction_clock','step_request'])


async def test_decline_allows_original_action_and_next_interval_refreshes_reaction(client,db_session,pair):
    s,c,peer,headers = pair
    _,first = await start(client,s,c,headers)
    no = await response_choice(client,s,peer,headers,'decline')
    await post(client,s,headers,'reaction',no)
    step = body(c,await view(client,s,c,headers),casting_id=first['casting_id'])
    await post(client,s,headers,'continue',step)
    yes = await response_choice(client,s,peer,headers)
    await post(client,s,headers,'reaction',yes)
    await post(client,s,headers,'reaction',await response_choice(client,s,c,headers,'decline'))
    await reload(db_session,s,c,peer)
    assert world_tick(s) == 2 and peer.spell_slots['3rd'] == 1
    assert read_gameplay_state(s).adjudication.long_castings[first['casting_id']].phase == 'interrupted'
    changed = await client.post(f'/game/sessions/{s.id}/casting/reaction',headers=headers,
        json={**no,'reaction_type':'counterspell','spell_slot_level':3})
    assert changed.status_code == 409


@pytest.mark.parametrize('invalid',['far','height','wall','blind','invisible','unprepared','hands','plane','missing_position'])
async def test_unqualified_observer_never_gets_a_window_or_spends(client,db_session,pair,invalid):
    s,c,peer,headers = pair
    state = read_gameplay_state(s)
    if invalid == 'far': state.world.physical_scene.positions[peer.id].x = 19
    if invalid == 'height': state.world.physical_scene.positions[peer.id].z = 61
    if invalid == 'wall': state.world.physical_scene.grid_data = {'6_5':'wall'}
    if invalid == 'blind': peer.conditions = ['blinded']
    if invalid == 'invisible': c.conditions = ['invisible']
    if invalid == 'unprepared':
        from services.spell_reference_service import PREPARED_SPELLS_CONFIRMED
        peer.prepared_spells = []
        peer.class_resources = {**(peer.class_resources or {}), PREPARED_SPELLS_CONFIRMED: True}
    if invalid == 'hands': peer.equipment = {'weapons':[{'name':'Dagger','equipped':True}],'shield':{'name':'Shield'}}
    if invalid == 'plane': peer.class_resources = {'current_plane':'ethereal'}
    if invalid == 'missing_position': state.world.physical_scene.positions.pop(peer.id)
    write_gameplay_state(s,state)
    await db_session.commit()
    _,first = await start(client,s,c,headers)
    assert first['phase'] == 'casting' and not first['awaiting_reaction']
    await reload(db_session,peer)
    assert peer.spell_slots == {'3rd':2,'4th':1}


@pytest.mark.parametrize('lost',['slot','hold','geometry'])
async def test_changed_saved_choice_keeps_free_decline(client,db_session,pair,lost):
    s,c,peer,headers = pair
    await start(client,s,c,headers)
    yes = await response_choice(client,s,peer,headers)
    await reload(db_session,s,c,peer)
    if lost == 'slot': peer.spell_slots = {}
    if lost == 'hold': c.concentration = None
    if lost == 'geometry':
        state = read_gameplay_state(s); state.world.physical_scene = None; write_gameplay_state(s,state)
    await db_session.commit()
    fresh = await view(client,s,peer,headers)
    assert not fresh['reaction']['options']
    rejected = await client.post(f'/game/sessions/{s.id}/casting/reaction',headers=headers,json=yes)
    assert rejected.status_code == 409
    result = await post(client,s,headers,'reaction',await response_choice(client,s,peer,headers,'decline'))
    assert not result['awaiting_reaction']
    await reload(db_session,s)
    assert world_tick(s) == 1 and not budget(s).used


async def test_waiting_window_blocks_time_and_other_cast_but_caster_can_cancel(client,db_session,pair):
    from services.exploration_interval_service import advance_exploration_interval
    from fastapi import HTTPException
    s,c,peer,headers = pair
    original,first = await start(client,s,c,headers)
    step = body(c,await view(client,s,c,headers),casting_id=first['casting_id'])
    rejected = await client.post(f'/game/sessions/{s.id}/casting/continue',headers=headers,json=step)
    assert rejected.status_code == 409
    await db_session.refresh(s)
    with pytest.raises(HTTPException,match='反制'):
        await advance_exploration_interval(db_session,s,'illegal-move')
    cancelled = await post(client,s,headers,'cancel',{'request_id':str(uuid4()),'character_id':c.id,'casting_id':first['casting_id']})
    assert cancelled['phase'] == 'interrupted' and not cancelled['awaiting_reaction']
    assert not (await view(client,s,peer,headers))['reaction']
    assert (await post(client,s,headers,'start',original))['phase'] == 'interrupted'


@pytest.mark.parametrize('after',[False,True])
async def test_commit_fault_and_concurrent_original_replay_pay_once(client,db_session,pair,monkeypatch,after):
    s,c,peer,headers = pair
    await start(client,s,c,headers)
    await post(client,s,headers,'reaction',await response_choice(client,s,peer,headers))
    reply = await response_choice(client,s,c,headers)
    real = AsyncSession.commit
    async def fail(db):
        if after: await real(db)
        raise RuntimeError('counter response fault')
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession,'commit',fail)
        with pytest.raises(RuntimeError,match='counter response fault'):
            await post(client,s,headers,'reaction',reply)
    one,two = await asyncio.gather(post(client,s,headers,'reaction',reply),post(client,s,headers,'reaction',reply))
    assert one == two and one['phase'] == 'casting'
    await reload(db_session,s,c,peer)
    assert c.spell_slots['3rd'] == peer.spell_slots['3rd'] == 1 and world_tick(s) == 1


async def test_ai_handoff_declines_ally_interruption_without_spending(client,db_session,pair):
    s,c,peer,headers = pair
    original,_ = await start(client,s,c,headers)
    await control(client,s,peer,headers)
    await reload(db_session,s,peer)
    assert not budget(s).used and peer.spell_slots['3rd'] == 2
    assert not (await post(client,s,headers,'start',original))['awaiting_reaction']


async def test_final_action_waits_for_counter_chain_then_repairs_once(client,db_session,pair):
    s,c,peer,headers = pair
    original,first = await start(client,s,c,headers)
    for index in range(1,10):
        await post(client,s,headers,'reaction',await response_choice(client,s,peer,headers,'decline'))
        step = body(c,await view(client,s,c,headers),casting_id=first['casting_id'])
        result = await post(client,s,headers,'continue',step)
    assert result['phase'] == 'ready' and result['awaiting_reaction']
    await reload(db_session,c)
    assert not broken(c)[0].get('repaired')
    await post(client,s,headers,'reaction',await response_choice(client,s,peer,headers))
    final_request = await response_choice(client,s,c,headers,slot=4)
    final = await post(client,s,headers,'reaction',final_request)
    assert final['phase'] == 'completed'
    assert (await post(client,s,headers,'continue',step))['phase'] == 'completed'
    assert (await post(client,s,headers,'start',original))['phase'] == 'completed'
    assert await post(client,s,headers,'reaction',final_request) == final
    await reload(db_session,s,c)
    assert world_tick(s) == 10 and broken(c)[0]['repaired'] and not broken(c)[1]['repaired']


async def test_two_casts_in_one_interval_share_one_observers_reaction(client,db_session,pair):
    s,c,peer,headers = pair
    equip(peer)
    # Independent physical inventory instances, not two aliases for one key.
    peer.equipment = deepcopy(peer.equipment)
    peer.equipment['gear'][1]['instance_id'] = 'peer-key'
    c.known_spells = c.prepared_spells = []
    peer.known_spells = peer.prepared_spells = []
    await db_session.commit()
    _,one = await start(client,s,c,headers)
    peer_req = body(peer,await view(client,s,peer,headers),spell_name='Mending',
        target={'item_id':'peer-key','break_id':'split'})
    two = await post(client,s,headers,'start',peer_req)
    await reload(db_session,s,c,peer)
    observer = await companion(db_session,s,c)
    observer.user_id, observer.is_player = s.user_id, True
    counter(observer)
    s.game_state = {**s.game_state,'companion_ids':[peer.id,observer.id]}
    scene(s,c,{peer.id:{'x':6,'y':5},observer.id:{'x':5,'y':6}})
    await db_session.commit()
    result = await post(client,s,headers,'continue',body(c,await view(client,s,c,headers),casting_id=one['casting_id']))
    assert result['awaiting_reaction']
    selected = await response_choice(client,s,observer,headers)
    assert selected['casting_id'] == two['casting_id']  # Passive caster's paid action was queued first.
    await post(client,s,headers,'reaction',selected)
    await reload(db_session,s,observer)
    ledger = read_gameplay_state(s).adjudication.long_castings
    assert ledger[two['casting_id']].phase == 'interrupted'
    assert ledger[one['casting_id']].phase == 'casting' and ledger[one['casting_id']].counter_window is None
    assert ledger[one['casting_id']].credited_rounds == 3 and world_tick(s) == 3
    assert observer.spell_slots['3rd'] == 1 and budget(s).used == [observer.id]


@pytest.mark.parametrize('private',[False,True])
async def test_known_world_enemy_can_counter_and_visibility_controls_defence(client,db_session,pair,private):
    from schemas.gameplay import WorldEntity, FactVisibility
    from services.world_state_service import current_location_id
    s,c,peer,headers = pair
    peer.known_spells = peer.prepared_spells = []
    enemy = {'id':'observer-enemy','source_monster_id':'mage','name':'对方法师','hp_current':10,
        'known_spells':['Counterspell'],'prepared_spells':['Counterspell'],'spell_slots':{'3rd':1},
        'char_class':'Wizard','conditions':[],'equipment':{},'class_resources':{},
        'derived':{'spell_ability':'int','ability_modifiers':{'int':3}}}
    s.game_state = {**s.game_state,'enemies':[enemy]}
    state = read_gameplay_state(s)
    state.world.entities['mage'] = WorldEntity(id='mage',kind='npc',name='对方法师',
        location_id=current_location_id(s),visibility=FactVisibility(scope='dm' if private else 'party'))
    write_gameplay_state(s,state)
    scene(s,c,{peer.id:{'x':6,'y':5},'mage':{'x':5,'y':7}})
    await db_session.commit()
    original,first = await start(client,s,c,headers)
    assert first['awaiting_reaction'] == (not private)
    if not private:
        await control(client,s,c,headers)
        await control(client,s,c,headers,'human')
        assert not (await post(client,s,headers,'start',original))['awaiting_reaction']
    else:
        assert first['phase'] == 'interrupted'
    await reload(db_session,s,c)
    assert s.game_state['enemies'][0]['spell_slots']['3rd'] == 0
    assert c.spell_slots['3rd'] == (2 if private else 1) and world_tick(s) == 1


async def test_reaction_budget_survives_entering_combat_until_actual_turn_start(client,db_session,pair):
    from models import CombatState
    from services.long_casting_clock_service import enter_combat_clock
    from services.combat_turn_state_service import get_turn_state
    s,c,peer,headers = pair
    _,first = await start(client,s,c,headers)
    await post(client,s,headers,'reaction',await response_choice(client,s,peer,headers))
    await post(client,s,headers,'reaction',await response_choice(client,s,c,headers))
    await reload(db_session,s)
    combat = CombatState(id='reaction-budget-board',session_id=s.id,round_number=1,current_turn_index=0,
        turn_order=[{'character_id':c.id},{'character_id':peer.id}],turn_states={})
    db_session.add(combat)
    s.combat_active = True
    enter_combat_clock(s,combat)
    await db_session.commit()
    assert not get_turn_state(combat,c.id)['reaction_used']  # First actual turn begins now.
    assert get_turn_state(combat,peer.id)['reaction_used']
    assert world_tick(s) == 1


async def test_timed_activity_pauses_on_passive_spell_reaction_even_at_final_interval(client,db_session,pair):
    from services.exploration_activity_service import begin_activity, advance_activity
    s,c,peer,headers = pair
    await start(client,s,c,headers)
    await post(client,s,headers,'reaction',await response_choice(client,s,peer,headers,'decline'))
    await reload(db_session,s,c,peer)
    activity = begin_activity(s,peer,request_id='inspect',kind='observation',rounds=1,payload={})
    activity = await advance_activity(db_session,s,activity)
    await db_session.commit()
    assert activity.phase == 'waiting' and activity.elapsed_rounds == activity.required_rounds == 1
    activity = await advance_activity(db_session,s,activity)
    assert activity.phase == 'waiting' and world_tick(s) == 2
    await db_session.commit()
    await post(client,s,headers,'reaction',await response_choice(client,s,peer,headers,'decline'))
    await reload(db_session,s)
    activity = read_gameplay_state(s).adjudication.exploration_activity
    activity = await advance_activity(db_session,s,activity)
    assert activity.phase == 'running' and world_tick(s) == 2


async def test_multiplayer_non_speaker_reacts_and_old_owner_cannot_replay_after_handoff(client,db_session,pair):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    s,c,peer,headers = pair
    guest = User(id=str(uuid4()), username='explore-guest-'+uuid4().hex[:8], password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    peer.user_id = guest.id
    s.is_multiplayer, s.host_user_id, s.room_code = True, s.user_id, 'EC31QA'
    s.game_state = {**s.game_state,'multiplayer':{'game_started':True,'current_speaker_user_id':s.user_id}}
    set_character_control(s,peer,user_id=guest.id)
    db_session.add_all([
        SessionMember(session_id=s.id,user_id=s.user_id,character_id=c.id,role='host',last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id,user_id=guest.id,character_id=peer.id,role='player',last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization':'Bearer '+create_token(guest.id,guest.username)}
    await start(client,s,c,headers)
    assert (await client.get(f'/game/sessions/{s.id}/casting/{peer.id}',headers=headers)).status_code == 403
    req = await response_choice(client,s,peer,guest_headers)
    assert (await client.post(f'/game/sessions/{s.id}/casting/reaction',headers=headers,json=req)).status_code == 403
    await post(client,s,guest_headers,'reaction',req)
    await post(client,s,headers,'reaction',await response_choice(client,s,c,headers,slot=4))
    # Formal controller command: guest gives their character to AI.
    await control(client,s,peer,guest_headers)
    assert (await client.post(f'/game/sessions/{s.id}/casting/reaction',headers=guest_headers,json=req)).status_code == 403
    await reload(db_session,s,c,peer)
    assert world_tick(s) == 1 and c.spell_slots['4th'] == 0 and peer.spell_slots['3rd'] == 1


async def test_final_effect_failure_rolls_back_reaction_and_can_retry_exact_request(client,db_session,pair,monkeypatch):
    import services.long_spell_execution_service as execution
    s,c,peer,headers = pair
    _,first = await start(client,s,c,headers)
    for _ in range(9):
        await post(client,s,headers,'reaction',await response_choice(client,s,peer,headers,'decline'))
        await post(client,s,headers,'continue',body(c,await view(client,s,c,headers),casting_id=first['casting_id']))
    await post(client,s,headers,'reaction',await response_choice(client,s,peer,headers))
    req = await response_choice(client,s,c,headers,slot=4)
    resolve = execution.resolve_long_spell
    async def fail(*args,**kwargs):
        await resolve(*args,**kwargs)
        raise RuntimeError('injected after final repair')
    with monkeypatch.context() as patch:
        patch.setattr(execution,'resolve_long_spell',fail)
        with pytest.raises(RuntimeError,match='injected after final repair'):
            await post(client,s,headers,'reaction',req)
    await reload(db_session,s,c,peer)
    assert world_tick(s) == 10 and not broken(c)[0].get('repaired')
    assert c.spell_slots['4th'] == 1 and peer.spell_slots['3rd'] == 1
    assert budget(s).used == [peer.id]
    assert (await view(client,s,c,headers))['reaction']['pending_reaction_id'] == req['pending_reaction_id']
    final = await post(client,s,headers,'reaction',req)
    assert final['phase'] == 'completed'
    assert await post(client,s,headers,'reaction',req) == final
    await reload(db_session,s,c)
    assert broken(c)[0]['repaired'] and c.spell_slots['4th'] == 0 and world_tick(s) == 10


@pytest.mark.parametrize('invalid',['hidden','unknown_identity'])
async def test_enemy_actor_id_cannot_borrow_an_unvalidated_world_position(client,db_session,pair,invalid):
    from schemas.gameplay import WorldEntity
    from services.world_state_service import current_location_id
    s,c,peer,headers = pair
    peer.known_spells = peer.prepared_spells = []
    enemy = {'id':'mage','source_monster_id':'missing' if invalid=='unknown_identity' else 'mage',
        'name':'对方法师','hp_current':10,'known_spells':['Counterspell'],'prepared_spells':['Counterspell'],
        'spell_slots':{'3rd':1},'char_class':'Wizard','conditions':[],'equipment':{},'class_resources':{},'derived':{}}
    s.game_state = {**s.game_state,'enemies':[enemy]}
    state = read_gameplay_state(s)
    state.world.entities['mage'] = WorldEntity(id='mage',kind='npc',name='世界法师',
        location_id=current_location_id(s),state={'hidden':invalid=='hidden'})
    write_gameplay_state(s,state)
    scene(s,c,{peer.id:{'x':6,'y':5},'mage':{'x':5,'y':7}})
    await db_session.commit()
    _,first = await start(client,s,c,headers)
    assert not first['awaiting_reaction'] and first['phase']=='casting'
    await reload(db_session,s,c)
    assert s.game_state['enemies'][0]['spell_slots']['3rd']==1 and not budget(s).used
