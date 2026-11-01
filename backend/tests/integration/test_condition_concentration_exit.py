"""Manual incapacity owns its concentration exit and saved return consequences."""
from copy import deepcopy
from uuid import uuid4
import asyncio
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.orm.attributes import flag_modified

from services.combat_concentration_effect_service import set_concentration_with_cleanup, track_concentration_condition
from services.concentration_identity_service import INSTANCE_KEY
from services.combat_turn_state_service import DEFAULT_TURN_STATE
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_banishment_return_hazards import (  # noqa: F401
    turn_hazard_battle, hazard_battle, add_passenger, choice,
)

pytestmark = pytest.mark.integration


def request(entity_id, combat, *, enemy=False):
    return {'entity_id': entity_id, 'is_enemy': enemy, 'condition': 'stunned', 'rounds': 3,
        'combat_id': combat.id, 'request_id': str(uuid4())}


@pytest.mark.parametrize('enemy', [False, True])
@pytest.mark.parametrize('ready', [False, True])
async def test_manual_incapacity_ends_cast_and_replay_preserves_later_cast(client, db_session, fighter_battle, enemy, ready):
    from services.combat_ready_action_service import build_ready_spell_payload
    s, hero, combat, headers = fighter_battle
    enemies = deepcopy(s.game_state['enemies'])
    target = enemies[0] if enemy else hero
    identity = str(target['id']) if enemy else hero.id
    name = '准备法术: 魔法飞弹' if ready else 'Web'
    if enemy: target.update(concentration=name, conditions=[], class_resources={})
    else: await set_concentration_with_cleanup(db_session, s, hero, name)
    if ready:
        combat.turn_states = {identity: {**DEFAULT_TURN_STATE, 'ready_action': build_ready_spell_payload(
            actor_id=identity, actor_name='Caster', target_id=hero.id, target_name=hero.name,
            spell_name='魔法飞弹', spell_level=1, slot_already_consumed=True, slot_key='1st',
            slots_remaining=0, concentration_spell_name=name)}}
    else:
        hero.conditions = ['restrained']
        track_concentration_condition(hero, 'restrained', caster_id=identity, spell_name='Web', condition_preexisting=False)
    s.game_state = {**s.game_state, 'enemies': enemies}
    await db_session.commit()
    body=request(identity,combat,enemy=enemy);url=f'/game/combat/{s.id}/condition/add'
    result=await client.post(url,headers=headers,json=body)
    assert result.status_code==200,result.text
    for obj in (s,hero,combat):await db_session.refresh(obj)
    target=s.game_state['enemies'][0] if enemy else hero
    resources=target['class_resources'] if enemy else hero.class_resources
    assert (target['concentration'] if enemy else hero.concentration) is None
    assert resources[INSTANCE_KEY]['spell_name'] is None
    assert result.json()['concentration_ended'] and result.json()['target_state']['concentration'] is None
    assert result.json()['conditions']==['stunned']
    assert INSTANCE_KEY not in result.text
    if ready:
        assert 'ready_action' not in combat.turn_states[identity]
        assert result.json()['ready_action_failed']['reason']=='incapacitated'
        assert not combat.turn_states[identity]['reaction_used']
    else: assert 'restrained' not in hero.conditions
    # Repeated old writes must neither reapply a removed condition nor end a new cast.
    if enemy:
        target['conditions']=[]
        await set_concentration_with_cleanup(db_session,s,target,name,enemies=s.game_state['enemies'])
        s.game_state=deepcopy(s.game_state)
        flag_modified(s, 'game_state')
    else:
        hero.conditions=[]
        await set_concentration_with_cleanup(db_session,s,hero,name)
    await db_session.commit()
    new=deepcopy(s.game_state if enemy else hero.class_resources)
    again=await client.post(url,headers=headers,json=body)
    assert again.status_code==200 and again.json()==result.json(),again.text
    for obj in (s,hero):await db_session.refresh(obj)
    assert (s.game_state if enemy else hero.class_resources)==new
    assert (s.game_state['enemies'][0]['conditions'] if enemy else hero.conditions)==[]


async def stage_return(db,battle,enemy):
    from services.combat_banishment_service import begin_banishment
    s,hero,ward,combat,headers,url=battle
    ward.class_resources={**ward.class_resources,'native_plane':'astral'}
    enemies=deepcopy(s.game_state['enemies'])
    identity='enemy' if enemy else hero.id
    if enemy:enemies[0]['concentration']='Banishment'
    else:await set_concentration_with_cleanup(db,s,hero,'Banishment')
    s.game_state={**s.game_state,'enemies':enemies}
    await begin_banishment(db,session=s,combat=combat,caster_id=identity,target_ids=[ward.id],spell_level=4,cast_id='condition-return')
    await db.commit()
    return request(identity,combat,enemy=enemy)


@pytest.mark.parametrize('enemy',[False,True])
@pytest.mark.parametrize('legacy',[False,True])
async def test_condition_return_wait_replay_and_child_complete(client,db_session,turn_hazard_battle,combat_server_dice,enemy,legacy):
    s,hero,ward,combat,headers,url=turn_hazard_battle
    body=await stage_return(db_session,turn_hazard_battle,enemy)
    if legacy:body.pop('request_id')
    combat_server_dice(d20=[1],damage=[5])
    first=await client.post(url+'/condition/add',headers=headers,json=body)
    assert first.status_code==200 and first.json()['reaction_prompt'],first.text
    assert (await client.post(url+'/condition/add',headers=headers,json=body)).json()==first.json()
    assert (await client.post(url+'/condition/remove',headers=headers,json={**body,'request_id':str(uuid4())})).status_code==409
    answer=choice(ward,combat,first.json()['reaction_prompt'],'decline')
    done=await client.post(url+'/reaction',headers=headers,json=answer)
    assert done.status_code==200 and not done.json()['reaction_prompt'],done.text
    for obj in (s,hero,ward,combat):await db_session.refresh(obj)
    assert ward.hp_current==55 and '_banishment_return_command' not in combat.grid_data
    if not legacy:
        root=await client.post(url+'/condition/add',headers=headers,json=body)
        assert root.status_code==200 and not root.json()['reaction_prompt'],root.text
        assert root.json()['conditions']==['stunned']
        assert root.json()['dice_result']['target_state']==root.json()['target_state']
    assert (await client.post(url+'/reaction',headers=headers,json=answer)).json()==done.json()


@pytest.mark.parametrize('enemy',[False,True])
@pytest.mark.parametrize('after',[False,True])
@pytest.mark.parametrize('stage',['root','child'])
async def test_condition_and_return_commit_faults_are_atomic(client,db_session,turn_hazard_battle,combat_server_dice,monkeypatch,enemy,after,stage):
    from sqlalchemy.ext.asyncio import AsyncSession
    s,hero,ward,combat,headers,url=turn_hazard_battle
    body=await stage_return(db_session,turn_hazard_battle,enemy)
    combat_server_dice(d20=[1],damage=[5])
    path='/condition/add';submitted=body
    if stage=='child':
        first=await client.post(url+path,headers=headers,json=body)
        assert first.status_code==200,first.text
        path='/reaction';submitted=choice(ward,combat,first.json()['reaction_prompt'],'decline')
    original=AsyncSession.commit;calls=[]
    async def fail(db):
        calls.append(True)
        if after:await original(db)
        raise RuntimeError('condition commit fault')
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession,'commit',fail)
        with pytest.raises(RuntimeError,match='condition commit fault'):
            await client.post(url+path,headers=headers,json=submitted)
    assert calls==[True]
    for obj in (s,hero,ward,combat):await db_session.refresh(obj)
    if stage=='root':
        concentration=s.game_state['enemies'][0]['concentration'] if enemy else hero.concentration
        assert (concentration is None) is after
        assert ('_banishment_return_command' in combat.grid_data) is after
    assert ward.hp_current==(55 if stage=='child' and after else 60)
    results=await asyncio.gather(*(client.post(url+path,headers=headers,json=submitted) for _ in range(2)))
    assert results[0].status_code==200 and results[0].json()==results[1].json(),results[0].text
    result=results[0]
    if stage=='root':
        answer=choice(ward,combat,result.json()['reaction_prompt'],'decline')
        result=await client.post(url+'/reaction',headers=headers,json=answer)
    assert result.status_code==200 and not result.json()['pending_save'],result.text
    for obj in (s,hero,ward,combat):await db_session.refresh(obj)
    assert ward.hp_current==55 and ward.class_resources['indomitable_remaining']==2
    assert '_banishment_return_command' not in combat.grid_data
    root=await client.post(url+'/condition/add',headers=headers,json=body)
    assert root.status_code==200 and not root.json()['pending_save'],root.text


@pytest.mark.parametrize('enemy',[False,True])
async def test_removal_receipt_does_not_remove_a_later_condition(client,db_session,fighter_battle,enemy):
    s,hero,combat,headers=fighter_battle
    target=s.game_state['enemies'][0] if enemy else hero
    identity=str(target['id']) if enemy else hero.id
    if enemy:target['conditions']=['stunned'];flag_modified(s,'game_state')
    else:hero.conditions=['stunned']
    await db_session.commit()
    body=request(identity,combat,enemy=enemy);url=f'/game/combat/{s.id}/condition/remove'
    first=await client.post(url,headers=headers,json=body)
    assert first.status_code==200 and first.json()['conditions']==[],first.text
    for obj in (s,hero):await db_session.refresh(obj)
    if enemy:s.game_state['enemies'][0]['conditions']=['stunned'];flag_modified(s,'game_state')
    else:hero.conditions=['stunned']
    await db_session.commit()
    assert (await client.post(url,headers=headers,json=body)).json()==first.json()
    for obj in (s,hero):await db_session.refresh(obj)
    assert (s.game_state['enemies'][0]['conditions'] if enemy else hero.conditions)==['stunned']
    assert (await client.post(url,headers=headers,json={**body,'rounds':4})).status_code==409


async def test_return_prompt_privacy_and_current_controller_recovery(client,db_session,turn_hazard_battle,combat_server_dice,monkeypatch):
    from datetime import datetime
    from api.auth import create_token
    from models import User,SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    s,hero,ward,combat,host_headers,url=turn_hazard_battle
    body=await stage_return(db_session,turn_hazard_battle,False)
    host=s.user_id
    guest=User(id=str(uuid4()),username='condition-controller',password_hash='unused')
    db_session.add(guest);await db_session.flush()
    s.is_multiplayer,s.host_user_id=True,host
    hero.user_id=guest.id
    set_character_control(s,hero,user_id=guest.id);set_character_control(s,ward,user_id=host)
    db_session.add_all([SessionMember(session_id=s.id,user_id=host,role='host',last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id,user_id=guest.id,role='player',character_id=hero.id,last_seen_at=datetime.utcnow())])
    await db_session.commit()
    auth={'Authorization':f'Bearer {create_token(guest.id,guest.username)}'}
    sent=AsyncMock();monkeypatch.setattr(ws_manager,'send_to_user',sent)
    monkeypatch.setattr(ws_manager,'online_users',AsyncMock(return_value=[host,guest.id]))
    combat_server_dice(d20=[1],damage=[5])
    first=await client.post(url+'/condition/add',headers=auth,json=body)
    assert first.status_code==200 and first.json()['pending_save'],first.text
    assert first.json()['reaction_prompt'] is None
    pending=(await client.get(url,headers=host_headers)).json()['turn_states'][ward.id]['pending_indomitable']
    assert pending['pending_reaction_id'] not in first.text
    assert all(pending['pending_reaction_id'] not in str(call.args[2]) for call in sent.await_args_list if call.args[1]==guest.id)
    assert (await client.post(url+'/condition/add',headers=host_headers,json=body)).status_code==403
    assert (await client.post(f'/game/rooms/{s.id}/leave',headers=auth)).status_code==200
    claimed=await client.post(f'/game/rooms/{s.id}/claim-character',headers=host_headers,json={'character_id':hero.id})
    assert claimed.status_code==200,claimed.text
    assert (await client.post(url+'/condition/add',headers=auth,json=body)).status_code==403
    recovered=await client.post(url+'/condition/add',headers=host_headers,json=body)
    assert recovered.status_code==200 and recovered.json()['pending_save'],recovered.text
    done=await client.post(url+'/reaction',headers=host_headers,json=choice(ward,combat,pending,'decline'))
    assert done.status_code==200 and not done.json()['pending_save'],done.text
    final=await client.post(url+'/condition/add',headers=host_headers,json=body)
    assert final.status_code==200 and not final.json()['pending_save'],final.text
    assert all(INSTANCE_KEY not in str(call.args[2]) and '_banishment_return_command' not in str(call.args[2]) for call in sent.await_args_list)


async def test_enemy_receipt_follows_current_ai_driver(client, db_session, fighter_battle):
    from datetime import datetime, timedelta
    from api.auth import create_token
    from models import User, SessionMember
    s, hero, combat, headers = fighter_battle
    guest = User(id=str(uuid4()), username='condition-driver', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    s.is_multiplayer, s.host_user_id = True, s.user_id
    host_member = SessionMember(session_id=s.id, user_id=s.user_id, role='host', last_seen_at=datetime.utcnow())
    guest_member = SessionMember(session_id=s.id, user_id=guest.id, role='player', last_seen_at=datetime.utcnow())
    db_session.add_all([host_member, guest_member])
    await db_session.commit()
    body = request(s.game_state['enemies'][0]['id'], combat, enemy=True)
    url = f'/game/combat/{s.id}/condition/add'
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert (await client.post(url, headers=guest_headers, json=body)).status_code == 403
    host_member.last_seen_at = datetime.utcnow() - timedelta(minutes=10)
    guest_member.last_seen_at = datetime.utcnow()
    await db_session.commit()
    assert (await client.post(url, headers=headers, json=body)).status_code == 403
    recovered = await client.post(url, headers=guest_headers, json=body)
    assert recovered.status_code == 200 and recovered.json() == first.json(), recovered.text


async def test_condition_return_hazard_ready_defense_chain_refreshes_all_receipts(
        client, db_session, turn_hazard_battle, combat_server_dice):
    from services.combat_ready_action_service import build_ready_attack_payload
    s, hero, ward, combat, headers, url = turn_hazard_battle
    body = await stage_return(db_session, turn_hazard_battle, True)
    ward.known_spells, ward.spell_slots = ['Shield'], {'1st': 2}
    ward.derived = {**ward.derived, 'ac': 15}
    combat.turn_states = {hero.id: {**DEFAULT_TURN_STATE, 'action_used': True,
        'ready_action': build_ready_attack_payload(actor_id=hero.id, actor_name=hero.name,
            target_id=ward.id, target_name=ward.name)}}
    await db_session.commit()
    combat_server_dice(d20=[1, 18], damage=[5, 3])
    first = await client.post(url+'/condition/add', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    hazard = choice(ward, combat, first.json()['reaction_prompt'], 'decline')
    second = await client.post(url+'/reaction', headers=headers, json=hazard)
    assert second.status_code == 200 and second.json()['reaction_prompt'], second.text
    launch = choice(hero, combat, second.json()['reaction_prompt'], 'ready_attack')
    third = await client.post(url+'/reaction', headers=headers, json=launch)
    assert third.status_code == 200, third.text
    snapshot = (await client.get(url, headers=headers)).json()
    defense = choice(ward, combat, snapshot['turn_states'][ward.id]['pending_attack_reaction'], 'shield')
    done = await client.post(url+'/reaction', headers=headers, json=defense)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    for obj in (s, hero, ward, combat):
        await db_session.refresh(obj)
    assert ward.hp_current < 55 and ward.spell_slots['1st'] == 1
    assert ward.class_resources['indomitable_remaining'] == 2
    assert combat.turn_states[hero.id]['reaction_used']
    assert '_banishment_return_command' not in combat.grid_data
    state = deepcopy((s.game_state, ward.hp_current, ward.spell_slots, combat.turn_states))
    for path, payload in [('condition/add', body), ('reaction', hazard), ('reaction', launch), ('reaction', defense)]:
        replay = await client.post(url+'/'+path, headers=headers, json=payload)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        if path == 'condition/add':
            assert replay.json()['conditions'] == ['stunned']
            assert replay.json()['dice_result']['target_state'] == replay.json()['target_state']
    for obj in (s, ward, combat):
        await db_session.refresh(obj)
    assert (s.game_state, ward.hp_current, ward.spell_slots, combat.turn_states) == state


@pytest.mark.parametrize('enemy', [False, True])
async def test_immune_receipt_does_not_apply_after_immunity_is_lost(client, db_session, fighter_battle, enemy):
    s, hero, combat, headers = fighter_battle
    target = s.game_state['enemies'][0] if enemy else hero
    identity = target['id'] if enemy else hero.id
    if enemy:
        target['condition_immunities'] = ['stunned']
        target['concentration'] = 'Web'
        flag_modified(s, 'game_state')
    else:
        hero.class_resources = {**hero.class_resources, 'condition_immunities': ['stunned']}
        await set_concentration_with_cleanup(db_session, s, hero, 'Web')
    await db_session.commit()
    revision = s.combat_revision
    body = request(identity, combat, enemy=enemy)
    url = f'/game/combat/{s.id}/condition/add'
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200 and first.json()['immune'], first.text
    for obj in (s, hero):
        await db_session.refresh(obj)
    assert s.combat_revision == revision
    if enemy:
        s.game_state['enemies'][0]['condition_immunities'] = []
        flag_modified(s, 'game_state')
    else:
        hero.class_resources = {**hero.class_resources, 'condition_immunities': []}
    await db_session.commit()
    assert (await client.post(url, headers=headers, json=body)).json() == first.json()
    for obj in (s, hero):
        await db_session.refresh(obj)
    target = s.game_state['enemies'][0] if enemy else hero
    assert (target['conditions'] if enemy else target.conditions) == []
    assert (target['concentration'] if enemy else target.concentration) == 'Web'


async def test_condition_replay_precedes_pending_attack_guard_but_new_edits_cannot_bypass_it(
        client, db_session, fighter_battle, combat_server_dice):
    s, hero, combat, headers = fighter_battle
    body = {**request(hero.id, combat), 'condition': 'prone'}
    url = f'/game/combat/{s.id}'
    first = await client.post(url+'/condition/remove', headers=headers, json=body)
    assert first.status_code == 200, first.text
    combat_server_dice(d20=[18])
    attack = await client.post(url+'/attack-roll', headers=headers, json={
        'combat_id': combat.id, 'entity_id': hero.id, 'expected_turn_token': f'1:0:{hero.id}',
        'request_id': str(uuid4()), 'target_id': 'target', 'action_type': 'melee'})
    assert attack.status_code == 200 and attack.json()['pending_attack_id'], attack.text
    assert (await client.post(url+'/condition/remove', headers=headers, json=body)).json() == first.json()
    for action in ('add', 'remove'):
        result = await client.post(url+'/condition/'+action, headers=headers, json={**body, 'request_id': str(uuid4())})
        assert result.status_code == 409, result.text
    await db_session.refresh(hero)
    assert hero.conditions == []
