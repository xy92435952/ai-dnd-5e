import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from services.combat_spell_effect_service import _apply_condition_to_character
from services.combat_death_save_service import turn_token
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


def affect(hero, caster, condition, d20=1):
    name = 'Confusion' if condition=='confused' else 'Blindness/Deafness'
    _apply_condition_to_character(hero,condition,10,caster_id=caster,spell_name=name,
        spell_level=4,is_concentration=condition=='confused')
    durations=deepcopy(hero.condition_durations)
    durations[condition].update(save_ability='wis',save_dc=15,repeat_save='end_of_turn',end_save_d20=d20)
    hero.condition_durations=durations


async def stage(db, fixture, condition, d20=1, *, same_caster=False):
    session,hero,combat,headers=fixture
    hero.level=13;hero.class_resources={'indomitable_remaining':2}
    affect(hero,'older',condition)
    affect(hero,'older' if same_caster else 'newer',condition,d20)
    await db.commit()
    url=f'/game/combat/{session.id}'
    body={'combat_id':combat.id,'expected_turn_token':turn_token(combat),'request_id':str(uuid4())}
    return session,hero,combat,headers,url,body


def choice(hero,combat,prompt):
    return {'character_id':hero.id,'combat_id':combat.id,'reaction_type':'indomitable',
            'pending_reaction_id':prompt['pending_reaction_id']}


@pytest.mark.parametrize('condition',['blinded','confused'])
async def test_actual_end_turn_success_preserves_covered_source(client,db_session,fighter_battle,condition):
    session,hero,combat,headers,url,body=await stage(db_session,fighter_battle,condition,20)
    first=await client.post(url+'/end-turn',headers=headers,json=body)
    assert first.status_code==200,first.text
    await db_session.refresh(hero);await db_session.refresh(combat)
    assert hero.conditions==[condition]
    assert [r['caster_id'] for r in hero.class_resources['condition_sources'][condition]]==['older']
    assert hero.condition_durations[condition]['duration_rounds']==9
    assert hero.class_resources['indomitable_remaining']==2
    result=first.json()['confusion_end_save'] if condition=='confused' else first.json()['condition_end_saves'][0]
    assert result['ended'] and result['removed_conditions']==[]
    saved=deepcopy((hero.class_resources,hero.condition_durations,combat.turn_states))
    assert (await client.post(url+'/end-turn',headers=headers,json=body)).json()==first.json()
    await db_session.refresh(hero);await db_session.refresh(combat)
    assert saved==(hero.class_resources,hero.condition_durations,combat.turn_states)
    assert '_condition_save_source' not in first.text


@pytest.mark.parametrize('condition,same_caster', [('blinded',False),('blinded',True),('confused',False)])
@pytest.mark.parametrize('enemy_actor', [False, True])
async def test_ai_end_helper_persists_only_original_source_end(db_session,fighter_battle,condition,enemy_actor,same_caster):
    from api.combat.ai_turn_utils import tick_ai_actor_conditions
    from services.combat_spell_effect_service import _apply_condition_to_enemy
    from services.combat_concentration_effect_service import _source_map
    session,hero,combat,_=fighter_battle
    enemies=deepcopy(session.game_state['enemies'])
    actor=enemies[0] if enemy_actor else hero
    for caster in ['older','older' if same_caster else 'newer']:
        if enemy_actor:
            _apply_condition_to_enemy(actor,condition,10,caster_id=caster,
                spell_name='Confusion' if condition=='confused' else 'Blindness/Deafness',
                spell_level=4,is_concentration=condition=='confused')
            actor['condition_durations'][condition].update(save_dc=15,save_ability='wis',end_save_d20=20)
        else:affect(actor,caster,condition,20)
    logs=tick_ai_actor_conditions(session_id=session.id,session=session,combat=combat,
        actor_name='Source test',is_enemy=enemy_actor,enemy=actor if enemy_actor else None,
        character=hero if not enemy_actor else None,enemies=enemies)
    db_session.add_all(logs)
    await db_session.commit()
    await db_session.refresh(session);await db_session.refresh(hero)
    actor=session.game_state['enemies'][0] if enemy_actor else hero
    assert [r['caster_id'] for r in _source_map(actor)[condition]]==['older']
    durations=actor['condition_durations'] if enemy_actor else actor.condition_durations
    assert durations[condition]['duration_rounds']==9
    assert len(logs)==1 and logs[0].dice_result['ended']
    assert '_condition_save_source' not in str(logs[0].dice_result)


@pytest.mark.parametrize('same_caster',[False,True])
async def test_pending_save_follows_current_controller_before_replay(client,db_session,
        fighter_battle,combat_server_dice,same_caster):
    from datetime import datetime
    from models import User,SessionMember
    from api.auth import create_token
    from services.character_control_service import set_character_control
    session,hero,combat,headers,url,body=await stage(db_session,fighter_battle,'blinded',same_caster=same_caster)
    guest=User(id=str(uuid4()),username='repeat-source-guest',password_hash='unused')
    db_session.add(guest);await db_session.flush()
    session.is_multiplayer=True;session.host_user_id=hero.user_id
    db_session.add_all([SessionMember(session_id=session.id,user_id=hero.user_id,
        character_id=hero.id,role='host',last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id,user_id=guest.id,role='player',last_seen_at=datetime.utcnow())])
    await db_session.commit()
    pending=await client.post(url+'/end-turn',headers=headers,json=body)
    assert pending.status_code==200 and pending.json()['pending_save'],pending.text
    request=choice(hero,combat,pending.json()['reaction_prompt'])
    await db_session.refresh(session)
    set_character_control(session,hero,user_id=guest.id)
    await db_session.commit()
    assert (await client.post(url+'/reaction',headers=headers,json=request)).status_code==403
    guest_headers={'Authorization':f'Bearer {create_token(guest.id,guest.username)}'}
    snapshot=await client.get(url,headers=guest_headers)
    assert snapshot.status_code==200 and snapshot.json()['turn_states'][hero.id]['pending_indomitable']
    combat_server_dice(d20=[20],damage=[1])
    done=await client.post(url+'/reaction',headers=guest_headers,json=request)
    assert done.status_code==200,done.text
    assert (await client.post(url+'/reaction',headers=headers,json=request)).status_code==403
    assert (await client.post(url+'/reaction',headers=guest_headers,json=request)).json()==done.json()
    await db_session.refresh(hero)
    assert hero.class_resources['indomitable_remaining']==1
    assert [r['caster_id'] for r in hero.class_resources['condition_sources']['blinded']]==['older']
@pytest.mark.parametrize('condition',['blinded','confused'])
@pytest.mark.parametrize('replace',[False,True])
async def test_pending_reroll_is_bound_to_original_source_and_replays_once(client,db_session,fighter_battle,
        combat_server_dice,condition,replace):
    session,hero,combat,headers,url,body=await stage(db_session,fighter_battle,condition)
    pending=await client.post(url+'/end-turn',headers=headers,json=body)
    assert pending.status_code==200 and pending.json()['pending_save'],pending.text
    request=choice(hero,combat,pending.json()['reaction_prompt'])
    await db_session.refresh(hero)
    if replace:
        affect(hero,'newer',condition,20)
        await db_session.commit()
    combat_server_dice(d20=[20],damage=[1])
    replies=await asyncio.gather(*(client.post(url+'/reaction',headers=headers,json=request) for _ in range(2)))
    assert all(r.status_code==200 for r in replies),[r.text for r in replies]
    assert replies[0].json()==replies[1].json()
    await db_session.refresh(hero);await db_session.refresh(combat)
    assert hero.conditions==[condition]
    assert [r['caster_id'] for r in hero.class_resources['condition_sources'][condition]]==(['older','newer'] if replace else ['older'])
    # Recasting a non-concentration spell preserves the original instance;
    # its pending reroll may end it, without ending the new instance.
    assert hero.class_resources['indomitable_remaining']==(2 if replace and condition=='confused' else 1)
    assert hero.condition_durations[condition]['duration_rounds']==9
    assert not combat.turn_states[hero.id].get('pending_indomitable')
    replay=await client.post(url+'/end-turn',headers=headers,json=body)
    assert replay.status_code==200 and not replay.json().get('pending_save'),replay.text
    snapshot=await client.get(url,headers=headers)
    assert '_condition_save_source' not in snapshot.text and 'condition_instance_id' not in snapshot.text


@pytest.mark.parametrize('after',[False,True])
@pytest.mark.parametrize('same_caster',[False,True])
async def test_source_reroll_commit_failure_is_atomic(client,db_session,fighter_battle,combat_server_dice,monkeypatch,after,same_caster):
    session,hero,combat,headers,url,body=await stage(db_session,fighter_battle,'blinded',same_caster=same_caster)
    original_id = hero.class_resources['condition_sources']['blinded'][0]['condition_instance_id']
    pending=await client.post(url+'/end-turn',headers=headers,json=body)
    assert pending.status_code==200 and pending.json()['pending_save'],pending.text
    request=choice(hero,combat,pending.json()['reaction_prompt'])
    combat_server_dice(d20=[20,20],damage=[1])
    commit=AsyncSession.commit
    async def fail(db):
        if after:await commit(db)
        raise RuntimeError('repeat source commit fault')
    monkeypatch.setattr(AsyncSession,'commit',fail)
    with pytest.raises(RuntimeError,match='repeat source commit fault'):
        await client.post(url+'/reaction',headers=headers,json=request)
    monkeypatch.setattr(AsyncSession,'commit',commit)
    await db_session.refresh(hero)
    assert hero.class_resources['indomitable_remaining']==(1 if after else 2)
    done=await client.post(url+'/reaction',headers=headers,json=request)
    assert done.status_code==200,done.text
    await db_session.refresh(hero);await db_session.refresh(combat)
    assert hero.class_resources['indomitable_remaining']==1
    assert [r['caster_id'] for r in hero.class_resources['condition_sources']['blinded']]==['older']
    assert hero.class_resources['condition_sources']['blinded'][0]['condition_instance_id']==original_id
    saved=deepcopy((hero.class_resources,hero.condition_durations,combat.turn_states))
    assert (await client.post(url+'/reaction',headers=headers,json=request)).json()==done.json()
    await db_session.refresh(hero);await db_session.refresh(combat)
    assert saved==(hero.class_resources,hero.condition_durations,combat.turn_states)
