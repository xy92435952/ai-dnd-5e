"""Real character/rest/death-save commands; no model, player save or network."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from models import SessionMember
from schemas.gameplay import WorldEvent
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from services.dnd_character_rules import apply_character_damage, apply_character_resurrection
from services.pact_tome_service import grant, record, has_book, names
from services.pact_tome_lifecycle_service import PENDING
from services.state_revision_service import commit_revisioned
from tests.integration.test_pact_tome_learning import warlock
from tests.integration.test_third_caster_endpoints import created_knight  # noqa: F401
from tests.integration.test_weapon_bond_endpoints import request_body
from tests.integration.test_authoritative_combat_death_saves import dying_battle  # noqa: F401
from tests.integration.test_exploration_activity_continuation import peer_cast
from tests.integration.test_long_casting_actions import command, request, probe
from tests.integration.test_long_casting_player import player_cast  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def tome(client, db_session, created_knight, sample_session):
    c, h, _ = await warlock(client, db_session, created_knight, ['Fire Bolt', 'Sacred Flame', 'Mending'])
    c.session_id = sample_session.id
    sample_session.player_character_id = c.id
    book = next(deepcopy(i) for i in c.equipment['gear'] if isinstance(i, dict) and i.get('pact_tome_owner'))
    c.equipment = {'gear':[]}
    await db_session.commit()
    return c, sample_session, h, book


async def replacement(client, c, h, **kwargs):
    body = await request_body(client, c, h, book_id=record(c).book_id, **kwargs)
    url = f'/characters/{c.id}/pact-tome/replacement'
    result = await client.post(url, headers=h, json=body)
    return result, url, body


@pytest.mark.parametrize('multiplayer', [False, True])
async def test_independent_hour_destroys_old_ground_book_once(client, db_session, tome, sample_user, multiplayer):
    c, s, h, book = tome
    if multiplayer:
        s.is_multiplayer, s.host_user_id = True, sample_user.id
        db_session.add(SessionMember(session_id=s.id, user_id=sample_user.id, character_id=c.id, role='host'))
    s.game_state = {**s.game_state, 'ground_items':[{'item':book, 'status':'available'}]}
    await db_session.commit()
    slots, ids = deepcopy(c.spell_slots), record(c).spell_ids
    body = await request_body(client, c, h, book_id=book['instance_id'])
    url = f'/characters/{c.id}/pact-tome/replacement'
    a,b = await asyncio.gather(*(client.post(url, headers=h, json=body) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text,b.text)
    assert a.json() == b.json() and a.json()['elapsed_seconds'] == 3600
    await db_session.refresh(c); await db_session.refresh(s)
    assert has_book(c) and record(c).book_id != book['instance_id'] and record(c).spell_ids == ids
    assert c.spell_slots == slots and len(c.equipment['gear']) == 1 and world_tick(s) == 600
    assert s.game_state['ground_items'][0]['item']['destroyed']
    # Neither a new ceremony nor an old request can produce another copy.
    denied,_,_ = await replacement(client,c,h)
    assert denied.status_code == 409
    assert (await client.post(url,headers=h,json=body)).json() == a.json()


@pytest.mark.parametrize('rest_type,at', [('short',None),('long',30),('long',60),('long',61),('long',120),('long',None)])
async def test_rest_first_hour_and_later_interruption(client, db_session, tome, sample_character, rest_type, at):
    c,s,h,book = tome
    sample_character.equipment = {'gear':[book]}
    c.hp_current = 1
    if at:
        state = read_gameplay_state(s)
        state.world.events['ambush'] = WorldEvent(id='ambush',due_minute=at,description='Ambush',interrupts_rest=True)
        write_gameplay_state(s,state)
    await db_session.commit()
    first,_,_ = await replacement(client,c,h,mode='during_rest')
    assert first.status_code == 200 and first.json()['status'] == 'scheduled', first.text
    await db_session.refresh(s); assert world_tick(s) == 0
    url = f'/game/sessions/{s.id}/rest?rest_type={rest_type}'
    body = {'request_id':str(uuid4())}
    done = await client.post(url,headers=h,json=body)
    assert done.status_code == 200,done.text
    member = next(x for x in done.json()['characters'] if x['character_id'] == c.id)
    expected = at is None or at > 60
    assert member['pact_tome_replacement']['status'] == ('completed' if expected else 'interrupted')
    assert member['pact_tome_replacement']['resolved_at_minute'] == min(at or 480,60)
    await db_session.refresh(c); await db_session.refresh(sample_character)
    assert has_book(c) is expected and PENDING not in c.class_resources
    assert bool(sample_character.equipment['gear'][0].get('destroyed')) is expected
    if at: assert c.hp_current == 1
    assert (await client.post(url,headers=h,json=body)).json() == done.json()


@pytest.mark.parametrize('phase',['before','after'])
async def test_rest_replacement_fault_is_atomic(client, db_session, tome, monkeypatch, phase):
    c,s,h,book=tome
    first,_,_=await replacement(client,c,h,mode='during_rest')
    assert first.status_code==200
    original=AsyncSession.commit
    faulted=False
    async def fault(db):
        nonlocal faulted
        if not faulted:
            faulted=True
            if phase=='after': await original(db)
            raise HTTPException(503,'replacement acceptance fault')
        await original(db)
    monkeypatch.setattr(AsyncSession,'commit',fault)
    url=f'/game/sessions/{s.id}/rest?rest_type=short'; body={'request_id':str(uuid4())}
    assert (await client.post(url,headers=h,json=body)).status_code==503
    done=await client.post(url,headers=h,json=body)
    assert done.status_code==200,done.text
    await db_session.refresh(c); await db_session.refresh(s)
    assert len(c.equipment['gear'])==1 and world_tick(s)==600 and has_book(c)


@pytest.mark.parametrize('cause',['cancel','returned','scene','incapacitated','death'])
async def test_waiting_ritual_stops_without_later_rest_revival(client,db_session,tome,cause):
    c,s,h,book=tome
    peer,cast=await peer_cast(db_session,s,c)
    first,url,body=await replacement(client,c,h)
    assert first.status_code==200,first.text
    assert first.json()['pending_activity']['remaining_seconds']==3552
    private=(await client.get(f'/characters/{c.id}',headers=h)).json()['pending_activity_command']
    assert private['path']=='pact-tome/replacement' and private['body']['book_id']==book['instance_id']
    await db_session.refresh(c); await db_session.refresh(s)
    if cause=='cancel':
        done=await client.post(f'/characters/{c.id}/activity/cancel',headers=h,json={'activity_id':first.json()['pending_activity']['id']})
    else:
        if cause=='returned': c.equipment={'gear':[book]}
        elif cause=='scene': s.current_scene='Elsewhere'
        elif cause=='incapacitated': c.conditions=['stunned']
        else: apply_character_damage(c,1000)
        await db_session.commit()
        done=await client.post(url,headers=h,json=body)
    assert done.status_code==200 and done.json()['status']=='interrupted',done.text
    await db_session.refresh(c); await db_session.refresh(s)
    assert record(c).book_id==book['instance_id'] and PENDING not in c.class_resources
    assert world_tick(s)==10
    apply_character_resurrection(c); c.conditions=[]
    await db_session.commit()
    rest=await client.post(f'/game/sessions/{s.id}/rest?rest_type=short',headers=h,json={'request_id':str(uuid4())})
    assert rest.status_code==200,rest.text
    await db_session.refresh(c)
    assert record(c).book_id==book['instance_id']
    assert (await client.post(url,headers=h,json=body)).json()['status']=='interrupted'


@pytest.mark.parametrize('ai',[False,True])
async def test_pending_peer_resolution_resumes_original_hour(client,db_session,tome,ai):
    c,s,h,book=tome
    if ai:
        from services.character_control_service import set_character_control
        set_character_control(s,c,user_id=None)
        await db_session.commit()
    peer,cast=await peer_cast(db_session,s,c)
    first,url,body=await replacement(client,c,h)
    assert first.status_code==200,first.text
    await db_session.refresh(s)
    assert (await client.post(url,headers=h,json={**body,'mode':'during_rest'})).status_code==409
    assert (await client.post(url,headers=h,json=body)).json()['pending_activity']==first.json()['pending_activity']
    await command(db_session,s,request(s,peer,cast),resolve=probe)
    done=await client.post(url,headers=h,json=body)
    assert done.status_code==200 and done.json()['status']=='completed',done.text
    await db_session.refresh(c); await db_session.refresh(s)
    assert has_book(c) and world_tick(s)==602 and done.json()['elapsed_seconds']==3600


@pytest.mark.parametrize('location',['self','holder','ground','merchant','enemy'])
async def test_damage_death_ashes_live_item_and_resurrection_does_not_restore_it(db_session,tome,sample_character,location):
    c,s,_,book=tome
    if location=='self': c.equipment={'gear':[book]}
    elif location=='holder': sample_character.equipment={'gear':[book]}
    elif location=='enemy': s.game_state={**s.game_state,'enemies':[{'id':'enemy','equipment':{'gear':[book]}}]}
    else: s.game_state={**s.game_state, 'ground_items' if location=='ground' else 'world_weapon_locations':[{'item':book,'status':'available'}]}
    await db_session.commit()
    apply_character_damage(c,1000)
    assert record(c).book_state=='ash' and names(c)==[]
    apply_character_resurrection(c)
    assert not has_book(c)
    await commit_revisioned(db_session,s,session_changed=False,combat_changed=True)
    await db_session.refresh(c); await db_session.refresh(sample_character); await db_session.refresh(s)
    actual = (c.equipment['gear'][0] if location=='self' else sample_character.equipment['gear'][0] if location=='holder'
        else s.game_state['enemies'][0]['equipment']['gear'][0] if location=='enemy'
        else s.game_state['ground_items' if location=='ground' else 'world_weapon_locations'][0]['item'])
    assert actual['destroyed'] and actual['name']=='影之书的灰烬' and actual['instance_id']==book['instance_id']
    assert not has_book(c) and s.session_revision>=1


@pytest.mark.parametrize('roll,expected',[(1,True),(5,True),(12,False),(20,False)])
async def test_real_death_save_distinguishes_dead_from_downed(client,db_session,dying_battle,combat_server_dice,roll,expected):
    s,c,combat,h,body=dying_battle
    c.char_class,c.level='Warlock',3
    grant(c,['Fire Bolt','Sacred Flame','Mending'])
    c.death_saves={'successes':0,'failures':2,'stable':False}
    await db_session.commit()
    combat_server_dice(d20=[roll])
    url=f'/game/combat/{s.id}/death-save'
    result=await client.post(url,headers=h,json=body)
    assert result.status_code==200,result.text
    await db_session.refresh(c)
    assert (record(c).book_state=='ash') is expected
    assert has_book(c) is not expected
    assert (await client.post(url,headers=h,json=body)).json()==result.json()


async def test_cancel_schedule_and_new_revision_do_not_consume_time(client,db_session,tome):
    c,s,h,book=tome
    first,_,_=await replacement(client,c,h,mode='during_rest')
    assert first.status_code==200
    cancel,_,_=await replacement(client,c,h,mode='cancel')
    assert cancel.status_code==200,cancel.text
    await db_session.refresh(c); await db_session.refresh(s)
    assert PENDING not in c.class_resources and world_tick(s)==0


@pytest.mark.parametrize('problem',['unbound','stale','wrong_book','not_warlock','combat','returned','stranger'])
async def test_replacement_rejects_invalid_current_state_without_time(client,db_session,tome,problem):
    c,s,h,book=tome
    body=await request_body(client,c,h,book_id=record(c).book_id)
    if problem=='unbound': c.session_id=None
    elif problem=='stale': body['expected_session_revision']=999
    elif problem=='wrong_book': body['book_id']='wrong'
    elif problem=='not_warlock': c.char_class='Fighter'
    elif problem=='combat': s.combat_active=True
    elif problem=='returned': c.equipment={'gear':[book]}
    else:
        from models import User
        from api.auth import create_token
        stranger=User(id=str(uuid4()),username='replacement-stranger',password_hash='unused')
        db_session.add(stranger)
        h={'Authorization':'Bearer '+create_token(stranger.id,stranger.username)}
    await db_session.commit()
    before=deepcopy(c.equipment),deepcopy(c.class_resources)
    r=await client.post(f'/characters/{c.id}/pact-tome/replacement',headers=h,json=body)
    assert r.status_code==(403 if problem=='stranger' else 409),r.text
    await db_session.refresh(c); await db_session.refresh(s)
    assert (c.equipment,c.class_resources)==before and world_tick(s)==0


@pytest.mark.parametrize('decision',['agree','cancel'])
async def test_two_humans_rest_consent_does_not_advance_or_create_a_book(client,db_session,tome,sample_user,decision):
    from datetime import datetime
    from api.auth import create_token
    from models import User
    from services.character_control_service import set_character_control
    from tests.integration.test_long_casting_clock import companion
    c,s,h,book=tome
    peer=await companion(db_session,s,c)
    guest=User(id=str(uuid4()),username='tome-consent',password_hash='unused')
    db_session.add(guest); await db_session.flush()
    s.is_multiplayer,s.host_user_id=True,sample_user.id
    set_character_control(s,peer,user_id=guest.id)
    db_session.add_all([SessionMember(session_id=s.id,user_id=sample_user.id,character_id=c.id,role='host',last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id,user_id=guest.id,character_id=peer.id,role='player',last_seen_at=datetime.utcnow())])
    await db_session.commit()
    r,_,_=await replacement(client,c,h,mode='during_rest'); assert r.status_code==200,r.text
    url=f'/game/sessions/{s.id}/rest?rest_type=short'; rest_id=str(uuid4())
    proposed=await client.post(url,headers=h,json={'request_id':rest_id})
    assert proposed.status_code==200 and proposed.json()['status']=='awaiting_consent',proposed.text
    await db_session.refresh(c); await db_session.refresh(s)
    assert not has_book(c) and world_tick(s)==0 and c.class_resources.get(PENDING)
    result=await client.post(url,headers={'Authorization':'Bearer '+create_token(guest.id,guest.username)},
        json={'proposal_id':rest_id,'decision':decision})
    assert result.status_code==200,result.text
    await db_session.refresh(c); await db_session.refresh(s)
    assert has_book(c) is (decision=='agree')
    assert world_tick(s)==(600 if decision=='agree' else 0)
    assert bool(c.class_resources.get(PENDING)) is (decision=='cancel')


async def test_formal_leave_claim_resumes_original_pending_ceremony(client,db_session,tome,sample_user):
    from datetime import datetime
    from api.auth import create_token
    from models import User
    c,s,h,book=tome
    peer,cast=await peer_cast(db_session,s,c)
    host=User(id=str(uuid4()),username='tome-lifecycle-host',password_hash='unused')
    db_session.add(host); await db_session.flush()
    s.is_multiplayer,s.host_user_id,s.room_code=True,host.id,'TOME73'
    db_session.add_all([SessionMember(session_id=s.id,user_id=host.id,role='host',last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id,user_id=sample_user.id,character_id=c.id,role='player',last_seen_at=datetime.utcnow())])
    s.game_state={**s.game_state,'multiplayer':{'game_started':True,'current_speaker_user_id':sample_user.id}}
    await db_session.commit()
    first,url,body=await replacement(client,c,h)
    assert first.status_code==200,first.text
    assert first.json()['pending_activity']
    host_h={'Authorization':'Bearer '+create_token(host.id,host.username)}
    assert (await client.post(f'/game/rooms/{s.id}/leave',headers=h)).status_code==200
    claimed=await client.post(f'/game/rooms/{s.id}/claim-character',headers=host_h,json={'character_id':c.id})
    assert claimed.status_code==200,claimed.text
    assert (await client.post(url,headers=h,json=body)).status_code==403
    private=(await client.get(f'/characters/{c.id}',headers=host_h)).json()['pending_activity_command']
    assert private['body']['request_id']==body['request_id']
    public=await client.get(f'/game/sessions/{s.id}',headers=host_h)
    assert 'original_command' not in public.text and 'fingerprint' not in public.text
    await db_session.refresh(s)
    await command(db_session,s,request(s,peer,cast),resolve=probe,user_id=host.id)
    result=await client.post(url,headers=host_h,json=private['body'])
    assert result.status_code==200 and result.json()['status']=='completed',result.text
    assert (await client.post(url,headers=h,json=body)).status_code==403
    assert (await client.post(url,headers=host_h,json=body)).json()==result.json()


@pytest.mark.parametrize('fault_stage',['before','after'])
async def test_death_save_and_foreign_book_ash_commit_together(client,db_session,dying_battle,sample_character,combat_server_dice,monkeypatch,fault_stage):
    s,c,combat,h,body=dying_battle
    c.char_class,c.level='Warlock',3
    grant(c,['Fire Bolt','Sacred Flame','Mending'])
    book=deepcopy(next(i for i in c.equipment['gear'] if isinstance(i,dict) and i.get('pact_tome_owner')))
    c.equipment={'gear':[]}; c.death_saves={'successes':0,'failures':2,'stable':False}
    s.game_state={**s.game_state,'ground_items':[{'item':book,'status':'available'}]}
    await db_session.commit()
    combat_server_dice(d20=[5])
    original=AsyncSession.commit; faulted=False
    async def fault(db):
        nonlocal faulted
        if not faulted:
            faulted=True
            if fault_stage=='after': await original(db)
            raise HTTPException(503,'death book fault')
        await original(db)
    monkeypatch.setattr(AsyncSession,'commit',fault)
    url=f'/game/combat/{s.id}/death-save'
    assert (await client.post(url,headers=h,json=body)).status_code==503
    await db_session.refresh(c); await db_session.refresh(s)
    if fault_stage=='before':
        assert c.death_saves['failures']==2 and not s.game_state['ground_items'][0]['item'].get('destroyed')
    result=await client.post(url,headers=h,json=body)
    assert result.status_code==200 and result.json()['outcome']=='dead',result.text
    await db_session.refresh(c); await db_session.refresh(s)
    assert record(c).book_state=='ash' and s.game_state['ground_items'][0]['item']['name']=='影之书的灰烬'
    assert (await client.post(url,headers=h,json=body)).json()==result.json()


async def test_real_mending_peer_finishes_before_ritual_continues(client,db_session,player_cast,created_knight):
    from tests.integration.test_long_casting_player import start,view,body,post
    from tests.integration.test_mending_executor import broken
    s,mender,h=player_cast
    c,_,_=await warlock(client,db_session,created_knight,['Fire Bolt','Sacred Flame','Mending'])
    c.session_id=s.id; c.is_player=False; c.equipment={'gear':[]}
    s.game_state={**s.game_state,'companion_ids':[c.id]}
    await db_session.commit()
    original,cast=await start(client,s,mender,h)
    first,url,intent=await replacement(client,c,h)
    assert first.status_code==200 and first.json()['elapsed_seconds']==54,first.text
    await db_session.refresh(s); await db_session.refresh(mender)
    assert world_tick(s)==10 and not broken(mender)[0].get('repaired')
    completed=await post(client,s,h,'continue',body(mender,await view(client,s,mender,h),casting_id=cast['casting_id']))
    assert completed['phase']=='completed'
    await db_session.refresh(s); await db_session.refresh(mender)
    assert world_tick(s)==10 and broken(mender)[0]['repaired']
    done=await client.post(url,headers=h,json=intent)
    assert done.status_code==200 and done.json()['status']=='completed',done.text
    await db_session.refresh(s); await db_session.refresh(c)
    assert has_book(c) and world_tick(s)==601
    assert (await post(client,s,h,'start',original))['phase']=='completed'


@pytest.mark.parametrize('changed',['travel','stunned','returned'])
async def test_scheduled_ceremony_starts_at_actual_rest_with_current_eligibility(client,db_session,tome,changed):
    c,s,h,book=tome
    scheduled,_,_=await replacement(client,c,h,mode='during_rest')
    assert scheduled.status_code==200
    await db_session.refresh(c); await db_session.refresh(s)
    if changed=='travel': s.current_scene='New camp'
    elif changed=='stunned': c.conditions=['stunned']; c.condition_durations={'stunned':10}
    else: c.equipment={'gear':[book]}
    await db_session.commit()
    result=await client.post(f'/game/sessions/{s.id}/rest?rest_type=short',headers=h,json={'request_id':str(uuid4())})
    assert result.status_code==200,result.text
    member=next(x for x in result.json()['characters'] if x['character_id']==c.id)
    assert member['pact_tome_replacement']['status']==('completed' if changed=='travel' else 'interrupted')
    await db_session.refresh(c)
    assert (record(c).book_id!=book['instance_id']) is (changed=='travel')
    assert PENDING not in c.class_resources


@pytest.mark.parametrize('stage',['before','after'])
async def test_independent_ceremony_commit_fault_rolls_back_or_replays_everything(client,db_session,tome,monkeypatch,stage):
    c,s,h,book=tome
    s.game_state={**s.game_state,'ground_items':[{'item':book,'status':'available'}]}
    await db_session.commit()
    original=AsyncSession.commit; faulted=False
    async def fault(db):
        nonlocal faulted
        if not faulted:
            faulted=True
            if stage=='after': await original(db)
            raise HTTPException(503,'ritual commit fault')
        await original(db)
    monkeypatch.setattr(AsyncSession,'commit',fault)
    failed,url,body=await replacement(client,c,h)
    assert failed.status_code==503,failed.text
    await db_session.refresh(c); await db_session.refresh(s)
    if stage=='before':
        assert world_tick(s)==0 and not has_book(c) and not s.game_state['ground_items'][0]['item'].get('destroyed')
    done=await client.post(url,headers=h,json=body)
    assert done.status_code==200 and done.json()['status']=='completed',done.text
    await db_session.refresh(c); await db_session.refresh(s)
    assert world_tick(s)==600 and len(c.equipment['gear'])==1 and has_book(c)
    assert s.game_state['ground_items'][0]['item']['destroyed']


async def test_selling_a_real_book_keeps_its_identity_until_replacement(client,db_session,tome):
    from tests.integration.test_inventory_endpoints import _command_request
    c,s,h,book=tome
    c.equipment={'gear':[book],'gold':10}
    await db_session.commit()
    sold=await _command_request(client,'post',f'/characters/{c.id}/shop/sell',headers=h,
        json={'item_name':'影之书','item_category':'gear','item_index':0})
    assert sold.status_code==200,sold.text
    await db_session.refresh(c); await db_session.refresh(s)
    assert not has_book(c) and s.game_state['world_weapon_locations'][0]['item']['instance_id']==book['instance_id']
    scheduled,_,_=await replacement(client,c,h,mode='during_rest')
    assert scheduled.status_code==200
    done=await client.post(f'/game/sessions/{s.id}/rest?rest_type=short',headers=h,json={'request_id':str(uuid4())})
    assert done.status_code==200,done.text
    await db_session.refresh(c); await db_session.refresh(s)
    assert has_book(c) and s.game_state['world_weapon_locations'][0]['item']['destroyed']


@pytest.mark.parametrize('value',['invalid-record', ['invalid-record'], {'unexpected':'data'}, {'book_state':'ash'}])
async def test_corrupt_optional_boon_does_not_abort_death_or_other_world_writes(db_session,tome,value):
    c,s,_,book=tome
    c.equipment={'gear':[book]}
    if isinstance(value,dict) and value.get('book_state'):
        value={**value,'book_id':book['instance_id']}
    c.class_resources={**c.class_resources,'pact_tome':value}
    apply_character_damage(c,1000)
    await commit_revisioned(db_session,s,session_changed=True,combat_changed=False)
    await db_session.refresh(c)
    assert c.hp_current==0 and c.death_saves['failures']==3
    assert c.class_resources['pact_tome']==value
    assert not c.equipment['gear'][0].get('destroyed')
