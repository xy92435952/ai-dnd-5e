"""Released Ready spell -> paid defense -> counter chain -> original move."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.combat_move_continuation_service import PENDING_MOVE
from services.combat_ready_spell_hit_service import FRAME
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, choice as defense_choice  # noqa: F401
from tests.integration.test_ready_spell_shield import prepare as prepare_single
from tests.integration.test_ready_scorching_ray import prepare as prepare_rays
from tests.integration.test_long_casting_counterspell import choice, prompt, react
from tests.ready_trigger_helpers import post_with_ready_release
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_battle_master_trip import trip_battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle  # noqa: F401
from tests.integration.test_pushing_indomitable_hazards import pushing_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('fault',['payment','before_commit','after_commit'])
async def test_initial_defense_payment_and_parent_move_are_atomic(client,db_session,ready_defense_battle,
        combat_turn_intent,combat_server_dice,monkeypatch,fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import spell_defense_counterspell_service as defense_service
    s,_,combat,headers,_,ward,peer=ready_defense_battle
    combat_server_dice(d20=[10],damage=[3])
    url,root,source=await prepare_single(client,db_session,ready_defense_battle[:6],combat_turn_intent)
    await post_with_ready_release(client,url,'/move',headers=headers,json=root)
    for obj in (ward,peer,combat): await db_session.refresh(obj)
    p=(await client.get(url,headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    peer.known_spells=peer.prepared_spells=['Counterspell']
    await db_session.commit()
    request=defense_choice(ward,combat,p)
    stage,commit=defense_service.stage_parent,AsyncSession.commit
    async def fail_stage(*args,**kwargs):
        await stage(*args,**kwargs)
        raise RuntimeError('Initial Ready payment fault')
    async def fail_commit(db):
        if fault=='after_commit': await commit(db)
        raise RuntimeError('Initial Ready payment fault')
    monkeypatch.setattr(defense_service,'stage_parent',fail_stage if fault=='payment' else stage)
    monkeypatch.setattr(AsyncSession,'commit',fail_commit if fault!='payment' else commit)
    with pytest.raises(RuntimeError,match='Initial Ready payment fault'):
        await react(client,s,headers,request)
    monkeypatch.setattr(defense_service,'stage_parent',stage)
    monkeypatch.setattr(AsyncSession,'commit',commit)
    for obj in (s,combat,ward): await db_session.refresh(obj)
    assert ward.hp_current==100 and ward.spell_slots['1st']==(2 if fault=='after_commit' else 3)
    assert FRAME in combat.turn_states[source] and PENDING_MOVE in combat.turn_states[ward.id]
    assert len(read_gameplay_state(s).adjudication.instant_counter_windows)==int(fault=='after_commit')
    pending=await react(client,s,headers,request)
    assert pending['pending_counterspell'] and pending['pending_movement']
    done=await react(client,s,headers,choice(peer,combat,await prompt(client,s,peer,headers),'decline'))
    assert not done['pending_movement'] and done['damage']==0
    await db_session.refresh(ward)
    assert ward.spell_slots['1st']==2


async def test_paid_push_resumes_after_ready_defensive_counter(client,db_session,pushing_battle,combat_server_dice):
    from tests.integration.test_pushing_ready_defenses import arm_ready
    from tests.integration.test_pushing_indomitable_hazards import prepare_hit
    s,combat,hero,ward,headers,url,_=pushing_battle
    root=await prepare_hit(client,pushing_battle,combat_server_dice)
    await arm_ready(db_session,pushing_battle,missile=True)
    combat_server_dice(d20=[7],damage=[3])
    initial=(await client.post(url+'/damage-roll',headers=headers,json=root)).json()
    assert initial['pending_movement']
    for obj in (s,combat,ward): await db_session.refresh(obj)
    # A human ally tests a counter during the already-paid push parent.
    peer=Character(id=str(uuid4()),session_id=s.id,user_id=hero.user_id,is_player=False,
        name='Push counter ally',race='Human',char_class='Wizard',level=7,hp_current=100,
        ability_scores=deepcopy(hero.ability_scores),derived={'hp_max':100,'ac':15,'speed':30},
        known_spells=['Counterspell'],prepared_spells=['Counterspell'],spell_slots={'4th':1},
        class_resources={},conditions=[],condition_durations={},equipment={})
    db_session.add(peer)
    s.game_state={**s.game_state,'companion_ids':[*s.game_state['companion_ids'],peer.id]}
    set_character_control(s,peer,user_id=hero.user_id)
    set_character_control(s,ward,user_id=hero.user_id)
    combat.turn_order=[*combat.turn_order,{'character_id':peer.id,'name':peer.name}]
    combat.entity_positions={**combat.entity_positions,peer.id:{'x':10,'y':9}}
    await db_session.commit()
    p=(await client.get(url,headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    defense=defense_choice(ward,combat,p)
    waiting=await react(client,s,headers,defense)
    assert waiting['pending_counterspell'] and waiting['pending_movement']
    for obj in (s,combat): await db_session.refresh(obj)
    from services.ready_spell_defense_counterspell_service import movement_identity
    from services.combat_movement_frame_service import movement_frame
    window=next(iter(read_gameplay_state(s).adjudication.instant_counter_windows.values()))
    context=window.cast_state
    actual=movement_identity(movement_frame(combat,context['movement_owner_id'],context['movement_depth']))
    assert context['movement_parent']==actual
    assert combat.turn_states[context['parent_id']][FRAME]==context['parent_frame']
    counter=choice(peer,combat,await prompt(client,s,peer,headers),spell_slot_level=4)
    done=await react(client,s,headers,counter)
    assert not done['pending_movement'] and done['damage']==12
    final=(await client.post(url+'/damage-roll',headers=headers,json=root)).json()
    assert not final['pending_pushing'] and final['maneuver_effect']['distance_ft']==15
    assert final['damage_roll']==initial['damage_roll'] and final['total_damage']==initial['total_damage']
    assert final['target_state']['position']=={'x':5,'y':9}
    for obj in (ward,hero,combat,peer): await db_session.refresh(obj)
    assert ward.hp_current==100-initial['total_damage']-12
    assert ward.spell_slots['1st']==2 and peer.spell_slots['4th']==0
    assert hero.class_resources['superiority_dice_remaining']==2
    assert combat.turn_states[hero.id]['attacks_made']==1
    assert all(not st.get(PENDING_MOVE) for st in combat.turn_states.values())
    for request in (defense,counter):
        assert not (await react(client,s,headers,request))['pending_movement']


@pytest.fixture
async def ready_defense_battle(db_session, shield_battle):
    s, caster, combat, headers, _, ward = shield_battle
    peer = Character(id=str(uuid4()), session_id=s.id, user_id=caster.user_id, is_player=False,
        name='Counter ally', race='Human', char_class='Wizard', level=7, hp_current=100,
        ability_scores=deepcopy(caster.ability_scores), derived={'hp_max':100,'ac':15,'speed':30},
        known_spells=[], prepared_spells=[], spell_slots={'3rd':1,'4th':1},
        class_resources={}, conditions=[], condition_durations={}, equipment={})
    db_session.add(peer)
    s.game_state = {**s.game_state, 'companion_ids':[ward.id,peer.id]}
    set_character_control(s, peer, user_id=caster.user_id)
    set_character_control(s, ward, user_id=caster.user_id)
    combat.turn_order = [*combat.turn_order, {'character_id':peer.id,'name':peer.name}]
    combat.entity_positions = {**combat.entity_positions, peer.id:{'x':7,'y':6}}
    await db_session.commit()
    return (*shield_battle,peer)


async def begin(client, db, battle, turn_intent, *, source='character', spell='bolt'):
    s, caster, combat, headers, _, ward, peer = battle
    if spell=='rays':
        ward.known_spells=ward.prepared_spells=['Absorb Elements']
        url, root, caster_id = await prepare_rays(client,db,battle[:6],turn_intent,kind=source)
    else:
        url, root, caster_id = await prepare_single(client,db,battle[:6],turn_intent,
            caster_kind=source,missile=spell=='missile')
    moved=await post_with_ready_release(client,url,'/move',headers=headers,json=root)
    assert moved.status_code==200 and moved.json()['pending_movement'],moved.text
    p=(await client.get(url,headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    for obj in (s,caster,combat,ward,peer): await db.refresh(obj)
    paid_slots=deepcopy(caster.spell_slots if source=='character' else s.game_state['enemies'][0]['spell_slots'])
    peer.known_spells=peer.prepared_spells=['Counterspell']
    s.game_state={**s.game_state,'enemies':[*deepcopy(s.game_state['enemies']),
        {'id':'counter-enemy','name':'Counter mage','char_class':'Wizard','level':7,'hp_current':100,
         'known_spells':['Counterspell'],'spell_slots':{'3rd':2},'class_resources':{},'conditions':[],
         'derived':{'hp_max':100,'ac':10,'speed':30,'spell_save_dc':14},'equipment':{}}]}
    combat.turn_order=[*combat.turn_order,{'character_id':'counter-enemy','name':'Counter mage','is_enemy':True}]
    combat.entity_positions={**combat.entity_positions,'counter-enemy':{'x':9,'y':5}}
    await db.commit()
    defense=defense_choice(ward,combat,p,'absorb_elements' if spell=='rays' else 'shield')
    waiting=await react(client,s,headers,defense)
    # The first human may decline a friendly defensive spell before the enemy
    # has its turn in the counter order. A decline does not spend its reaction.
    if (waiting.get('reaction_prompt') or {}).get('caster_id')==ward.id:
        await react(client,s,headers,choice(peer,combat,await prompt(client,s,peer,headers),'decline'))
        waiting=await react(client,s,headers,defense)
    return url,root,caster_id,paid_slots,defense,waiting


@pytest.mark.parametrize('source',['character','enemy'])
@pytest.mark.parametrize('spell',['bolt','missile','rays'])
@pytest.mark.parametrize('reply',['counterspell','decline'])
async def test_ready_defense_restores_paid_release_and_move(client,db_session,ready_defense_battle,
        combat_turn_intent,combat_server_dice,source,spell,reply):
    s,caster,combat,headers,_,ward,peer=ready_defense_battle
    combat_server_dice(d20=[10],damage=[3])
    url,root,caster_id,paid_slots,defense,waiting=await begin(client,db_session,ready_defense_battle,
        combat_turn_intent,source=source,spell=spell)
    assert waiting['pending_counterspell'] and waiting['pending_movement']
    for obj in (s,combat,ward): await db_session.refresh(obj)
    assert ward.hp_current==100 and ward.spell_slots['1st']==2
    assert 'shield_spell' not in ward.conditions and 'absorb_elements' not in ward.class_resources
    assert combat.turn_states[caster_id]['reaction_used'] and FRAME in combat.turn_states[caster_id]
    assert combat.turn_states[ward.id]['movement_used']==1 and combat.current_turn_index==1
    replay_move=await client.post(url+'/move',headers=headers,json=root)
    assert replay_move.status_code==200 and replay_move.json()['pending_movement']
    assert replay_move.json()['reaction_prompt']['trigger']=='spell_cast'
    counter=choice(peer,combat,await prompt(client,s,peer,headers),reply,
        spell_slot_level=4 if reply=='counterspell' else None)
    one,two=await asyncio.gather(*(client.post(url+'/reaction',headers=headers,json=counter) for _ in range(2)))
    assert one.status_code==two.status_code==200,(one.text,two.text)
    assert one.json()==two.json()
    done=one.json()
    assert not done.get('pending_movement') and not done.get('pending_counterspell')
    damage=done['movement_result']['ready_action_results'][-1]['damage']
    if spell=='rays':
        summary=done['movement_result']['ready_action_results'][-1]['narration']
        assert '吸收元素' in summary and '施放护盾术' not in summary
    expected=(9 if spell=='rays' else 0) if reply=='counterspell' else (18 if spell=='rays' else 12 if spell=='missile' else 6)
    assert damage==expected
    for obj in (s,caster,combat,ward,peer): await db_session.refresh(obj)
    assert ward.hp_current==100-expected and ward.spell_slots['1st']==2
    assert peer.spell_slots['4th']==int(reply!='counterspell')
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    assert not combat.turn_states[caster_id].get(FRAME) and not combat.turn_states[ward.id].get(PENDING_MOVE)
    assert combat.entity_positions[ward.id]=={'x':7,'y':5} and combat.turn_states[ward.id]['movement_used']==1
    assert combat.current_turn_index==1
    assert (caster.spell_slots if source=='character' else s.game_state['enemies'][0]['spell_slots'])==paid_slots
    for request in (defense,counter):
        replay=await react(client,s,headers,request)
        assert not replay.get('pending_movement') and replay['movement_result']==done['movement_result']
    final=await client.post(url+'/move',headers=headers,json=root)
    assert final.status_code==200 and not final.json()['pending_movement'],final.text


@pytest.mark.parametrize('fault',['effect','before_commit','after_commit'])
async def test_counter_failure_does_not_partly_finish_ready_or_move(client,db_session,ready_defense_battle,
        combat_turn_intent,combat_server_dice,monkeypatch,fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import combat_ready_spell_hit_service as leaf
    s,_,combat,headers,_,ward,peer=ready_defense_battle
    combat_server_dice(d20=[10],damage=[3])
    url,root,source,_,defense,_=await begin(client,db_session,ready_defense_battle,combat_turn_intent,spell='missile')
    request=choice(peer,combat,await prompt(client,s,peer,headers),spell_slot_level=4)
    real,commit=leaf.resolve_ready_spell_hit,AsyncSession.commit
    async def fail_effect(*args,**kwargs):
        await real(*args,**kwargs)
        raise RuntimeError('Ready defense fault')
    async def fail_commit(db):
        if fault=='after_commit': await commit(db)
        raise RuntimeError('Ready defense fault')
    monkeypatch.setattr(leaf,'resolve_ready_spell_hit',fail_effect if fault=='effect' else real)
    monkeypatch.setattr(AsyncSession,'commit',fail_commit if fault!='effect' else commit)
    with pytest.raises(RuntimeError,match='Ready defense fault'):
        await react(client,s,headers,request)
    monkeypatch.setattr(leaf,'resolve_ready_spell_hit',real)
    monkeypatch.setattr(AsyncSession,'commit',commit)
    if fault!='after_commit':
        for obj in (s,combat,ward,peer): await db_session.refresh(obj)
        assert ward.hp_current==100 and peer.spell_slots['4th']==1
        assert FRAME in combat.turn_states[source] and PENDING_MOVE in combat.turn_states[ward.id]
        assert read_gameplay_state(s).adjudication.instant_counter_windows
    done=await react(client,s,headers,request)
    assert done['damage']==0 and not done['pending_movement']
    assert not (await react(client,s,headers,defense))['pending_movement']
    assert not (await client.post(url+'/move',headers=headers,json=root)).json()['pending_movement']
    for obj in (combat,ward,peer): await db_session.refresh(obj)
    assert ward.spell_slots['1st']==2 and peer.spell_slots['4th']==0
    assert combat.turn_states[ward.id]['movement_used']==1


@pytest.mark.parametrize('never',[False,True])
async def test_ai_takeover_completes_same_ready_and_move_without_browser(client,db_session,
        ready_defense_battle,combat_turn_intent,combat_server_dice,never):
    from services.character_control_service import reconcile_control_change
    s,_,combat,headers,_,ward,peer=ready_defense_battle
    combat_server_dice(d20=[10],damage=[3])
    _,_,source,_,defense,_=await begin(client,db_session,ready_defense_battle,combat_turn_intent)
    for obj in (s,combat,ward,peer): await db_session.refresh(obj)
    if never: peer.class_resources={'counterspell_policy':'never'}
    set_character_control(s,peer,user_id=None)
    assert await reconcile_control_change(db_session,s)
    await db_session.commit()
    assert ward.hp_current==(94 if never else 100)
    assert peer.spell_slots['3rd']==int(never) and ward.spell_slots['1st']==2
    assert FRAME not in combat.turn_states[source] and PENDING_MOVE not in combat.turn_states[ward.id]


@pytest.mark.parametrize('root_kind,reenter',[('normal',False),('normal',True),('maneuver',False)])
@pytest.mark.parametrize('source_kind',['character','enemy'])
async def test_nested_movement_frames_survive_defensive_counter(client,db_session,maneuver_battle,
        combat_server_dice,root_kind,reenter,source_kind):
    from tests.integration.test_ready_move_defenses import setup_chain
    s,combat,hero,carrier,headers,_,_=maneuver_battle
    url,root,endpoint,ward,source,_,_,damage=await setup_chain(client,db_session,maneuver_battle,
        root_kind=root_kind,caster_kind=source_kind,missile=True,reenter=reenter)
    combat_server_dice(d20=[10],damage=[3])
    pending=await post_with_ready_release(client,url,endpoint,headers=headers,json=root)
    assert pending.status_code==200 and pending.json()['pending_movement'],pending.text
    p=(await client.get(url,headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    for obj in (s,combat,ward): await db_session.refresh(obj)
    peer=Character(id=str(uuid4()),session_id=s.id,user_id=hero.user_id,is_player=False,
        name='Nested counter ally',race='Human',char_class='Wizard',level=7,hp_current=100,
        ability_scores=deepcopy(hero.ability_scores),derived={'hp_max':100,'ac':15,'speed':30},
        known_spells=['Counterspell'],prepared_spells=['Counterspell'],spell_slots={'4th':1},
        class_resources={},conditions=[],condition_durations={},equipment={})
    db_session.add(peer)
    s.game_state={**s.game_state,'companion_ids':[*s.game_state['companion_ids'],peer.id],
        'enemies':[*deepcopy(s.game_state['enemies']),{'id':'nested-counter','name':'Counter mage',
            'char_class':'Wizard','level':7,'hp_current':100,'known_spells':['Counterspell'],
            'spell_slots':{'3rd':2},'class_resources':{},'conditions':[],
            'derived':{'hp_max':100,'ac':10,'speed':30,'spell_save_dc':14},'equipment':{}}]}
    set_character_control(s,peer,user_id=hero.user_id)
    set_character_control(s,ward,user_id=hero.user_id)
    combat.turn_order=[*combat.turn_order,{'character_id':peer.id,'name':peer.name},
        {'character_id':'nested-counter','name':'Counter mage','is_enemy':True}]
    combat.entity_positions={**combat.entity_positions,peer.id:{'x':10,'y':9},'nested-counter':{'x':10,'y':10}}
    await db_session.commit()
    defense=defense_choice(ward,combat,p)
    waiting=await react(client,s,headers,defense)
    if (waiting.get('reaction_prompt') or {}).get('caster_id')==ward.id:
        await react(client,s,headers,choice(peer,combat,await prompt(client,s,peer,headers),'decline'))
    counter=choice(peer,combat,await prompt(client,s,peer,headers),spell_slot_level=4)
    done=await react(client,s,headers,counter)
    assert not done['pending_movement'] and done['damage']==0
    final=await client.post(url+endpoint,headers=headers,json=root)
    assert final.status_code==200 and not final.json()['pending_movement'],final.text
    assert final.json()['entity_positions']==done['entity_positions']
    for request in (defense,counter):
        replay=await react(client,s,headers,request)
        assert not replay['pending_movement'] and replay['entity_positions']==done['entity_positions']
    for obj in (combat,ward,peer): await db_session.refresh(obj)
    assert ward.hp_current==100 and ward.spell_slots['1st']==2 and peer.spell_slots['4th']==0
    assert all(not st.get(PENDING_MOVE) for st in combat.turn_states.values())
    assert FRAME not in combat.turn_states[source]
    assert combat.turn_states[carrier.id]['movement_used']==25
    if root_kind=='normal':
        assert combat.turn_states[hero.id]['movement_used']==2
    else:
        assert not (await client.post(url+'/damage-roll',headers=headers,json=damage)).json()['pending_movement']


@pytest.mark.parametrize('change',['ready','movement','force_end'])
async def test_changed_parent_cannot_replay_old_ready_hit(client,db_session,ready_defense_battle,
        combat_turn_intent,combat_server_dice,change):
    from services.combat_turn_state_service import get_turn_state,save_turn_state
    s,_,combat,headers,_,ward,peer=ready_defense_battle
    combat_server_dice(d20=[10],damage=[3])
    _,_,source,_,defense,_=await begin(client,db_session,ready_defense_battle,combat_turn_intent)
    p=await prompt(client,s,peer,headers)
    for obj in (s,combat): await db_session.refresh(obj)
    if change=='force_end':
        from services.long_casting_clock_service import leave_combat_clock
        await leave_combat_clock(db_session,s,combat)
        s.combat_active=False
    else:
        identity=source if change=='ready' else ward.id
        state=get_turn_state(combat,identity)
        key=FRAME if change=='ready' else PENDING_MOVE
        state[key]={**state[key],'replacement':True}
        save_turn_state(combat,identity,state)
    await db_session.commit()
    if change!='force_end':
        assert not (await prompt(client,s,peer,headers))['options']
        await react(client,s,headers,choice(peer,combat,p,'decline'))
    replay=await react(client,s,headers,defense)
    assert replay['reaction_effect']['cancelled'] and not replay.get('pending_counterspell')
    for obj in (ward,combat): await db_session.refresh(obj)
    assert ward.hp_current==100 and ward.spell_slots['1st']==2
    if change=='ready': assert combat.turn_states[source][FRAME]['replacement']
    if change=='movement': assert combat.turn_states[ward.id][PENDING_MOVE]['replacement']
    assert combat.turn_states[ward.id]['movement_used']==1
    assert not (await react(client,s,headers,defense))['pending_movement']


async def test_current_multiplayer_controller_before_receipt_replay(client,db_session,
        ready_defense_battle,combat_turn_intent,combat_server_dice,sample_user):
    from datetime import datetime
    from api.auth import create_token
    from models import User,SessionMember
    s,caster,combat,headers,_,ward,peer=ready_defense_battle
    combat_server_dice(d20=[10],damage=[3])
    url,_,_,_,defense,_=await begin(client,db_session,ready_defense_battle,combat_turn_intent)
    p=await prompt(client,s,peer,headers)
    for obj in (s,combat,ward,peer): await db_session.refresh(obj)
    guest=User(id=str(uuid4()),username='ready-defense-guest',password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    s.is_multiplayer,s.host_user_id=True,sample_user.id
    db_session.add_all([
        SessionMember(session_id=s.id,user_id=sample_user.id,character_id=caster.id,role='host',last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id,user_id=guest.id,role='player',last_seen_at=datetime.utcnow())])
    set_character_control(s,ward,user_id=guest.id)
    set_character_control(s,peer,user_id=guest.id)
    await db_session.commit()
    guest_headers={'Authorization':f'Bearer {create_token(guest.id,guest.username)}'}
    counter=choice(peer,combat,p,spell_slot_level=4)
    assert p['pending_reaction_id'] not in str((await client.get(url,headers=headers)).json())
    for request in (defense,counter):
        assert (await client.post(url+'/reaction',headers=headers,json=request)).status_code==403
    done=await react(client,s,guest_headers,counter)
    assert not done['pending_movement'] and done['damage']==0
    for request in (defense,counter):
        assert not (await react(client,s,guest_headers,request))['pending_movement']
        assert (await client.post(url+'/reaction',headers=headers,json=request)).status_code==403


async def test_defensive_counter_then_concentration_keeps_receipts_current(client,db_session,
        ready_defense_battle,combat_turn_intent,combat_server_dice):
    from tests.integration.test_ray_concentration import configure_ward,save_prompt,save_choice
    s,_,combat,headers,_,ward,peer=ready_defense_battle
    await configure_ward(db_session,ward)
    combat_server_dice(d20=[15,1],damage=[3])
    url,root,source,_,defense,_=await begin(client,db_session,ready_defense_battle,combat_turn_intent,spell='rays')
    counter=choice(peer,combat,await prompt(client,s,peer,headers),spell_slot_level=4)
    waiting=await react(client,s,headers,counter)
    assert waiting['pending_concentration'] and waiting['pending_movement']
    await db_session.refresh(ward)
    assert ward.hp_current==97
    p=await save_prompt(client,url,headers,ward)
    combat_server_dice(d20=[20,15,20,15,20],damage=[3])
    done=await react(client,s,headers,save_choice(ward,combat,p))
    assert not done['pending_movement'] and done['damage']==9
    for request in (defense,counter):
        replay=await react(client,s,headers,request)
        assert not replay['pending_movement'] and not replay['pending_concentration']
        assert replay['damage']==9 and replay['movement_result']==done['movement_result']
    final=await client.post(url+'/move',headers=headers,json=root)
    assert final.status_code==200 and not final.json()['pending_movement']
    for obj in (ward,combat): await db_session.refresh(obj)
    assert ward.hp_current==91 and ward.class_resources['indomitable_remaining']==2
    assert FRAME not in combat.turn_states[source] and PENDING_MOVE not in combat.turn_states[ward.id]
