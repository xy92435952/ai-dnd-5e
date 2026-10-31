"""Cross-encounter clocks keep their original paid sources; no NPC name matching."""
import asyncio
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import CombatState
from schemas.gameplay import WorldEntity
from services.character_roster import CharacterRoster
from services.game_combat_setup_service import init_combat
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.stoneskin_presence_service import LEDGER, retained_entities, resolve_stoneskin_entity
from services.stoneskin_service import advance_stoneskin_clock, advance_encounter_stoneskin_time
from services.combat_concentration_effect_service import set_concentration_with_cleanup
from tests.integration.test_stoneskin import fighter_battle, internal_stoneskin, prepare, friend  # noqa: F401
from tests.integration.test_stoneskin_encounter_clock import seeded

pytestmark = pytest.mark.integration


async def next_encounter(db, session, *, module=None, initial=None):
    await init_combat(session=session, db=db, module=module,
        characters=await CharacterRoster(db, session).party(),
        initial_enemies=initial or [{'name':'New encounter guard', 'hp':100}])
    await db.commit()
    await db.refresh(session)
    return await db.scalar(select(CombatState).where(CombatState.session_id == session.id))


async def end(client, fixture, combat):
    session, _, _, headers = fixture
    result = await client.post(f'/game/combat/{session.id}/end', headers=headers,
        json={'combat_id':combat.id,'request_id':str(uuid4())})
    assert result.status_code == 200 and result.json()['combat_over'], result.text


PAIRS=[('party','enemy'),('enemy','party'),('enemy','self'),('enemy','enemy')]


@pytest.mark.parametrize('source_kind,target_kind', PAIRS)
async def test_replace_encounter_preserves_sources_until_expiry(client, db_session, fighter_battle,
        source_kind, target_kind):
    session, hero, combat, headers = fighter_battle
    source,target=await seeded(db_session,fighter_battle,source_kind,target_kind,rounds=11)
    source_id=source['id'] if isinstance(source,dict) else source.id
    target_id=target['id'] if isinstance(target,dict) else target.id
    await end(client,fighter_battle,combat)
    await db_session.refresh(session)
    new=await next_encounter(db_session,session)
    assert new.id!=combat.id and not new.grid_data.get('_spell_consents')
    assert {'target','ward'}.isdisjoint(new.entity_positions)
    saved=deepcopy(session.game_state)
    for url in [f'/game/sessions/{session.id}', f'/game/combat/{session.id}']:
        result=await client.get(url,headers=headers)
        assert result.status_code==200 and LEDGER not in result.text, result.text
    from services.context_builder_snapshots import build_game_state_payload
    context = build_game_state_payload(session=session, characters=[hero], combat_state=new)
    assert LEDGER not in json.dumps(context)
    await db_session.refresh(session)
    assert session.game_state==saved  # Reading cannot advance or revive effects.
    active=session.game_state['enemies']
    source=await resolve_stoneskin_entity(db_session,session,active,source_id)
    target=await resolve_stoneskin_entity(db_session,session,active,target_id)
    durations=target.get('condition_durations') if isinstance(target,dict) else target.condition_durations
    assert durations['stoneskin']['duration_rounds']==11
    await advance_stoneskin_clock(db_session,session,source,elapsed_rounds=10)
    await db_session.commit()
    await db_session.refresh(session)
    source=await resolve_stoneskin_entity(db_session,session,session.game_state['enemies'],source_id)
    await advance_stoneskin_clock(db_session,session,source)
    await db_session.commit()
    await db_session.refresh(session); await db_session.refresh(hero)
    assert not session.game_state.get(LEDGER)
    assert 'stoneskin' not in hero.conditions and hero.concentration is None


@pytest.mark.parametrize('driver', ['player','ai'])
async def test_offboard_source_ticks_once_per_new_round_and_not_on_replay(client,db_session,
        fighter_battle,monkeypatch,combat_turn_intent,driver):
    session,hero,_,headers=fighter_battle
    await seeded(db_session,fighter_battle,target_kind='party',rounds=3)
    combat=await next_encounter(db_session,session)
    enemy_id=session.game_state['enemies'][0]['id']
    order=[{'character_id':hero.id,'name':hero.name,'is_player':True,'is_enemy':False},
           {'character_id':enemy_id,'name':'New guard','is_player':False,'is_enemy':True}]
    combat.turn_order=order if driver=='ai' else order[::-1]
    combat.current_turn_index=1
    await db_session.commit()
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision',AsyncMock(return_value={'action_type':'dodge','_planned':True}))
    url=f'/game/combat/{session.id}/'+('end-turn' if driver=='player' else 'ai-turn')
    body=await combat_turn_intent(session.id)
    first=await client.post(url,headers=headers,json=body)
    assert first.status_code==200,first.text
    replay=await client.post(url,headers=headers,json=body)
    assert replay.status_code==(200 if driver=='player' else 409),replay.text
    await db_session.refresh(hero);await db_session.refresh(session)
    assert hero.condition_durations['stoneskin']['duration_rounds']==2
    assert len(retained_entities(session))==1


@pytest.mark.parametrize('termination', ['dispel','concentration','world_death','world_unconscious'])
async def test_ending_across_encounters_cleans_only_original_effect(client,db_session,fighter_battle,termination):
    from services.dispel_magic_service import apply_dispel_magic
    session,hero,_,headers=fighter_battle
    await seeded(db_session,fighter_battle,source_kind='party' if termination=='concentration' else 'enemy',
        target_kind='enemy' if termination=='concentration' else 'party')
    enemies=deepcopy(session.game_state['enemies'])
    enemies[0]['source_monster_id']='old-mage'
    session.game_state={**session.game_state,'enemies':enemies}
    world=read_gameplay_state(session)
    world.world.entities['old-mage']=WorldEntity(id='old-mage',name='Mage',kind='npc',state={'hp_current':1000})
    write_gameplay_state(session,world)
    await db_session.commit()
    new=await next_encounter(db_session,session)
    if termination=='concentration':
        response=await client.post(f'/game/combat/{session.id}/concentration/end',headers=headers,
            json={'combat_id':new.id,'character_id':hero.id,'request_id':str(uuid4())})
        assert response.status_code==200,response.text
    elif termination=='dispel':
        await apply_dispel_magic(db_session,session=session,caster=hero,target=hero,spell_level=4,
            spell_mod=3,roller=lambda _: pytest.fail('Equal-level dispel needs no roll'),
            enemies=session.game_state['enemies'])
        await db_session.commit()
    else:
        from services.state_applicator import StateApplicator
        await StateApplicator(db_session).apply(session,json.dumps({'narrative':'A distant source falls.',
            'state_delta':{'world_changes':{'entities':[{'id':'old-mage','name':'Mage','kind':'npc',
                'state':{'hp_current':0,'dead':termination=='world_death',
                    'life_state':'dead' if termination=='world_death' else 'unconscious'}}]}}}),characters=[hero])
        await db_session.commit()
    await db_session.refresh(session); await db_session.refresh(hero)
    assert 'stoneskin' not in hero.conditions
    assert not session.game_state.get(LEDGER)


@pytest.mark.parametrize('matching', ['authored','same_name','same_template','ambiguous'])
async def test_only_explicit_unique_world_npc_reenters_with_same_costs(db_session,fighter_battle,matching):
    session,hero,_,_=fighter_battle
    await seeded(db_session,fighter_battle,target_kind='party')
    enemies=deepcopy(session.game_state['enemies'])
    enemies[0].update(source_monster_id='old-mage',spell_slots={'4th':1},
        equipment={'gear':[{'name':'Diamond Dust (100 gp)','quantity':1}],'gold':321})
    session.game_state={**session.game_state,'enemies':enemies}
    if matching!='same_template':
        world=read_gameplay_state(session)
        world.world.entities['old-mage']=WorldEntity(id='old-mage',name=enemies[0]['name'],kind='npc',state={'hp_current':1000})
        write_gameplay_state(session,world)
    await db_session.commit()
    await next_encounter(db_session,session)
    module=SimpleNamespace(parsed_content={'monsters':[{'id':'old-mage','name':enemies[0]['name'],'hp':1000}]})
    initial=[{'name':enemies[0]['name']}]
    if matching=='ambiguous':initial*=2
    if matching=='same_name':module=None
    new=await next_encounter(db_session,session,module=module,initial=initial)
    ids={e['id'] for e in session.game_state['enemies']}
    if matching=='authored':
        assert 'target' in ids and 'target' in new.entity_positions
        actor=next(e for e in session.game_state['enemies'] if e['id']=='target')
        assert actor['spell_slots']['4th']==actor['equipment']['gear'][0]['quantity']==1
        assert actor['concentration']=='石皮' and not session.game_state.get(LEDGER)
    else:
        assert 'target' not in ids and 'target' in session.game_state[LEDGER]
    await db_session.refresh(hero)
    assert hero.condition_durations['stoneskin']['duration_rounds']==600


@pytest.mark.parametrize('fault', ['none','before','after'])
async def test_real_player_cast_then_new_encounter_command_is_atomic(client,db_session,
        fighter_battle,internal_stoneskin,monkeypatch,fault):
    from services import game_exploration_service as endpoint
    from services.langgraph_client import langgraph_client
    from tests.integration.test_npc_spell_consent import policy,command
    session,hero,combat,headers=fighter_battle
    url,body=await prepare(db_session,fighter_battle)
    await policy(db_session,session,'any_caster')
    response=await client.post(url+'/spell-consent',headers=headers,json=command(fighter_battle))
    assert response.status_code==200,response.text
    cast=await client.post(url+'/spell',headers=headers,json={**body,'target_id':'target'})
    assert cast.status_code==200,cast.text
    await end(client,fighter_battle,combat)
    await db_session.refresh(session)
    dm=AsyncMock(return_value={'success':True,'result':json.dumps({'narrative':'A new guard appears.',
        'needs_check':{'required':False},'state_delta':{'combat_trigger':True,'initial_enemies':[{'name':'New guard','hp':100}]}})})
    monkeypatch.setattr(langgraph_client,'call_dm_agent',dm)
    command_body={'session_id':session.id,'character_id':hero.id,'action_text':'Continue the road',
        'idempotency_key':str(uuid4())}
    commit=endpoint.commit_revisioned
    if fault!='none':
        async def fail(db,session,**kwargs):
            if fault=='after':await commit(db,session,**kwargs)
            raise RuntimeError('new encounter commit fault')
        monkeypatch.setattr(endpoint,'commit_revisioned',fail)
        with pytest.raises(RuntimeError,match='new encounter commit fault'):
            await client.post('/game/action',headers=headers,json=command_body)
        monkeypatch.setattr(endpoint,'commit_revisioned',commit)
        await db_session.refresh(session)
        assert bool(session.game_state.get(LEDGER)) is (fault=='after')
    results=await asyncio.gather(*(client.post('/game/action',headers=headers,json=command_body) for _ in range(2)))
    assert all(r.status_code==200 for r in results),[r.text for r in results]
    assert results[0].json()==results[1].json()
    await db_session.refresh(session);await db_session.refresh(hero)
    assert hero.spell_slots['4th']==hero.equipment['gear'][0]['quantity']==1
    assert session.game_state[LEDGER]['target']['actor']['condition_durations']['stoneskin']['duration_rounds']==600
    assert dm.await_count==(2 if fault=='before' else 1)


@pytest.mark.parametrize('life', ['dead', 'unconscious', 'stable'])
async def test_world_fallen_source_cannot_respawn_healthy(db_session, fighter_battle, life):
    from fastapi import HTTPException
    from services.state_applicator import StateApplicator
    session, hero, _, _ = fighter_battle
    await seeded(db_session, fighter_battle, target_kind='party')
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['source_monster_id'] = 'old-mage'
    session.game_state = {**session.game_state, 'enemies': enemies}
    world = read_gameplay_state(session)
    world.world.entities['old-mage'] = WorldEntity(id='old-mage', name='Mage', kind='npc')
    write_gameplay_state(session, world)
    await db_session.commit()
    await next_encounter(db_session, session)
    await StateApplicator(db_session).apply(session, json.dumps({'narrative':'Source falls.',
        'state_delta':{'world_changes':{'entities':[{'id':'old-mage','name':'Mage','kind':'npc',
            'state':{'hp_current':0,'life_state':life,'dead':life=='dead'}}]}}}), characters=[hero])
    await db_session.commit()
    assert not session.game_state.get(LEDGER) and 'stoneskin' not in hero.conditions
    module = SimpleNamespace(parsed_content={'monsters':[{'id':'old-mage','name':'Mage','hp':1000}]})
    if life == 'dead':
        with pytest.raises(HTTPException) as error:
            await next_encounter(db_session, session, module=module, initial=[{'name':'Mage'}])
        assert error.value.status_code == 409 and '死亡' in error.value.detail
    else:
        await next_encounter(db_session, session, module=module, initial=[{'name':'Mage'}])
        npc = session.game_state['enemies'][0]
        assert npc['hp_current'] == 0 and npc['life_state'] == life and 'unconscious' in npc['conditions']


async def test_multiple_archived_sources_expire_independently(db_session, fighter_battle):
    from services.stoneskin_service import apply_stoneskin
    from services.stoneskin_presence_service import timer_for
    from services.combat_concentration_effect_service import _source_map
    from sqlalchemy.orm.attributes import flag_modified
    session, hero, _, _ = fighter_battle
    await seeded(db_session, fighter_battle, target_kind='party', rounds=2)
    enemies = session.game_state['enemies']
    await set_concentration_with_cleanup(db_session, session, enemies[1], '石皮')
    apply_stoneskin(enemies[1], hero, spell_level=4)
    flag_modified(session, 'game_state')
    await db_session.commit()
    await next_encounter(db_session, session)
    await advance_encounter_stoneskin_time(db_session, session, elapsed_rounds=2)
    await db_session.commit()
    await db_session.refresh(session); await db_session.refresh(hero)
    assert set(session.game_state[LEDGER]) == {'ward'}
    assert timer_for(retained_entities(session)[0])['duration_rounds'] == 598
    assert hero.condition_durations['stoneskin']['duration_rounds'] == 598
    assert [r['caster_id'] for r in _source_map(hero)['stoneskin']] == ['ward']
    await advance_encounter_stoneskin_time(db_session, session, elapsed_rounds=598)
    await db_session.commit()
    await db_session.refresh(session); await db_session.refresh(hero)
    assert not session.game_state.get(LEDGER) and 'stoneskin' not in hero.conditions


@pytest.mark.parametrize('fault', ['before', 'after'])
async def test_offboard_round_commit_recovery_is_atomic(client, db_session, fighter_battle,
        monkeypatch, combat_turn_intent, fault):
    from api.combat import turns
    session, hero, _, headers = fighter_battle
    await seeded(db_session, fighter_battle, target_kind='party', rounds=2)
    combat = await next_encounter(db_session, session)
    enemy_id = session.game_state['enemies'][0]['id']
    combat.turn_order = [{'character_id':enemy_id,'name':'Guard','is_enemy':True,'is_player':False},
                         {'character_id':hero.id,'name':hero.name,'is_enemy':False,'is_player':True}]
    combat.current_turn_index = 1
    await db_session.commit()
    body = await combat_turn_intent(session.id)
    commit = turns.commit_revisioned
    async def fail(db, session, **kwargs):
        if fault == 'after': await commit(db, session, **kwargs)
        raise RuntimeError('offboard clock commit fault')
    monkeypatch.setattr(turns, 'commit_revisioned', fail)
    url = f'/game/combat/{session.id}/end-turn'
    with pytest.raises(RuntimeError, match='offboard clock commit fault'):
        await client.post(url, headers=headers, json=body)
    monkeypatch.setattr(turns, 'commit_revisioned', commit)
    await db_session.refresh(hero)
    assert hero.condition_durations['stoneskin']['duration_rounds'] == (1 if fault=='after' else 2)
    responses = await asyncio.gather(*(client.post(url, headers=headers, json=body) for _ in range(2)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    await db_session.refresh(session); await db_session.refresh(hero)
    assert hero.condition_durations['stoneskin']['duration_rounds'] == 1
    assert retained_entities(session)[0]['class_resources']['_concentration_instance']['timed_effect']['duration_rounds'] == 1


async def test_reentered_source_ticks_on_own_turn_not_round_wrap(client, db_session, fighter_battle,
        monkeypatch, combat_turn_intent):
    session, hero, _, headers = fighter_battle
    await seeded(db_session, fighter_battle, target_kind='party', rounds=3)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['source_monster_id'] = 'old-mage'
    session.game_state = {**session.game_state, 'enemies': enemies}
    world = read_gameplay_state(session)
    world.world.entities['old-mage'] = WorldEntity(id='old-mage', name='Mage', kind='npc')
    write_gameplay_state(session, world)
    await db_session.commit()
    await next_encounter(db_session, session)
    module = SimpleNamespace(parsed_content={'monsters':[{'id':'old-mage','name':'Mage','hp':1000}]})
    combat = await next_encounter(db_session, session, module=module, initial=[{'name':'Mage'}])
    combat.turn_order = [{'character_id':hero.id,'name':hero.name,'is_player':True,'is_enemy':False},
                         {'character_id':'target','name':'Mage','is_player':False,'is_enemy':True}]
    combat.current_turn_index = 1
    await db_session.commit()
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', AsyncMock(return_value={'action_type':'dodge','_planned':True}))
    response = await client.post(f'/game/combat/{session.id}/ai-turn', headers=headers,
        json=await combat_turn_intent(session.id))
    assert response.status_code == 200, response.text
    await db_session.refresh(hero); await db_session.refresh(session)
    assert hero.condition_durations['stoneskin']['duration_rounds'] == 2
    assert not session.game_state.get(LEDGER)


@pytest.mark.parametrize('interrupted', [False, True])
async def test_real_paid_npc_cast_survives_new_encounters_and_party_rest(client, db_session,
        fighter_battle, internal_stoneskin, monkeypatch, interrupted):
    from tests.integration.test_stoneskin_encounter_clock import enemy_cast_setup
    from schemas.gameplay import WorldEvent
    session, hero, combat, headers = fighter_battle
    await friend(db_session, fighter_battle)
    url, body = await enemy_cast_setup(db_session, fighter_battle, monkeypatch, 'other_enemy')
    enemies = deepcopy(session.game_state['enemies'])
    enemies[1]['ai_behavior'] = {'stoneskin_willingness':'same_side'}
    session.game_state = {**session.game_state, 'enemies':enemies}
    await db_session.commit()
    cast = await client.post(url, headers=headers, json=body)
    assert cast.status_code == 200, cast.text
    await end(client, fighter_battle, combat)
    await db_session.refresh(session)
    for _ in range(2):
        combat = await next_encounter(db_session, session)
        await end(client, fighter_battle, combat)
        await db_session.refresh(session)
    source_id, target_id = enemies[0]['id'], enemies[1]['id']
    assert len(retained_entities(session)) == 2
    before = session.game_state[LEDGER][source_id]['actor']
    assert before['spell_slots']['4th'] == before['equipment']['gear'][0]['quantity'] == 1
    if interrupted:
        world = read_gameplay_state(session)
        world.world.events['alarm'] = WorldEvent(id='alarm',due_minute=30,description='Alarm',interrupts_rest=True)
        write_gameplay_state(session,world)
        await db_session.commit()
    rest_url = f'/game/sessions/{session.id}/rest?rest_type=short'
    request = {'request_id':str(uuid4())}
    response = await client.post(rest_url, headers=headers, json=request)
    assert response.status_code == 200, response.text
    assert (await client.post(rest_url, headers=headers, json=request)).json() == response.json()
    await db_session.refresh(session)
    if interrupted:
        source = session.game_state[LEDGER][source_id]['actor']
        target = session.game_state[LEDGER][target_id]['actor']
        assert source['spell_slots']['4th'] == source['equipment']['gear'][0]['quantity'] == 1
        assert target['condition_durations']['stoneskin']['duration_rounds'] == 299
    else:
        assert not session.game_state.get(LEDGER)


async def test_copied_live_source_can_expire_an_archived_target(db_session, fighter_battle):
    session, _, _, _ = fighter_battle
    await seeded(db_session, fighter_battle, target_kind='enemy', rounds=1)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['source_monster_id'] = 'old-mage'
    session.game_state = {**session.game_state, 'enemies':enemies}
    world = read_gameplay_state(session)
    world.world.entities['old-mage'] = WorldEntity(id='old-mage',name='Mage',kind='npc')
    write_gameplay_state(session,world)
    await db_session.commit()
    await next_encounter(db_session, session)
    module = SimpleNamespace(parsed_content={'monsters':[{'id':'old-mage','name':'Mage','hp':1000}]})
    await next_encounter(db_session, session, module=module, initial=[{'name':'Mage'}])
    assert set(session.game_state[LEDGER]) == {'ward'}
    live = deepcopy(session.game_state['enemies'])
    await advance_stoneskin_clock(db_session,session,live[0],enemies=live)
    await db_session.commit()
    await db_session.refresh(session)
    assert not session.game_state.get(LEDGER) and session.game_state['enemies'][0]['concentration'] is None


async def test_elsewhere_party_source_keeps_ticking_offboard(client, db_session, fighter_battle,
        monkeypatch, combat_turn_intent):
    session, hero, _, headers = fighter_battle
    await friend(db_session, fighter_battle)
    await seeded(db_session,fighter_battle,source_kind='party',target_kind='enemy',rounds=2)
    hero.class_resources = {**hero.class_resources,'current_location_id':'elsewhere'}
    await db_session.commit()
    combat = await next_encounter(db_session,session)
    assert hero.id not in combat.entity_positions
    assert hero.id not in {r['character_id'] for r in combat.turn_order}
    # The fixture companion remains the party's local combatant. A real AI
    # end-of-round command advances the absent caster, without inventing a turn.
    enemy_id = session.game_state['enemies'][0]['id']
    combat.turn_order = [r for r in combat.turn_order if r['character_id'] != enemy_id] + [
        {'character_id':enemy_id,'name':'Guard','is_enemy':True,'is_player':False}]
    combat.current_turn_index = len(combat.turn_order)-1
    await db_session.commit()
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision',AsyncMock(return_value={'action_type':'dodge','_planned':True}))
    response = await client.post(f'/game/combat/{session.id}/ai-turn',headers=headers,
        json=await combat_turn_intent(session.id))
    assert response.status_code == 200,response.text
    await db_session.refresh(session); await db_session.refresh(hero)
    assert hero.class_resources['_concentration_instance']['timed_effect']['duration_rounds'] == 1
    assert session.game_state[LEDGER]['ward']['actor']['condition_durations']['stoneskin']['duration_rounds'] == 1


@pytest.mark.parametrize('reenter', [False, True])
async def test_world_health_change_at_roster_replacement_ends_old_source(db_session, fighter_battle, reenter):
    session, hero, _, _ = fighter_battle
    await seeded(db_session,fighter_battle,target_kind='party')
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['source_monster_id'] = 'old-mage'
    session.game_state = {**session.game_state,'enemies':enemies}
    world = read_gameplay_state(session)
    world.world.entities['old-mage'] = WorldEntity(id='old-mage',name='Mage',kind='npc',
        state={'hp_current':0,'life_state':'unconscious'})
    write_gameplay_state(session,world)
    await db_session.commit()
    module = SimpleNamespace(parsed_content={'monsters':[{'id':'old-mage','name':'Mage','hp':1000}]})
    await next_encounter(db_session,session,module=module if reenter else None,
        initial=[{'name':'Mage'}] if reenter else None)
    await db_session.refresh(hero)
    assert 'stoneskin' not in hero.conditions and not session.game_state.get(LEDGER)
    if reenter:
        npc = session.game_state['enemies'][0]
        assert npc['hp_current'] == 0 and npc['concentration'] is None
