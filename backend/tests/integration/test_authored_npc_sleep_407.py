"""An authored NPC is a real Sleep target before its first encounter."""
from copy import deepcopy

import pytest
from sqlalchemy import select

from models import CombatState, Module
from services.exploration_interval_service import advance_exploration_interval
from services.game_combat_setup_service import init_combat
from services.gameplay_domain import read_gameplay_state
from services.long_casting_clock_service import world_tick
from services.stoneskin_presence_service import LEDGER
from tests.integration.test_authored_physical_space import auth, create, imported, package, upload_env  # noqa: F401
from tests.integration.test_exploration_approach import intent, post, view
from tests.integration.test_exploration_sleep_aim_405 import aim, cast, cast_body

pytestmark = pytest.mark.integration


@pytest.fixture
async def workshop(client, db_session, sample_user, sample_character, upload_env, request):
    rule = getattr(request, 'param', 'ordinary')
    value = package()
    content = value['content']
    sentinel = content['gameplay_world']['entities']['sentinel']
    sentinel['state']['hostile'] = True
    content['monsters'] = [
        {'id':'sentinel','name':sentinel['name'],'type':'construct','hp':12,'ac':14,'actions':[]},
        {'id':'echo','name':sentinel['name'],'type':'construct','hp':12,'ac':14,'actions':[]},
    ]
    content['monsters'][0]['equipment'] = {'weapons':[
        {'name':'Dagger','equipped':True,'instance_id':'workshop-dagger'}]}
    if rule == 'undead':
        sentinel.pop('physical_damage')
        sentinel['state']['creature_type'] = 'undead'
    elif rule == 'charm_immune':
        sentinel['state']['condition_immunities'] = 'charmed, frightened'
    elif rule == 'template_immune':
        content['monsters'][0]['condition_immunities'] = ['charmed']
    elif rule == 'no_authored_hp':
        sentinel.pop('statistics')
    elif rule == 'hidden':
        sentinel['state']['hidden'] = True
        sentinel['visibility'] = {'scope':'dm'}
    module_id = await imported(client, sample_user, value)
    session = await create(client, db_session, sample_user, sample_character, module_id)
    if rule == 'duplicate_template':
        # New uploads reject duplicates. Exercise a malformed record already stored in an older save.
        module = await db_session.get(Module, session.module_id)
        stored = deepcopy(module.parsed_content)
        stored['monsters'].append({**stored['monsters'][0], 'condition_immunities':['charmed']})
        module.parsed_content = stored
    caster = sample_character
    caster.char_class = 'Wizard'
    caster.known_spells = caster.prepared_spells = ['Sleep']
    caster.spell_slots = {'1st':2}
    caster.equipment = {'gear':['Component Pouch']}
    await db_session.commit()
    return session, caster, None, auth(sample_user)


def retained_sentry(session):
    records = (session.game_state or {}).get(LEDGER) or {}
    actor, = [entry['actor'] for entry in records.values() if entry['world_entity_id']=='sentinel']
    return actor


async def sleep_at_workshop(client, db_session, setup):
    session, _, _, _ = setup
    preview = await aim(client,setup,'?x=2&y=5')
    assert preview.status_code==200,preview.text
    command = {**await cast_body(client,setup),'center':{'x':2,'y':5}}
    settled=await cast(client,setup,command)
    assert settled['status']=='resolved' and settled['rolls']==[2]*5
    assert await cast(client,setup,command)==settled
    await db_session.refresh(session)
    assert world_tick(session)==1
    return settled, preview.json()


@pytest.mark.parametrize('ending',['wake','expiry','encounter'])
async def test_authored_npc_sleep_has_one_identity_and_durable_end(
        client, db_session, workshop, combat_server_dice, ending):
    session,caster,_,headers=workshop
    combat_server_dice(damage=[2],d20=[18,10,10,10])
    before=deepcopy(session.game_state)
    initial=await aim(client,workshop,'?x=2&y=5')
    assert initial.status_code==200,initial.text
    assert initial.json()['preview']['targets']==[{'name':'黄铜构装守卫'}]
    await db_session.refresh(session)
    assert session.game_state==before
    settled,_=await sleep_at_workshop(client,db_session,workshop)
    assert settled['affected_names']==['黄铜构装守卫']
    sleeper=retained_sentry(session)
    identity=sleeper['id']
    assert sleeper['hp_current']==3 and sleeper['condition_durations']['unconscious']==10
    assert not (session.game_state or {}).get('enemies')
    dropped, = session.game_state['ground_items']
    assert dropped['item']['instance_id']=='workshop-dagger'
    assert dropped['position']=={'x':2,'y':5,'z':0} and not sleeper['equipment']['weapons']
    snapshot=await client.get(f'/game/sessions/{session.id}',headers=headers)
    assert snapshot.status_code==200,snapshot.text
    assert LEDGER not in snapshot.text and identity not in snapshot.text and 'statistics' not in snapshot.text
    movement=(session,caster,headers)
    target={'kind':'world','id':'sentinel'}
    if ending=='wake':
        approach=await post(client,movement,await intent(client,movement,target='sentinel'))
        assert approach['status']=='moved' and approach['reached']
        request={**await intent(client,movement,target='sentinel'),'operation':'wake'}
        wake=await post(client,movement,request)
        assert wake['status']=='woken' and await post(client,movement,request)==wake
        await db_session.refresh(session)
        assert world_tick(session)==3 and retained_sentry(session)['conditions']==['prone']
        assert (await view(client,movement))['disabled_reason']
    elif ending=='expiry':
        for index in range(9):
            await advance_exploration_interval(db_session,session,f'wait:{index}')
        assert retained_sentry(session)['condition_durations']['unconscious']==1
        await advance_exploration_interval(db_session,session,'wait:last')
        await db_session.commit()
        await db_session.refresh(session)
        updated=retained_sentry(session)
        assert updated['id']==identity and updated['conditions']==['prone']
        assert not updated.get('condition_durations')
        assert world_tick(session)==11
    else:
        module=await db_session.get(Module,session.module_id)
        # The same display name points at a different creature.
        await init_combat(session=session,initial_enemies=[{'monster_id':'echo'}],characters=[caster],module=module,db=db_session)
        wrong,=session.game_state['enemies']
        assert wrong['id']!=identity and 'unconscious' not in wrong['conditions']
        await init_combat(session=session,initial_enemies=[{'monster_id':'sentinel'}],characters=[caster],module=module,db=db_session)
        await db_session.commit()
        real,=session.game_state['enemies']
        assert real['id']==identity and real['source_monster_id']=='sentinel'
        assert real['hp_current']==3 and real['hp_max']==12 and real['ac']==14
        assert not real['equipment']['weapons']
        assert sum(row['item']['instance_id']=='workshop-dagger' for row in session.game_state['ground_items'])==1
        assert real['conditions']==['unconscious','prone'] and real['condition_durations']['unconscious']==10
        combat=await db_session.scalar(select(CombatState).where(CombatState.session_id==session.id))
        assert identity in combat.entity_positions and any(row['character_id']==identity for row in combat.turn_order)
        assert not any(row.get('world_entity_id')=='sentinel' for row in session.game_state.get(LEDGER,{}).values())


@pytest.mark.parametrize('workshop',['undead','charm_immune','template_immune','hidden','no_authored_hp','duplicate_template'],indirect=True)
async def test_authored_npc_uses_only_trusted_facts_and_keeps_visibility(
        client,db_session,workshop,combat_server_dice,request):
    session,caster,_,_=workshop
    combat_server_dice(damage=[2])
    rule=request.node.callspec.params['workshop']
    if rule=='no_authored_hp':
        original=read_gameplay_state(session)
        original.world.entities['sentinel'].state['hp_current']=3
        from services.gameplay_domain import write_gameplay_state
        write_gameplay_state(session,original)
        await db_session.commit()
    if rule in ('no_authored_hp', 'duplicate_template'):
        response=await aim(client,workshop,'?x=2&y=5')
        assert response.status_code==409,response.text
        await cast(client,workshop,{**await cast_body(client,workshop),'center':{'x':2,'y':5}},status=409)
        await db_session.refresh(caster)
        assert caster.spell_slots=={'1st':2}
        return
    settled,projected=await sleep_at_workshop(client,db_session,workshop)
    assert not settled['affected_names']
    if rule=='hidden':
        assert not projected['preview']['targets'] and retained_sentry(session)['condition_durations']['unconscious']==10
        approaches=await view(client,(session,caster,workshop[3]))
        assert not any(row['target']['id']=='sentinel' for row in approaches['targets'])
    else:
        assert not session.game_state.get(LEDGER)


@pytest.mark.parametrize('fact',['updated_hp','duplicate_actor'])
async def test_authored_identity_respects_current_world_health_without_guessing_ambiguous_actors(
        client,db_session,workshop,combat_server_dice,fact):
    from services.gameplay_domain import write_gameplay_state

    session,caster,_,_=workshop
    if fact=='updated_hp':
        state=read_gameplay_state(session)
        state.world.entities['sentinel'].state['hp_current']=11
        write_gameplay_state(session,state)
    else:
        session.game_state={**session.game_state,'enemies':[
            {'id':key,'source_monster_id':'sentinel','name':'黄铜构装守卫','hp_current':3}
            for key in ('duplicate-a','duplicate-b')]}
    await db_session.commit()
    combat_server_dice(damage=[2])
    if fact=='duplicate_actor':
        assert (await aim(client,workshop,'?x=2&y=5')).status_code==409
        await cast(client,workshop,{**await cast_body(client,workshop),'center':{'x':2,'y':5}},status=409)
        await db_session.refresh(caster)
        assert caster.spell_slots=={'1st':2}
    else:
        result,_=await sleep_at_workshop(client,db_session,workshop)
        assert not result['affected_names'] and not session.game_state.get(LEDGER)
