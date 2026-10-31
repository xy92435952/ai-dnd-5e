import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from tests.integration.test_mage_armor import knight, fighter_battle  # noqa: F401
from tests.integration.test_mage_armor_commands import setup as armor_setup
from tests.integration.test_stoneskin import prepare, internal_stoneskin, friend  # noqa: F401

pytestmark = pytest.mark.integration


async def hold_request(client, hero, headers, *, index=0, category='weapon', held=False, allow_action=False):
    response = await client.get(f'/characters/{hero.id}', headers=headers)
    assert response.status_code == 200, response.text
    item = response.json()['equipment']['weapons' if category=='weapon' else 'gear'][index]
    return {**response.json()['command_context'],'request_id':str(uuid4()),'item_index':index,
        'item_name':item if isinstance(item,str) else item['name'],'item_category':category,
        'item_snapshot':item,'held':held,'allow_action':allow_action}


@pytest.mark.parametrize('stone', [False,True])
@pytest.mark.parametrize('route', ['spell','spell-roll','ready-action'])
async def test_full_hands_block_cast_then_stow_uses_real_interaction(client, db_session,
        fighter_battle, internal_stoneskin, stone, route):
    session, hero, combat, headers = fighter_battle
    url, body = await (prepare if stone else knight)(db_session,fighter_battle)
    hero.equipment = {**hero.equipment,'weapons':[{'name':'Dagger','equipped':True}],
        'shield':{'name':'Shield','equipped':True}}
    await db_session.commit()
    if route=='ready-action': body.update(action_type='spell',trigger='target_moves')
    before = deepcopy((hero.equipment,hero.spell_slots,hero.class_resources))
    rejected = await client.post(url+'/'+route,headers=headers,json=body)
    assert rejected.status_code == 400 and '空手' in rejected.text,rejected.text
    await db_session.refresh(hero); await db_session.refresh(combat)
    assert (hero.equipment,hero.spell_slots,hero.class_resources)==before and not combat.turn_states
    request = await hold_request(client,hero,headers)
    moved = await client.post(f'/characters/{hero.id}/held-item',headers=headers,json=request)
    assert moved.status_code==200 and moved.json()['cost']=='object_interaction',moved.text
    accepted = await client.post(url+'/'+route,headers=headers,json=body)
    assert accepted.status_code==200,accepted.text
    if route=='spell-roll':
        accepted = await client.post(url+'/spell-confirm',headers=headers,
            json={'pending_spell_id':accepted.json()['pending_spell_id']})
        assert accepted.status_code==200,accepted.text
    await db_session.refresh(hero); await db_session.refresh(combat)
    slot = '4th' if stone else '1st'
    assert hero.spell_slots[slot]==before[1][slot]-1
    assert combat.turn_states[hero.id]['object_interaction_used'] and combat.turn_states[hero.id]['action_used']
    assert (await client.post(f'/characters/{hero.id}/held-item',headers=headers,json=request)).json()==moved.json()


async def test_focus_draw_outside_combat_preserves_legacy_item_and_enables_cast(client,db_session,fighter_battle):
    _,hero,_,headers=fighter_battle
    url,_=await armor_setup(client,db_session,fighter_battle)
    hero.char_class,hero.subclass='Wizard',None
    hero.equipment={'gear':['Arcane Focus'],'weapons':[{'name':'Dagger','equipped':True}],'gold':123}
    await db_session.commit()
    options=await client.get(url,headers=headers)
    assert options.status_code==200 and '拿出' in options.json()['cast_reason'],options.text
    request=await hold_request(client,hero,headers,category='gear',held=True)
    responses=await asyncio.gather(*(client.post(f'/characters/{hero.id}/held-item',headers=headers,json=request) for _ in range(2)))
    assert all(r.status_code==200 for r in responses),[r.text for r in responses]
    assert responses[0].json()==responses[1].json() and responses[0].json()['cost']=='none'
    await db_session.refresh(hero)
    assert hero.equipment['gear'][0]['held'] and hero.equipment['gear'][0]['quantity']==1
    assert hero.equipment['gold']==123
    from tests.integration.test_mage_armor_commands import command
    cast=await command(client,url,headers,operation='cast',target_id=hero.id,spell_level=1)
    assert cast.status_code==200,cast.text
    await db_session.refresh(hero)
    assert hero.spell_slots['1st']==2 and 'mage_armor' in hero.conditions


async def test_grapple_occupancy_is_shared_by_preview_and_confirmation(client,db_session,fighter_battle):
    session,hero,_,headers=fighter_battle
    url,body=await knight(db_session,fighter_battle)
    hero.equipment={**hero.equipment,'weapons':[{'name':'Dagger','equipped':True}]}
    proposed=await client.post(url+'/spell-roll',headers=headers,json=body)
    assert proposed.status_code==200,proposed.text
    enemies=deepcopy(session.game_state['enemies'])
    enemies[0]['conditions']=['grappled']
    enemies[0]['condition_durations']={'grappled':{'source_id':hero.id}}
    session.game_state={**session.game_state,'enemies':enemies}
    await db_session.commit()
    snapshot=await client.get(url,headers=headers)
    assert '空手' in snapshot.json()['entities'][hero.id]['spell_material_status']['5e_2014:spell:mage-armor']
    result=await client.post(url+'/spell-confirm',headers=headers,json={'pending_spell_id':proposed.json()['pending_spell_id']})
    assert result.status_code==200 and result.json()['cancelled'],result.text
    await db_session.refresh(hero)
    assert hero.spell_slots['1st']==3 and 'mage_armor' not in hero.conditions
    # Cancellation unblocks the real inventory endpoint, rather than leaving an
    # unpaid proposal that prevents all equipment recovery.
    request=await hold_request(client,hero,headers)
    result=await client.post(f'/characters/{hero.id}/held-item',headers=headers,json=request)
    assert result.status_code==200,result.text


async def test_paid_ready_release_needs_no_second_material_hand_or_verbal_component(client,db_session,
        fighter_battle,combat_turn_intent):
    from services.character_control_service import set_character_control
    from tests.ready_trigger_helpers import post_with_ready_release
    session,hero,combat,headers=fighter_battle
    url,body=await knight(db_session,fighter_battle)
    ally=await friend(db_session,fighter_battle)
    set_character_control(session,ally,user_id=hero.user_id)
    combat.turn_order=[combat.turn_order[0],{'character_id':ally.id,'name':ally.name,'is_player':True},combat.turn_order[1]]
    combat.entity_positions={**combat.entity_positions,ally.id:{'x':4,'y':6}}
    await db_session.commit()
    declared=await client.post(url+'/ready-action',headers=headers,json={**body,
        'action_type':'spell','trigger':'target_moves','target_id':ally.id})
    assert declared.status_code==200,declared.text
    await db_session.refresh(hero)
    hero.equipment={'gear':[],'weapons':[{'name':'Dagger','equipped':True}], 'shield':{'name':'Shield'}}
    hero.conditions=[*hero.conditions,'silenced']
    await db_session.commit()
    ended=await client.post(url+'/end-turn',headers=headers,json=await combat_turn_intent(session.id))
    assert ended.status_code==200,ended.text
    moved=await post_with_ready_release(client,url,'/move',headers=headers,
        json={'entity_id':ally.id,'to_x':5,'to_y':6,**await combat_turn_intent(session.id)})
    assert moved.status_code==200,moved.text
    await db_session.refresh(hero);await db_session.refresh(ally)
    assert hero.spell_slots['1st']==2 and 'mage_armor' in ally.conditions


@pytest.mark.parametrize('after_commit', [False, True])
async def test_legacy_focus_draw_commit_fault_replays_one_identity(client, db_session,
        fighter_battle, monkeypatch, after_commit):
    from sqlalchemy.ext.asyncio import AsyncSession
    session, hero, combat, headers = fighter_battle
    await knight(db_session, fighter_battle)
    hero.equipment = {'gear': ['Arcane Focus']}
    await db_session.commit()
    request = await hold_request(client, hero, headers, category='gear', held=True)
    url = f'/characters/{hero.id}/held-item'
    original = AsyncSession.commit
    async def fail(db):
        if db.info.get('character_mutation_deferred_commit'):
            if after_commit:
                await original(db)
            raise RuntimeError('focus commit fault')
        await original(db)
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, 'commit', fail)
        with pytest.raises(RuntimeError, match='focus commit fault'):
            await client.post(url, headers=headers, json=request)
    for row in (session, hero, combat):
        await db_session.refresh(row)
    assert session.session_revision == int(after_commit)
    assert isinstance(hero.equipment['gear'][0], dict) is after_commit
    uid = hero.equipment['gear'][0]['instance_id'] if after_commit else None
    retries = await asyncio.gather(*(client.post(url, headers=headers, json=request) for _ in range(2)))
    assert all(res.status_code == 200 for res in retries), [res.text for res in retries]
    assert retries[0].json() == retries[1].json()
    if uid:
        assert retries[0].json()['item_id'] == uid
    for row in (session, hero, combat):
        await db_session.refresh(row)
    assert session.session_revision == session.combat_revision == 1
    assert len(hero.equipment['gear']) == 1 and hero.equipment['gear'][0]['quantity'] == 1
    assert combat.turn_states[hero.id]['object_interaction_used']
    assert not combat.turn_states[hero.id]['action_used']


async def test_second_focus_interaction_uses_action_and_cannot_then_cast(client, db_session, fighter_battle):
    _, hero, _, headers = fighter_battle
    cast_url, cast_body = await knight(db_session, fighter_battle)
    hero.equipment = {'gear': ['Component Pouch', 'Arcane Focus']}
    await db_session.commit()
    url = f'/characters/{hero.id}/held-item'
    draw = await hold_request(client, hero, headers, index=1, category='gear', held=True)
    assert (await client.post(url, headers=headers, json=draw)).status_code == 200
    stow = await hold_request(client, hero, headers, index=1, category='gear')
    rejected = await client.post(url, headers=headers, json=stow)
    assert rejected.status_code == 400 and '明确选择消耗动作' in rejected.text
    stow['allow_action'] = True
    accepted = await client.post(url, headers=headers, json=stow)
    assert accepted.status_code == 200 and accepted.json()['cost'] == 'action', accepted.text
    result = await client.post(cast_url+'/spell', headers=headers, json=cast_body)
    assert result.status_code == 400 and '行动' in result.text
    await db_session.refresh(hero)
    assert hero.spell_slots['1st'] == 3


async def test_focus_command_control_handoff_applies_outside_combat(client, db_session, fighter_battle):
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    session, hero, _, headers = fighter_battle
    await armor_setup(client, db_session, fighter_battle)
    hero.equipment = {'gear': ['Arcane Focus']}
    guest = User(username='focus-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, role='host', character_id=hero.id),
        SessionMember(session_id=session.id, user_id=guest.id, role='player')])
    set_character_control(session, hero, user_id=hero.user_id)
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    url = f'/characters/{hero.id}/held-item'
    request = await hold_request(client, hero, headers, category='gear', held=True)
    assert (await client.post(url, headers=guest_headers, json=request)).status_code == 403
    accepted = await client.post(url, headers=headers, json=request)
    assert accepted.status_code == 200, accepted.text
    await db_session.refresh(session)
    set_character_control(session, hero, user_id=guest.id)
    await db_session.commit()
    assert (await client.post(url, headers=headers, json=request)).status_code == 403
    stow = await hold_request(client, hero, guest_headers, category='gear')
    result = await client.post(url, headers=guest_headers, json=stow)
    assert result.status_code == 200 and result.json()['cost'] == 'none', result.text


async def test_npc_full_hands_do_not_open_consent_or_counterspell(client, db_session, fighter_battle,
        internal_stoneskin, monkeypatch):
    from unittest.mock import Mock
    from api.combat import ai_turn_spell
    from tests.integration.test_stoneskin_encounter_clock import enemy_cast_setup
    session, _, combat, headers = fighter_battle
    url, body = await enemy_cast_setup(db_session, fighter_battle, monkeypatch, 'other_party')
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['equipment'].update(weapons=[{'name':'Dagger','equipped':True}], shield={'name':'Shield'})
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    counterspell = Mock(wraps=ai_turn_spell.build_counterspell_prompt)
    monkeypatch.setattr(ai_turn_spell, 'build_counterspell_prompt', counterspell)
    response = await client.post(url, headers=headers, json=body)
    assert response.status_code == 200, response.text
    counterspell.assert_not_called()
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert not combat.grid_data.get('_spell_consents')
    source = session.game_state['enemies'][0]
    assert source['spell_slots']['4th'] == 2 and source['equipment']['gear'][0]['quantity'] == 2


@pytest.mark.parametrize('after_commit', [False, True])
async def test_unpaid_cancellation_commit_fault_and_original_replay(client, db_session,
        fighter_battle, monkeypatch, after_commit):
    from api.combat import spell_rolls
    _, hero, combat, headers = fighter_battle
    url, body = await knight(db_session, fighter_battle)
    proposed = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert proposed.status_code == 200, proposed.text
    confirmation = {'pending_spell_id': proposed.json()['pending_spell_id']}
    hero.equipment = {**hero.equipment, 'weapons':[{'name':'Dagger','equipped':True}], 'shield':{'name':'Shield'}}
    await db_session.commit()
    original = spell_rolls.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('cancellation response lost')
    with monkeypatch.context() as patch:
        patch.setattr(spell_rolls, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='cancellation response lost'):
            await client.post(url+'/spell-confirm', headers=headers, json=confirmation)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.spell_slots['1st'] == 3
    assert bool(combat.turn_states[hero.id].get('pending_spell')) is not after_commit
    result = await client.post(url+'/spell-confirm', headers=headers, json=confirmation)
    assert result.status_code == 200 and result.json()['cancelled'], result.text
    # Even after fixing the physical cause, an old confirmation only replays
    # its original cancellation; a fresh intent is required to cast.
    request = await hold_request(client, hero, headers)
    assert (await client.post(f'/characters/{hero.id}/held-item', headers=headers, json=request)).status_code == 200
    assert (await client.post(url+'/spell-confirm', headers=headers, json=confirmation)).json() == result.json()
    fresh = await client.post(url+'/spell', headers=headers, json={**body, 'request_id': str(uuid4())})
    assert fresh.status_code == 200, fresh.text
    await db_session.refresh(hero)
    assert hero.spell_slots['1st'] == 2 and 'mage_armor' in hero.conditions
