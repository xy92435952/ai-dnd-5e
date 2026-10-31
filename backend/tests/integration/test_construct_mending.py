"""Trusted encounter instances, real Mending HTTP and combat-to-world identity."""
import asyncio
import json
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models import CombatState, Module
from schemas.authored_module import AuthoredModule
from schemas.gameplay import WorldEntity, WorldPatch
from schemas.physical_damage import PhysicalCreature
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.game_combat_setup_service import init_combat, build_enemy_from_module, _fallback_enemy_from_dm
from services.long_casting_clock_service import world_tick
from tests.integration.test_authored_module_import import upload_env, upload, auth  # noqa: F401
from tests.integration.test_authored_physical_space import create
from tests.integration.test_long_casting_player import body, view, post

pytestmark = pytest.mark.integration
PACKAGE = Path(__file__).resolve().parents[3] / 'examples/modules/construct-workshop.json'


@pytest.fixture
async def constructs(client, db_session, sample_user, sample_character, upload_env):
    response = await upload(client, sample_user, PACKAGE.read_bytes())
    assert response.status_code == 200, response.text
    module = await db_session.get(Module, response.json()['id'])
    s = await create(client, db_session, sample_user, sample_character, module.id)
    await init_combat(session=s, initial_enemies=[{'monster_id':'practice-construct','hp_current':4}]*2,
        characters=[sample_character], module=module, db=db_session)
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == s.id))
    combat.current_turn_index = next(i for i,row in enumerate(combat.turn_order) if row['character_id'] == sample_character.id)
    await db_session.commit()
    return s, sample_character, auth(sample_user), combat, module


def target_for(s, index=0):
    return {'kind':'world', 'entity_id':s.game_state['enemies'][index]['physical_entity_id'], 'break_id':'shell-split'}


async def end_battle(client, setup):
    s, _, headers, combat, _ = setup
    req = {'request_id':str(uuid4()), 'combat_id':combat.id}
    result = await client.post(f'/game/combat/{s.id}/end', headers=headers, json=req)
    assert result.status_code == 200 and result.json()['combat_over'], result.text
    replay = await client.post(f'/game/combat/{s.id}/end', headers=headers, json=req)
    assert replay.json() == result.json()


async def start(client, setup, target):
    s,c,headers,_,_ = setup
    req = body(c, await view(client,s,c,headers), spell_name='Mending', target=target)
    return req, await post(client,s,headers,'start',req)


async def finish(client, setup, first):
    s,c,headers,_,_ = setup
    for _ in range(9):
        result = await post(client,s,headers,'continue',body(c,await view(client,s,c,headers),casting_id=first['casting_id']))
    return result


async def test_real_import_distinct_bodies_repair_across_combat_end_without_healing(client, db_session, constructs):
    s,c,headers,combat,module = constructs
    first,second = [row['physical_entity_id'] for row in s.game_state['enemies']]
    assert first != second
    assert [row['name'] for row in s.game_state['enemies']] == ['黄铜练习守卫 1','黄铜练习守卫 2']
    assert all('physical_damage' not in row for row in s.game_state['enemies'])
    assert len((await view(client,s,c,headers))['targets']) == 4
    original,begun = await start(client,constructs,target_for(s))
    await end_battle(client,constructs)
    await db_session.refresh(s)
    assert read_gameplay_state(s).world.physical_scene is not None, combat.grid_data
    result = await finish(client,constructs,begun)
    assert result['phase'] == 'completed'
    assert (await post(client,s,headers,'start',original))['phase'] == 'completed'
    await db_session.refresh(s); await db_session.refresh(c); await db_session.refresh(module)
    world = read_gameplay_state(s).world
    assert [row.repaired for row in world.entities[first].physical_damage.breaks] == [True,False]
    assert [row.repaired for row in world.entities[second].physical_damage.breaks] == [False,False]
    assert [row['hp_current'] for row in s.game_state['enemies']] == [4,4]
    assert world.physical_scene.positions[c.id].x == 1
    assert world.physical_scene.positions[first].x == 2 and world_tick(s) == 10
    assert c.spell_slots == {'1st':4,'2nd':2} and c.equipment['gear'][0]['quantity'] == 2
    assert not module.parsed_content['monsters'][0]['physical_damage']['breaks'][0].get('repaired')
    public = await client.get(f'/game/sessions/{s.id}',headers=headers)
    assert 'physical_entity_id' not in public.text and first not in public.text and 'physical_creature' not in public.text


@pytest.mark.parametrize('invalid', ['hidden','invisible','away','far','duplicate','wrong_actor','dual_damage','changed_type'])
async def test_illegal_construct_is_not_offered_or_repaired(client, db_session, constructs, invalid):
    s,c,headers,combat,_ = constructs
    target = target_for(s)
    enemies = deepcopy(s.game_state['enemies'])
    if invalid in ('hidden','invisible'): enemies[0]['conditions'] = [invalid]
    if invalid == 'away': enemies[0]['class_resources'] = {'banishment':{'status':'active'}}
    if invalid == 'far': combat.entity_positions = {**combat.entity_positions,enemies[0]['id']:{'x':19,'y':10}}
    if invalid == 'duplicate': enemies[1]['physical_entity_id'] = enemies[0]['physical_entity_id']
    if invalid == 'wrong_actor': enemies[0]['id'] = 'different-instance'
    if invalid == 'dual_damage': enemies[0]['physical_damage'] = {'breaks':[]}
    if invalid == 'changed_type': enemies[0]['type'] = 'humanoid'
    s.game_state = {**s.game_state,'enemies':enemies}
    await db_session.commit()
    fresh = await view(client,s,c,headers)
    assert target not in [row['target'] for row in fresh['targets']]
    req = body(c,fresh,spell_name='Mending',target=target)
    response = await client.post(f'/game/sessions/{s.id}/casting/start',headers=headers,json=req)
    assert response.status_code in (400,409), response.text
    await db_session.refresh(s)
    assert world_tick(s) == 0 and not read_gameplay_state(s).adjudication.long_castings


async def test_replacement_encounter_cannot_repair_or_reset_the_previous_instance(client, db_session, constructs):
    s,c,headers,_,module = constructs
    old = target_for(s)
    await end_battle(client,constructs)
    _,first = await start(client,constructs,old)
    assert (await finish(client,constructs,first))['phase'] == 'completed'
    await db_session.refresh(s); await db_session.refresh(c)
    await init_combat(session=s,initial_enemies=[{'monster_id':'practice-construct'}],characters=[c],module=module,db=db_session)
    await db_session.commit()
    new = target_for(s)
    assert new != old
    world = read_gameplay_state(s).world
    assert world.entities[old['entity_id']].physical_damage.breaks[0].repaired
    assert not world.entities[new['entity_id']].physical_damage.breaks[0].repaired
    assert old not in [row['target'] for row in (await view(client,s,c,headers))['targets']]


@pytest.mark.parametrize('after_commit',[False,True])
async def test_final_commit_fault_replays_only_the_original_construct(client, db_session, constructs, monkeypatch, after_commit):
    s,c,headers,_,_ = constructs
    target = target_for(s)
    await end_battle(client,constructs)
    _,first = await start(client,constructs,target)
    for _ in range(8):
        await post(client,s,headers,'continue',body(c,await view(client,s,c,headers),casting_id=first['casting_id']))
    req = body(c,await view(client,s,c,headers),casting_id=first['casting_id'])
    original_commit = AsyncSession.commit
    async def fault(db):
        if after_commit: await original_commit(db)
        raise RuntimeError('construct commit fault')
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession,'commit',fault)
        with pytest.raises(RuntimeError,match='construct commit fault'):
            await post(client,s,headers,'continue',req)
    a,b = await asyncio.gather(post(client,s,headers,'continue',req),post(client,s,headers,'continue',req))
    assert a == b and a['phase'] == 'completed'
    await db_session.refresh(s)
    world = read_gameplay_state(s).world
    assert world.entities[target['entity_id']].physical_damage.breaks[0].repaired
    assert not world.entities[target_for(s,1)['entity_id']].physical_damage.breaks[0].repaired
    # Ending untouched combat may count a partial round if its first turn was an enemy.
    assert world_tick(s) in (10,11)


@pytest.mark.parametrize('terrain', [{'3_3':'lava'},{'_hazards':{'fire':True}},{'3_3':{'terrain':'difficult','hazard':'fire'}}])
async def test_complex_exit_geometry_is_not_silently_simplified(client,db_session,constructs,terrain):
    s,_,_,combat,_ = constructs
    combat.grid_data = terrain
    await db_session.commit()
    await end_battle(client,constructs)
    await db_session.refresh(s)
    assert read_gameplay_state(s).world.physical_scene is None
    assert read_gameplay_state(s).world.entities[target_for(s)['entity_id']].physical_damage


@pytest.mark.parametrize('invalid',['type','size','duplicate_break','world_conflict','parts','saved_binding','world_binding','no_id'])
async def test_invalid_template_body_rejected_on_upload(client,sample_user,upload_env,invalid):
    raw = json.loads(PACKAGE.read_text(encoding='utf-8'))
    monster = raw['content']['monsters'][0]
    damage = monster['physical_damage']
    if invalid == 'type': monster['type'] = 'humanoid'
    if invalid == 'size': damage['breaks'][0]['dimensions_inches'] = ['2',0,0]
    if invalid == 'duplicate_break': damage['breaks'].append(deepcopy(damage['breaks'][0]))
    if invalid == 'world_conflict':
        raw['content']['gameplay_world']['entities'][monster['id']] = {'id':monster['id'],'kind':'npc','name':monster['name']}
    if invalid == 'parts': damage['breaks'][0].update(parts_present=False,required_part_ids=['shared-piece'])
    if invalid == 'saved_binding': monster['physical_entity_id'] = 'old-body'
    if invalid == 'world_binding': raw['content']['gameplay_world']['entities']['workshop']['physical_creature'] = {'actor_id':'old-actor'}
    if invalid == 'no_id': monster.pop('id')
    response = await upload(client,sample_user,json.dumps(raw).encode())
    assert response.status_code == 422,response.text


def test_untrusted_parsed_monster_or_dm_payload_cannot_supply_body_damage():
    monster = json.loads(PACKAGE.read_text(encoding='utf-8'))['content']['monsters'][0]
    assert 'physical_damage' not in build_enemy_from_module(monster)
    assert 'physical_damage' not in _fallback_enemy_from_dm(monster,monster['name'])
    from services.authored_module_service import authored_rag_chunks
    parsed = AuthoredModule.model_validate_json(PACKAGE.read_text(encoding='utf-8')).content.model_dump(mode='json')
    assert 'physical_damage' not in str(authored_rag_chunks(parsed))
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        WorldPatch(entities=[WorldEntity(id='body',kind='npc',name='Fake',physical_creature=PhysicalCreature(actor_id='actor'))])


async def test_ai_handoff_completes_construct_repair_through_real_turns(client,db_session,constructs,monkeypatch):
    from tests.integration.test_ai_long_casting import mock_enemy_turn, ai
    from tests.integration.test_long_casting_handoff import control
    s,c,headers,combat,_ = constructs
    decision = mock_enemy_turn(monkeypatch,c.id)
    target = target_for(s)
    original,first = await start(client,constructs,target)
    await control(client,s,c,headers)
    for _ in range(35):
        await ai(client,db_session,s,combat,headers)
        await db_session.refresh(s)
        if read_gameplay_state(s).adjudication.long_castings[first['casting_id']].phase == 'completed':
            break
    record = read_gameplay_state(s).adjudication.long_castings[first['casting_id']]
    assert record.phase == 'completed' and record.credited_rounds == 10
    assert decision.await_count > 0
    assert (await post(client,s,headers,'start',original))['phase'] == 'completed'
    assert read_gameplay_state(s).world.entities[target['entity_id']].physical_damage.breaks[0].repaired
    assert [row['hp_current'] for row in s.game_state['enemies']] == [4,4]


async def test_destroyed_construct_can_be_physically_mended_without_reviving(client,db_session,constructs):
    s,c,headers,_,_ = constructs
    target = target_for(s)
    enemies = deepcopy(s.game_state['enemies'])
    enemies[0].update(hp_current=0,dead=True,magic_lost=True,charges=0)
    s.game_state = {**s.game_state,'enemies':enemies}
    await db_session.commit()
    await end_battle(client,constructs)
    _,first = await start(client,constructs,target)
    assert (await finish(client,constructs,first))['phase'] == 'completed'
    await db_session.refresh(s)
    actor = s.game_state['enemies'][0]
    assert actor['hp_current'] == actor['charges'] == 0 and actor['dead'] and actor['magic_lost']
