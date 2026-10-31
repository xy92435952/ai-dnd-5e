"""2014 racial payment and legacy ordinary character-target counter recovery."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.gameplay_domain import read_gameplay_state
from services.hellish_rebuke_service import INFERNAL_REBUKE_USED, infernal_rebuke_available
from tests.integration.test_authoritative_combat_reactions import reaction_battle  # noqa: F401
from tests.integration.test_movement_defense_counterspell import arm_counters
from tests.integration.test_long_casting_counterspell import choice, prompt, react
from tests.integration.test_movement_incoming_reactions import choice as save_choice
from tests.integration.test_rebuke_counterspell import (  # noqa: F401
    after_battle, hit_battle, active_battle, protection_battle, incoming_battle, prepare as prepare_attack)

pytestmark = pytest.mark.integration


async def prepare(db, fixture, *, character_target=False, learned=False, counters=False):
    s, hero, combat, _, body = fixture
    hero.race, hero.level = 'Tiefling', 5
    hero.known_spells, hero.prepared_spells = (['Hellish Rebuke'] if learned else []), []
    hero.ability_scores = {**hero.ability_scores, 'cha': 14}
    hero.derived = {**hero.derived, 'spell_save_dc': 19, 'ability_modifiers': {'cha': 2, 'int': 4}}
    hero.class_resources, hero.equipment, hero.conditions = {}, {}, []
    hero.spell_slots = {'1st': 2, '2nd': 2}
    target = None
    cast = {**body, 'reaction_type': 'hellish_rebuke', 'spell_slot_level': 2, 'rebuke_source': 'infernal_legacy'}
    if character_target:
        target = Character(id=str(uuid4()), session_id=s.id, user_id=hero.user_id, is_player=False,
            name='Original attacker', race='Human', char_class='Fighter', level=13, hp_current=100,
            ability_scores={k:10 for k in ('str','dex','con','int','wis','cha')},
            derived={'hp_max':100,'ac':10,'speed':30}, conditions=[], condition_durations={},
            equipment={}, class_resources={'indomitable_remaining':0})
        db.add(target)
        await db.flush()
        s.game_state = {**s.game_state, 'companion_ids': [*s.game_state.get('companion_ids', []), target.id]}
        set_character_control(s, target, user_id=hero.user_id)
        combat.turn_order = [*combat.turn_order, {'character_id':target.id,'name':target.name}]
        combat.entity_positions = {**combat.entity_positions, target.id:{'x':6,'y':6}}
        state = get_turn_state(combat, hero.id)
        state['pending_attack_reaction'] = {**state['pending_attack_reaction'],
            'attacker_id': target.id, 'attacker_name': target.name}
        save_turn_state(combat, hero.id, state)
        cast['target_id'] = target.id
    await db.commit()
    peer = await arm_counters(db, s, combat, hero) if counters else None
    return cast, peer, target


@pytest.mark.parametrize('racial', [True, False])
@pytest.mark.parametrize('character_target', [False, True])
async def test_explicit_source_sets_payment_dc_and_same_level_options(client, db_session, reaction_battle,
        combat_server_dice, racial, character_target):
    s, hero, combat, headers, _ = reaction_battle
    cast, _, target = await prepare(db_session, reaction_battle, learned=True, character_target=character_target)
    before = deepcopy(hero.class_resources)
    p = (await client.get(f'/game/combat/{s.id}', headers=headers)).json()['turn_states'][hero.id]['pending_attack_reaction']
    choices = [x for x in p['options'] if x['type']=='hellish_rebuke' and x['spell_slot_level']==2]
    assert len(choices)==2 and sum(x.get('rebuke_source')=='infernal_legacy' for x in choices)==1
    await db_session.refresh(hero)
    assert hero.class_resources == before  # Preview does not migrate or refill.
    if not racial: cast.pop('rebuke_source')
    combat_server_dice(d20=[14], damage=[4])
    results = await asyncio.gather(*(client.post(f'/game/combat/{s.id}/reaction', headers=headers, json=cast) for _ in range(2)))
    assert all(r.status_code==200 for r in results), [r.text for r in results]
    assert results[0].json()==results[1].json()
    result=results[0].json()
    assert result['reaction_effect']['save']['dc']==(13 if racial else 19)
    assert result['dice_roll']['count']==3 and result['reaction_effect']['damage_dealt']==(6 if racial else 12)
    await db_session.refresh(hero)
    assert hero.hp_current==7 and hero.spell_slots=={'1st':2,'2nd':2 if racial else 1}
    assert bool(hero.class_resources.get(INFERNAL_REBUKE_USED))==racial
    assert (await react(client,s,headers,cast))==result
    if not racial:
        assert (await react(client,s,headers,{**cast,'rebuke_source':None}))==result
    changed={**cast,'rebuke_source':None if racial else 'infernal_legacy'}
    assert (await client.post(f'/game/combat/{s.id}/reaction',headers=headers,json=changed)).status_code==409


@pytest.mark.parametrize('change', ['race','level','spent','silenced','hands','upcast','foreign_reaction','implicit_slot'])
async def test_invalid_racial_intent_never_spends_and_decline_remains(client, db_session, reaction_battle, change):
    s, hero, combat, headers, _ = reaction_battle
    cast, _, _ = await prepare(db_session,reaction_battle)
    if change=='race': hero.race='Tiefling Variant'
    if change=='level': hero.level=2
    if change=='spent': hero.class_resources={INFERNAL_REBUKE_USED:True}
    if change=='silenced': hero.conditions=['silenced']
    if change=='hands': hero.equipment={'weapons':[{'name':'Sword','equipped':True}],'shield':{'name':'Shield'}}
    if change=='upcast': cast['spell_slot_level']=3
    if change=='foreign_reaction': cast['reaction_type']='shield'
    if change=='implicit_slot': cast.pop('rebuke_source')
    await db_session.commit()
    before=deepcopy(hero.class_resources)
    response=await client.post(f'/game/combat/{s.id}/reaction',headers=headers,json=cast)
    assert response.status_code in {400,409,422}, response.text
    for obj in (hero,combat): await db_session.refresh(obj)
    assert hero.class_resources==before and hero.spell_slots=={'1st':2,'2nd':2}
    assert not get_turn_state(combat,hero.id).get('reaction_used')
    await react(client,s,headers,{k:v for k,v in {**cast,'reaction_type':'decline'}.items() if k not in {'rebuke_source','spell_slot_level'}})


@pytest.mark.parametrize('character_target', [False, True])
@pytest.mark.parametrize('counter', [False, True])
async def test_racial_counter_chain_and_saved_character_target(client, db_session, reaction_battle,
        combat_server_dice, character_target, counter):
    s, hero, combat, headers, _ = reaction_battle
    cast,peer,target=await prepare(db_session,reaction_battle,character_target=character_target,counters=True)
    if target:
        target.class_resources={'indomitable_remaining':2}
        await db_session.commit()
    started=await react(client,s,headers,cast)
    assert started['pending_counterspell'] and started['dice_roll'] is None
    assert '施法资源与反应保留' in started['reaction_prompt']['context']
    await react(client,s,headers,choice(peer,combat,await prompt(client,s,peer,headers),'decline'))
    # Paid continuation retains CHA DC even if the caster changes afterwards.
    hero.derived={**hero.derived,'ability_modifiers':{'cha':-1},'spell_save_dc':2}
    hero.race='Human';hero.conditions=['silenced'];hero.known_spells=[]
    await db_session.commit()
    combat_server_dice(d20=[1],damage=[4])
    answer=choice(peer,combat,await prompt(client,s,peer,headers),'counterspell' if counter else 'decline',
        spell_slot_level=4 if counter else None)
    done=await react(client,s,headers,answer)
    if target and counter:
        assert done['pending_save'] and not done['pending_counterspell']
        p=(await client.get(f'/game/combat/{s.id}',headers=headers)).json()['turn_states'][target.id]['pending_indomitable']
        done=await react(client,s,headers,save_choice(target,combat,p,'decline'))
    for obj in (s,hero,peer,combat): await db_session.refresh(obj)
    assert hero.class_resources[INFERNAL_REBUKE_USED] and hero.spell_slots=={'1st':2,'2nd':2} and hero.hp_current==7
    assert peer.spell_slots['4th']==int(not counter)
    for body in (cast,answer):
        result=await react(client,s,headers,body)
        assert not result.get('pending_counterspell') and not result['pending_save']
        assert result['reaction_effect']['damage_dealt']==(12 if counter else 0)
        if counter: assert result['reaction_effect']['save']['dc']==13
    assert not read_gameplay_state(s).adjudication.instant_counter_windows


@pytest.mark.parametrize('phase',['cast','counter'])
@pytest.mark.parametrize('fault',['before_commit','after_commit'])
async def test_racial_payment_and_final_counter_commit_replay_once(client,db_session,reaction_battle,
        combat_server_dice,monkeypatch,phase,fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    s,hero,combat,headers,_=reaction_battle
    cast,peer,target=await prepare(db_session,reaction_battle,character_target=True,counters=True)
    body=cast
    if phase=='counter':
        await react(client,s,headers,cast)
        await react(client,s,headers,choice(peer,combat,await prompt(client,s,peer,headers),'decline'))
        body=choice(peer,combat,await prompt(client,s,peer,headers),'counterspell',spell_slot_level=4)
    commit=AsyncSession.commit
    async def fail_commit(db):
        if fault=='after_commit': await commit(db)
        raise RuntimeError('Infernal commit fault')
    monkeypatch.setattr(AsyncSession,'commit',fail_commit)
    combat_server_dice(d20=[1],damage=[4])
    with pytest.raises(RuntimeError,match='Infernal commit fault'): await react(client,s,headers,body)
    monkeypatch.setattr(AsyncSession,'commit',commit)
    for obj in (hero,target,peer,combat): await db_session.refresh(obj)
    assert bool(hero.class_resources.get(INFERNAL_REBUKE_USED))==(phase=='counter' or fault=='after_commit')
    assert target.hp_current==(88 if phase=='counter' and fault=='after_commit' else 100)
    combat_server_dice(d20=[1],damage=[4])
    done=await react(client,s,headers,body)
    if phase=='cast':
        await react(client,s,headers,choice(peer,combat,await prompt(client,s,peer,headers),'decline'))
        done=await react(client,s,headers,choice(peer,combat,await prompt(client,s,peer,headers),'counterspell',spell_slot_level=4))
    assert done['reaction_effect']['damage_dealt']==12 and not done['pending_save']
    await db_session.refresh(hero)
    assert hero.spell_slots=={'1st':2,'2nd':2} and hero.class_resources[INFERNAL_REBUKE_USED]


async def test_only_completed_long_rest_restores_racial_use_and_old_rest_cannot_refill(client,db_session,
        sample_session,sample_character,sample_user):
    from api.auth import create_token
    from services.character_leveling_service import _advance_class_resources
    c=sample_character;c.race='提夫林';c.level=3;c.class_resources={INFERNAL_REBUKE_USED:True}
    await db_session.commit()
    advanced=_advance_class_resources(current_resources=c.class_resources,old_defaults={},new_defaults={'second_wind_used':False})
    assert advanced[INFERNAL_REBUKE_USED]
    headers={'Authorization':'Bearer '+create_token(sample_user.id,sample_user.username)}
    url=f'/game/sessions/{sample_session.id}/rest'
    short=await client.post(url+'?rest_type=short',headers=headers,json={'request_id':'infernal-short'})
    assert short.status_code==200,short.text
    await db_session.refresh(c);assert not infernal_rebuke_available(c)
    long=await client.post(url,headers=headers,json={'request_id':'infernal-long'})
    assert long.status_code==200,long.text
    await db_session.refresh(c);assert infernal_rebuke_available(c)
    c.class_resources={**c.class_resources,INFERNAL_REBUKE_USED:True};await db_session.commit()
    repeated=await client.post(url,headers=headers,json={'request_id':'infernal-long'})
    assert repeated.json()==long.json()
    await db_session.refresh(c);assert not infernal_rebuke_available(c)


@pytest.mark.parametrize('counter',[False,True])
async def test_racial_cast_keeps_the_real_weapon_parent_and_original_damage(client,db_session,after_battle,
        combat_server_dice,counter):
    s,_,combat,headers,ward,actor,_=after_battle
    url,root,hit,cast,peer=await prepare_attack(client,db_session,after_battle,combat_server_dice)
    ward.race='Tiefling';ward.level=5;ward.known_spells=[];ward.prepared_spells=[]
    ward.derived={**ward.derived,'ability_modifiers':{'cha':2},'spell_save_dc':19}
    actor.class_resources={**actor.class_resources,'indomitable_remaining':0}
    before=dict(ward.spell_slots)
    await db_session.commit()
    cast={**cast,'rebuke_source':'infernal_legacy','spell_slot_level':2}
    assert (await react(client,s,headers,cast))['pending_after_damage']
    await react(client,s,headers,choice(peer,combat,await prompt(client,s,peer,headers),'decline'))
    combat_server_dice(d20=[1],damage=[4])
    final=await react(client,s,headers,choice(peer,combat,await prompt(client,s,peer,headers),
        'counterspell' if counter else 'decline',spell_slot_level=4 if counter else None))
    assert not final['pending_save'] and final['reaction_effect']['damage_dealt']==(12 if counter else 0)
    for obj in (ward,actor): await db_session.refresh(obj)
    assert ward.spell_slots==before and ward.class_resources[INFERNAL_REBUKE_USED]
    assert actor.hp_current==(18 if counter else 30)
    replay=(await client.post(url+'/damage-roll',headers=headers,json=root)).json()
    assert not replay['pending_save'] and replay['damage_rolls']==hit['damage_rolls'] and replay['total_damage']==hit['total_damage']


@pytest.mark.parametrize('never',[False,True])
async def test_ai_takeover_uses_original_racial_payment(client,db_session,reaction_battle,combat_server_dice,never):
    from services.character_control_service import reconcile_control_change
    s,hero,combat,headers,_=reaction_battle
    cast,peer,_=await prepare(db_session,reaction_battle,counters=True)
    await react(client,s,headers,cast)
    await react(client,s,headers,choice(peer,combat,await prompt(client,s,peer,headers),'decline'))
    for obj in (s,combat,peer): await db_session.refresh(obj)
    if never: peer.class_resources={'counterspell_policy':'never'}
    set_character_control(s,peer,user_id=None)
    combat_server_dice(d20=[1],damage=[4])
    assert await reconcile_control_change(db_session,s)
    await db_session.commit()
    for obj in (s,hero,peer): await db_session.refresh(obj)
    assert hero.class_resources[INFERNAL_REBUKE_USED] and hero.spell_slots=={'1st':2,'2nd':2}
    assert s.game_state['enemies'][0]['hp_current']==(100 if never else 88)
    assert peer.spell_slots['4th']==int(never)
    assert not (await react(client,s,headers,cast))['pending_save']


async def test_racial_cast_and_counter_follow_current_controller(client,db_session,reaction_battle,combat_server_dice,sample_user):
    from datetime import datetime
    from models import User, SessionMember
    from api.auth import create_token
    s,hero,combat,headers,_=reaction_battle
    cast,peer,_=await prepare(db_session,reaction_battle,counters=True)
    await react(client,s,headers,cast)
    await react(client,s,headers,choice(peer,combat,await prompt(client,s,peer,headers),'decline'))
    user=User(id=str(uuid4()),username='infernal-guest',password_hash='unused');db_session.add(user);await db_session.flush()
    for obj in (s,hero,peer): await db_session.refresh(obj)
    s.is_multiplayer,s.host_user_id=True,sample_user.id
    db_session.add_all([SessionMember(session_id=s.id,user_id=sample_user.id,role='host',last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id,user_id=user.id,character_id=hero.id,role='player',last_seen_at=datetime.utcnow())])
    for actor in (hero,peer): set_character_control(s,actor,user_id=user.id)
    await db_session.commit()
    guest={'Authorization':'Bearer '+create_token(user.id,user.username)}
    p=await prompt(client,s,peer,guest)
    assert p['pending_reaction_id'] not in (await client.get(f'/game/combat/{s.id}',headers=headers)).text
    answer=choice(peer,combat,p,'counterspell',spell_slot_level=4)
    for body in (cast,answer): assert (await client.post(f'/game/combat/{s.id}/reaction',headers=headers,json=body)).status_code==403
    for obj in (s,combat): await db_session.refresh(obj)
    combat_server_dice(d20=[1],damage=[4])
    done=await react(client,s,guest,answer)
    assert done['reaction_effect']['damage_dealt']==12, str(done)
    assert not (await react(client,s,guest,cast))['pending_counterspell']


@pytest.mark.parametrize('level,dc',[(3,12),(20,16)])
async def test_non_caster_without_slots_can_use_fixed_second_level_trait(client,db_session,reaction_battle,
        combat_server_dice,level,dc):
    s,hero,combat,headers,_=reaction_battle
    cast,_,_=await prepare(db_session,reaction_battle)
    hero.level=level;hero.char_class='Fighter';hero.spell_slots={}
    await db_session.commit()
    snapshot=(await client.get(f'/game/combat/{s.id}',headers=headers)).json()
    opts=snapshot['turn_states'][hero.id]['pending_attack_reaction']['options']
    rebukes=[x for x in opts if x['type']=='hellish_rebuke']
    assert len(rebukes)==1 and rebukes[0]['rebuke_source']=='infernal_legacy'
    combat_server_dice(d20=[1],damage=[4])
    done=await react(client,s,headers,cast)
    assert done['reaction_effect']['save']['dc']==dc and done['reaction_effect']['damage_dealt']==12
    await db_session.refresh(hero)
    assert hero.spell_slots=={} and hero.class_resources[INFERNAL_REBUKE_USED]
