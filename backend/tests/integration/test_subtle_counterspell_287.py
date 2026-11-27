
"""Native Counterspell checks cast visibility, one Subtle payment and exact replies."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import Character, GameLog, SessionMember, User
from services.character_control_service import set_character_control
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.exploration_counter_context import budget
from services.gameplay_domain import read_gameplay_state
from services.long_casting_clock_service import world_tick
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_instant_counterspell import counter_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt
from tests.integration.test_world_absorb_counter_165 import begin_absorb, complete_state, world_counter  # noqa: F401

pytestmark = pytest.mark.integration


async def actors(db, battle, *, hands=False, points=7, first_level=3):
    session, caster, combat, _, original = battle
    caster.known_spells, caster.prepared_spells = ['Magic Missile'], ['Magic Missile']
    observer_id = str(uuid4())
    visitor = User(id=str(uuid4()), username='subtle-observer-'+observer_id[:8], password_hash='unused')
    stats = {**caster.ability_scores, 'cha':16}
    observer = Character(id=observer_id, session_id=session.id, user_id=visitor.id, is_player=True,
        name='Subtle Observer', race='Human', char_class='Sorcerer', subclass='Draconic Bloodline',level=7,
        hp_current=40, ability_scores=stats, derived=calc_derived('Sorcerer',7,stats,'Draconic Bloodline'),
        known_spells=['Counterspell'], prepared_spells=[], spell_slots={'3rd':1}, conditions=[], condition_durations={},
        class_resources={'metamagic_known':['subtle','quickened'],'sorcery_points':points},
        equipment={'weapons':[{'name':'Dagger','equipped':True}],'gear':[{'name':'Torch','held':True}]} if hands else {})
    session.is_multiplayer, session.host_user_id = True, caster.user_id
    db.add_all([visitor,observer,SessionMember(session_id=session.id,user_id=caster.user_id,character_id=caster.id,role='host'),
        SessionMember(session_id=session.id,user_id=visitor.id,character_id=observer.id,role='player')])
    enemies=deepcopy(session.game_state['enemies'])
    first=enemies[0]
    first['spell_slots']={'4th':1} if first_level==4 else {'3rd':1}
    backup={**deepcopy(first),'id':'second-counter','name':'Second Counterer','spell_slots':{'3rd':1}}
    enemies.append(backup)
    session.game_state={**session.game_state,'enemies':enemies,'companion_ids':[observer.id]}
    set_character_control(session, observer, user_id=visitor.id)
    combat.entity_positions={caster.id:{'x':1,'y':5},'target':{'x':8,'y':5},
        observer.id:{'x':10,'y':5},'second-counter':{'x':14,'y':5}}
    combat.turn_order=[combat.turn_order[0],combat.turn_order[1],
        {'character_id':observer.id,'is_player':True},{'character_id':'second-counter','is_enemy':True}]
    await db.commit()
    return observer, {'Authorization':f'Bearer {create_token(visitor.id,visitor.username)}'}, original


@pytest.mark.parametrize('mode',['ordinary','subtle','subtle-free-hands-blocked','subtle-low-slot','stale-subtle'])
async def test_counterspell_keeps_reaction_payment_and_counter_visibility(client,db_session,
        counter_battle,combat_server_dice,mode):
    session,caster,combat,host,_=counter_battle
    hands=mode=='subtle-free-hands-blocked'
    first_level=4 if mode=='subtle-low-slot' else 3
    observer, headers, root = await actors(db_session,counter_battle,hands=hands,first_level=first_level)
    combat_server_dice(d20=[17],damage=[3])
    url=f'/game/combat/{session.id}'
    started=await client.post(url+'/spell',headers=host,json=root)
    assert started.status_code==200 and started.json()['pending_save'],started.text
    waiting=await prompt(client,session,observer,headers)
    assert waiting['caster_id']=='target'
    assert {o.get('metamagic') for o in waiting['options'] if o.get('spell_slot_level')==3}==(
        {'subtle'} if hands else {None,'subtle'})
    request=choice(observer,combat,waiting,spell_slot_level=3,
        **({'metamagic':'subtle'} if mode!='ordinary' else {}))
    denied=await client.post(url+'/reaction',headers=host,json=request)
    assert denied.status_code==403,denied.text
    if mode=='stale-subtle':
        observer.class_resources={**observer.class_resources,'sorcery_points':0}
        await db_session.commit()
        refused=await client.post(url+'/reaction',headers=headers,json=request)
        assert refused.status_code in {400,409},refused.text
        await db_session.refresh(observer)
        await db_session.refresh(combat)
        assert observer.spell_slots=={'3rd':1} and observer.class_resources['sorcery_points']==0
        assert not get_turn_state(combat,observer.id).get('reaction_used')
        assert {o.get('metamagic') for o in (await prompt(client,session,observer,headers))['options']
            if o.get('spell_slot_level')==3}=={None}
        request.pop('metamagic')

    a,b=await asyncio.gather(*(client.post(url+'/reaction',headers=headers,json=request) for _ in range(2)))
    assert a.status_code==b.status_code==200,(a.text,b.text)
    assert a.json()==b.json()
    subtle=request.get('metamagic')=='subtle'
    replay=await client.post(url+'/spell',headers=host,json=root)
    assert replay.status_code==200 and not replay.json()['pending_save'],replay.text
    assert replay.json()['damage']==(12 if subtle else 0)
    for obj in (session,caster,observer,combat):
        await db_session.refresh(obj)
    assert observer.spell_slots=={'3rd':0}
    assert observer.class_resources['sorcery_points']==(6 if subtle else 0 if mode=='stale-subtle' else 7)
    assert caster.spell_slots['1st']==2 and get_turn_state(combat,observer.id)['reaction_used']
    enemies={row['id']:row for row in session.game_state['enemies']}
    assert enemies['target']['hp_current']==(88 if subtle else 100)
    assert enemies['second-counter']['spell_slots']=={'3rd':int(subtle)}
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    if mode == 'subtle-low-slot':
        logs = await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))
        checks = [event for log in logs if (log.dice_result or {}).get('type') == 'instant_counterspell'
            for event in log.dice_result['events']
            if event.get('kind') == 'resolved' and event.get('caster_id') == observer.id]
        assert len(checks) == 1 and checks[0]['d20'] == 17 and checks[0]['dc'] == 14
    changed={**request,'metamagic':None if subtle else 'subtle'}
    refused=await client.post(url+'/reaction',headers=headers,json=changed)
    assert refused.status_code==409,refused.text


async def test_world_subtle_counterspell_resumes_the_original_absorb_injury(client, db_session, world_counter):
    session, hero, observer, headers, _, queues, rolls, _ = world_counter
    observer.char_class, observer.subclass = 'Sorcerer', 'Draconic Bloodline'
    observer.derived = calc_derived('Sorcerer', observer.level, observer.ability_scores, observer.subclass)
    observer.prepared_spells = []
    observer.class_resources = {'metamagic_known': ['subtle', 'quickened'], 'sorcery_points': 7}
    await db_session.commit()

    url, parent, absorb, waiting = await begin_absorb(client, world_counter)
    visible = waiting.json()['exploration_reaction_prompt']
    assert {row.get('metamagic') for row in visible['options']} == {None, 'subtle'}
    fresh = await client.get(url, headers=headers)
    assert fresh.json()['game_state']['pending_exploration_reaction']['options'] == visible['options']
    request = {'prompt_id': visible['id'], 'character_id': observer.id, 'reaction_type': 'counterspell',
        'spell_slot_level': 3, 'metamagic': 'subtle'}
    result = await client.post(url + '/exploration-reaction', headers=headers, json=request)
    assert result.status_code == 200 and not result.json()['exploration_reaction_prompt'], result.text
    terminal = await complete_state(db_session, session, hero, observer)
    assert hero.hp_current == 88 and hero.spell_slots == {'1st': 2, '3rd': 0}
    assert observer.spell_slots == {'3rd': 1} and observer.class_resources['sorcery_points'] == 6
    assert set(budget(session).used) == {hero.id, observer.id} and world_tick(session) == 0
    replay = await client.post(url + '/exploration-reaction', headers=headers, json=request)
    assert replay.status_code == 200 and result.json() == replay.json()
    refused = await client.post(url + '/exploration-reaction', headers=headers, json={**request, 'metamagic': None})
    assert refused.status_code == 409
    original = await client.post(url + '/banishment-returns', headers=headers, json=parent)
    assert original.json()['damage'] == 12
    original_absorb = await client.post(url + '/exploration-reaction', headers=headers, json=absorb)
    assert original_absorb.status_code == 200 and not original_absorb.json()['exploration_reaction_prompt']
    assert await complete_state(db_session, session, hero, observer) == terminal
    assert sorted(rolls) == [(6, 6), (6, 6), (20, 1)] and not any(queues.values())
