"""Normal casting and private appearance interactions under initiative."""
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, reset_turn_state
from services.exploration_disguise_service import disguise_save_dc
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import advance_clock_interval, enter_combat_clock, world_tick
from services.spell_service import spell_service
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_combat_minor_illusion import send
from tests.integration.test_exploration_disguise import apparent, cast_command, enable, interaction, submit
from tests.integration.test_exploration_illusion_interaction import observe, two_observers  # noqa: F401
from tests.integration.test_exploration_illusion_transitions import enter_illusion_battle
from tests.integration.test_exploration_narrative_cantrips import cantrip_scene, endpoint  # noqa: F401
from tests.integration.test_instant_counterspell import counter_battle, spell_battle, start  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt, react

pytestmark = pytest.mark.integration


def command(actor, combat, *, resource='slot', level=1, build='slimmer'):
    return {'request_id':str(uuid4()), 'combat_id':str(combat.id), 'expected_turn_token':turn_token(combat),
        'caster_id':str(actor.id), 'spell_name':'易容术', 'spell_level':level,
        'disguise_cast':{'appearance':{'height_inches':-12,'build':build,'outfit':'formal'}, 'resource':resource}}


def battle_action(view, actor, subject, operation, **fields):
    battle = {key:view['battle'][key] for key in ('combat_id','expected_turn_token','expected_combat_revision')}
    return interaction(view,actor,subject,operation,battle=battle,**fields)


async def open_battle(client, db, observers, *, trusted=True):
    combat, _ = await enter_illusion_battle(client,db,observers,trusted=trusted,cast_before=False)
    order = combat.turn_order
    combat.turn_order = [order[1],order[0],order[2]]
    await db.commit()
    return combat


@pytest.mark.parametrize('precast, trusted', [(False, True), (True, True), (False, False)])
async def test_disguise_moves_and_keeps_observer_knowledge_through_combat_exit(
        client,db_session,two_observers,combat_server_dice,monkeypatch,precast,trusted):
    session,caster,visitor,owner,guest = two_observers
    await enable(db_session,caster)
    prior = None
    if precast:
        view = await observe(client,session,caster,owner)
        await submit(client,session,owner,cast_command(view,caster))
        prior = (await observe(client,session,caster,owner))['dismissible_disguise_id']
        await db_session.refresh(session)
    combat = await open_battle(client,db_session,two_observers,trusted=trusted)
    clock = read_gameplay_state(session).adjudication.combat_clock
    assert bool(clock.contact_anchor) is trusted
    route = f'/game/combat/{session.id}'
    if not precast:
        body = command(caster,combat,level=2)
        staged = await send(client,route+'/spell-roll',owner,body)
        assert 'disguise_cast' not in staged.text
        assert apparent(await observe(client,session,visitor,guest),caster)['description']=='深蓝头巾，着灰袍'
        confirm = {'pending_spell_id':staged.json()['pending_spell_id']}
        done = await send(client,route+'/spell-confirm',owner,confirm)
        assert done.json()['turn_state']['action_used']
        assert (await send(client,route+'/spell-roll',owner,body)).content==staged.content
        assert (await send(client,route+'/spell-confirm',owner,confirm)).content==done.content
        await db_session.refresh(caster)
        assert caster.spell_slots=={'1st':2,'2nd':0}
    stale = await observe(client,session,visitor,guest)
    assert '礼服' in apparent(stale,caster)['description'] and 'battle' not in stale
    position = {'request_id':str(uuid4()),'combat_id':str(combat.id),'entity_id':str(caster.id),
        'expected_turn_token':turn_token(combat),'to_x':6,'to_y':5}
    await send(client,route+'/move',owner,position)
    await db_session.refresh(combat)
    await send(client,route+'/end-turn',owner,{'request_id':str(uuid4()),'combat_id':str(combat.id),
        'expected_turn_token':turn_token(combat)})
    view = await observe(client,session,visitor,guest)
    assert apparent(view,caster)['point']['x']==6 and not apparent(view,caster)['can_touch']
    inspect = battle_action(view,visitor,caster,'examine')
    invalid = {**inspect,'operation':'touch'}
    combat_server_dice(d20=[15])
    dice = dice_spy(monkeypatch)
    assert (await client.post(endpoint(session),headers=guest,json=invalid)).status_code==409
    assert not dice.call_count
    reply = await submit(client,session,guest,inspect)
    assert reply.json()['elapsed_seconds']==0
    assert reply.json()['investigation']=={'dc':15,'d20':15,'total':15,'success':True}
    assert (await submit(client,session,guest,inspect)).content==reply.content
    assert sum(item.args==(1,20) for item in dice.call_args_list)==1
    await db_session.refresh(combat)
    assert get_turn_state(combat,visitor.id)['action_used']
    assert not get_turn_state(combat,visitor.id).get('object_interaction_used')
    private = apparent(await observe(client,session,visitor,guest),caster)
    assert private['discerned'] and private['description']=='深蓝头巾，着灰袍'
    assert (await client.post(endpoint(session),headers=owner,json=inspect)).status_code==403
    shared = await client.get(route,headers=owner)
    assert 'disguise_save_dc' not in shared.text and 'discerned_by' not in shared.text
    old = (await observe(client,session,caster,owner))['dismissible_disguise_id']
    assert prior is None or prior==old
    await send(client,route+'/end',owner,{'request_id':str(uuid4()),'combat_id':str(combat.id)})
    await db_session.refresh(session)
    remaining = read_gameplay_state(session).adjudication.disguises[caster.id]
    assert remaining.cast_id==old and remaining.expires_at_tick==600+int(precast)
    after = await observe(client,session,visitor,guest)
    assert after['world_tick']==1+int(precast)
    if trusted:
        assert apparent(after,caster)==private
    else:
        assert 'visible_appearances' not in after
    assert (await submit(client,session,guest,inspect)).content==reply.content


async def test_battle_touch_and_owner_dismissal_each_use_an_action(client,db_session,two_observers):
    session,caster,visitor,owner,guest = two_observers
    await enable(db_session,caster)
    combat = await open_battle(client,db_session,two_observers)
    route = f'/game/combat/{session.id}'
    await send(client,route+'/spell',owner,command(caster,combat))
    await db_session.refresh(combat)
    combat.current_turn_index=1
    await db_session.commit()
    view = await observe(client,session,visitor,guest)
    touch = battle_action(view,visitor,caster,'touch')
    answer = await submit(client,session,guest,touch)
    assert answer.json()['elapsed_seconds']==0 and 'investigation' not in answer.json()
    await db_session.refresh(combat)
    assert get_turn_state(combat,visitor.id)['action_used']
    assert not get_turn_state(combat,visitor.id).get('object_interaction_used')
    own = await observe(client,session,caster,owner)
    wrong = battle_action(await observe(client,session,visitor,guest),visitor,caster,'dismiss',
        effect_id=own['dismissible_disguise_id'])
    assert (await client.post(endpoint(session),headers=guest,json=wrong)).status_code==403
    combat.current_turn_index=0
    combat.round_number=2
    reset_turn_state(combat,caster.id)
    await db_session.commit()
    view = await observe(client,session,caster,owner)
    dismiss = battle_action(view,caster,caster,'dismiss',effect_id=view['dismissible_disguise_id'])
    response = await submit(client,session,owner,dismiss)
    assert response.json()['elapsed_seconds']==0 and response.json()['world_tick']==0
    await db_session.refresh(combat)
    assert get_turn_state(combat,caster.id)['action_used']
    assert 'dismissible_disguise_id' not in await observe(client,session,caster,owner)


@pytest.mark.parametrize('answer',['decline','counterspell'])
@pytest.mark.parametrize('extended', [False, True])
async def test_battle_counterspell_does_not_install_appearance_until_settled(
        client,db_session,counter_battle,answer,extended):
    session,caster,combat,headers,_ = counter_battle
    caster.known_spells=[*caster.known_spells,'Disguise Self']
    caster.prepared_spells=[*caster.prepared_spells,'Disguise Self']
    slot=caster.spell_slots['1st']
    if extended:
        caster.char_class, caster.level = 'Sorcerer', 5
        caster.class_resources = {**(caster.class_resources or {}), 'sorcery_points': 1,
            'metamagic_known': ['extended', 'subtle']}
    frozen_dc=disguise_save_dc(caster,spell_service.get('易容术'),'slot')
    enter_combat_clock(session,combat)
    await db_session.commit()
    body=command(caster,combat)
    if extended:
        body['metamagic'] = 'extended'
    description = '银色眉饰，铜扣护肩'
    accessory = '一顶红丝绒钟形帽'
    body['disguise_cast']['appearance'].update(outfit='custom',appearance_description=description, illusory_accessories=[accessory])
    waiting,suffix,original=await start(client,(session,caster,combat,headers,body),direct=answer=='decline')
    assert waiting['action']=='reaction_prompt' and waiting['pending_save']
    assert description not in str(waiting) and accessory not in str(waiting)
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert caster.spell_slots['1st']==slot-1
    assert not read_gameplay_state(session).adjudication.disguises
    caster.ability_scores={**caster.ability_scores,'int':6}
    await db_session.commit()
    saved=await prompt(client,session,caster,headers)
    payload=choice(caster,combat,saved,answer,**({'spell_slot_level':3} if answer=='counterspell' else {}))
    reaction=await react(client,session,headers,payload)
    assert not reaction['pending_save']
    replay=await send(client,f'/game/combat/{session.id}'+suffix,headers,original)
    await db_session.refresh(session)
    await db_session.refresh(caster)
    effects=read_gameplay_state(session).adjudication.disguises
    assert caster.spell_slots['1st']==slot-1 and world_tick(session)==0
    if extended:
        assert caster.class_resources['sorcery_points'] == 0
    if answer=='counterspell':
        effect=effects[caster.id]
        assert effect.appearance.model_dump()==body['disguise_cast']['appearance']
        assert effect.spell_save_dc==frozen_dc and effect.expires_at_tick==(1200 if extended else 600)
    else:
        assert replay.json()['dice_result']['counterspelled'] and not effects


@pytest.mark.parametrize('prepared,feat,legacy', [
    (False, False, False), (False, True, False), (True, False, True),
])
async def test_battle_disguise_resources_match_payment_and_are_private(
        client, db_session, two_observers, prepared, feat, legacy):
    session, caster, _, owner, guest = two_observers
    await enable(db_session, caster)
    caster.prepared_spells = ['Disguise Self'] if prepared else []
    if feat:
        caster.feats = [{'name': 'Magic Initiate', 'spellcasting_class': 'Bard',
            'spell': 'Disguise Self', 'cantrips': ['Minor Illusion', 'Mage Hand']}]
        caster.class_resources = {**(caster.class_resources or {}), 'magic_initiate_spell_uses_remaining': 1}
    await db_session.commit()
    outside = await observe(client, session, caster, owner)
    assert 'combat_disguise_slots' not in outside
    combat = await open_battle(client, db_session, two_observers)
    if legacy:
        state = read_gameplay_state(session)
        state.adjudication.combat_clock = None
        write_gameplay_state(session, state)
        await db_session.commit()
    view = await observe(client, session, caster, owner)
    assert 'disguise_slots' not in view
    choices = ([{'level': 1, 'resource': 'slot', 'remaining': 2}, {'level': 2, 'resource': 'slot', 'remaining': 1}]
        if prepared else [{'level': 1, 'resource': 'magic_initiate', 'remaining': 1}] if feat else [])
    assert view['combat_disguise_slots'] == choices
    forbidden = await client.get(f'{endpoint(session)}/{caster.id}', headers=guest)
    assert forbidden.status_code == 403 and 'combat_disguise_slots' not in forbidden.json()
    route = f'/game/combat/{session.id}/spell'
    if not prepared:
        denied = await client.post(route, headers=owner, json=command(caster, combat))
        assert denied.status_code == 400, denied.text
        await db_session.refresh(caster)
        await db_session.refresh(combat)
        assert caster.spell_slots == {'1st': 2, '2nd': 1}
        assert not get_turn_state(combat, caster.id).get('action_used')
    if choices:
        response = await send(client, route, owner, command(caster, combat, resource=choices[0]['resource']))
        assert response.json()['turn_state']['action_used']
        after = await observe(client, session, caster, owner)
        assert after['combat_disguise_slots'] == ([{**choices[0], 'remaining': 1}, choices[1]] if prepared else [])


@pytest.mark.parametrize('resource',['slot','magic_initiate'])
async def test_battle_disguise_pays_only_requested_source(client,db_session,two_observers,resource):
    session,caster,visitor,owner,_ = two_observers
    await enable(db_session,caster)
    caster.ability_scores={**caster.ability_scores,'cha':16}
    caster.feats=[{'name':'Magic Initiate','spellcasting_class':'Bard','spell':'Disguise Self',
        'cantrips':['Minor Illusion','Mage Hand']}]
    caster.class_resources={**(caster.class_resources or {}),'magic_initiate_spell_uses_remaining':1}
    await db_session.commit()
    combat=await open_battle(client,db_session,two_observers)
    route=f'/game/combat/{session.id}/spell'
    body=command(caster,combat,resource=resource)
    description = '银线刺绣的深绿上衣'
    if resource == 'magic_initiate':
        body['disguise_cast']['appearance'].update(outfit='custom',appearance_description=description)
    assert (await client.post(route,headers=owner,json={**body,'target_id':str(visitor.id)})).status_code==400
    response=await send(client,route,owner,body)
    assert (await send(client,route,owner,body)).content==response.content
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert caster.spell_slots['1st']==2-int(resource=='slot')
    assert caster.class_resources['magic_initiate_spell_uses_remaining']==int(resource=='slot')
    effect = read_gameplay_state(session).adjudication.disguises[caster.id]
    assert effect.spell_save_dc == (15 if resource == 'slot' else 13)
    assert effect.appearance.appearance_description == (description if resource == 'magic_initiate' else None)
    assert description not in response.text


async def test_delayed_appearance_keeps_original_dc_and_expiry_starts_at_completion(
        client,db_session,two_observers,combat_server_dice):
    session,caster,_,owner,_ = two_observers
    await enable(db_session,caster)
    combat=await open_battle(client,db_session,two_observers)
    caster.conditions=['slowed']
    await db_session.commit()
    combat_server_dice(d20=[11])
    route=f'/game/combat/{session.id}'
    body=command(caster,combat)
    description = '银灰面纱和有划痕的护腕'
    body['disguise_cast']['appearance'].update(outfit='custom',appearance_description=description)
    initial=(await send(client,route+'/spell',owner,body)).json()
    assert initial['dice_detail']['slow_spell_delayed'] and initial['remaining_slots']['1st']==1
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert not read_gameplay_state(session).adjudication.disguises
    combat.round_number=2
    reset_turn_state(combat,caster.id)
    caster.ability_scores={**caster.ability_scores,'int':8}
    await advance_clock_interval(db_session,session,'disguise-slow-round')
    await db_session.commit()
    saved=await client.get(route,headers=owner)
    finish,=saved.json()['turn_states'][caster.id]['slow_spell_completions']
    response=(await send(client,route+'/spell-confirm',owner,{'pending_spell_id':finish['pending_spell_id']})).json()
    assert response['remaining_slots']['1st']==1 and response['turn_state']['action_used']
    await db_session.refresh(session)
    effect=read_gameplay_state(session).adjudication.disguises[caster.id]
    assert effect.spell_save_dc==15 and effect.expires_at_tick==601
    assert effect.appearance.appearance_description == description
