"""Paid appearance spells stay dormant until a perceptible movement trigger."""
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.combat_ready_trigger_service import PROMPT
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from services.long_casting_clock_service import enter_combat_clock
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_combat_disguise import enable, open_battle
from tests.integration.test_combat_minor_illusion import send
from tests.integration.test_exploration_illusion_interaction import observe, two_observers  # noqa: F401
from tests.integration.test_exploration_narrative_cantrips import cantrip_scene  # noqa: F401
from tests.integration.test_instant_counterspell import counter_battle, spell_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice, prompt
from tests.integration.test_ready_trigger_choice import choice


pytestmark = pytest.mark.integration


def declaration(actor, combat, mover_id, variant, *, resource='slot'):
    fields = ({'spell_name':'易容术','spell_level':1,
        'disguise_cast':{'appearance':{'height_inches':12,'outfit':'traveler','build':'broader'},'resource':resource}}
        if variant == 'disguise' else {'spell_name':'次级幻象','spell_level':0,
        'illusion_placement':{'mode':variant,'option_id':'chair' if variant == 'image' else 'footsteps',
            'point':{'x':7,'y':5,'z':0}}})
    return {'entity_id':actor.id,'target_id':mover_id,'action_type':'spell','combat_id':combat.id,
        'expected_turn_token':turn_token(combat),'request_id':str(uuid4()),**fields}


async def end_turn(client, route, owner, combat):
    await send(client, route+'/end-turn', owner, {'combat_id':combat.id,
        'expected_turn_token':turn_token(combat),'request_id':str(uuid4())})


def movement(combat, mover, x):
    return {'entity_id':mover.id,'to_x':x,'to_y':5,'combat_id':combat.id,
        'expected_turn_token':turn_token(combat),'request_id':str(uuid4())}


async def waiting_choice(client, route, owner, actor):
    response = await client.get(route, headers=owner)
    assert response.status_code == 200
    return response.json()['turn_states'][actor.id][PROMPT]


@pytest.mark.parametrize('variant, resource, description', [
    ('image','slot',None), ('sound','slot',None), ('disguise','slot',None), ('disguise','magic_initiate',None),
    ('disguise','slot','佩黑银胸针，披黄褐色短斗篷'),
    ('image','slot','一只捆着麻绳的陶罐'), ('sound','slot','金属钥匙轻轻碰撞声'),
    ('scheduled_sound','slot',None), ('combined','slot',None),
])
async def test_ignore_then_release_keeps_original_dc_payment_and_effect(
        client, db_session, two_observers, monkeypatch, variant, resource, description):
    session, caster, visitor, owner, guest = two_observers
    await enable(db_session,caster)
    combined = variant == 'combined'
    if combined:
        caster.level, caster.subclass = 2, 'Illusion'
        await db_session.commit()
    if resource == 'magic_initiate':
        caster.ability_scores = {**caster.ability_scores, 'cha':16}
        caster.feats = [{'name':'Magic Initiate','spellcasting_class':'Bard','spell':'Disguise Self',
            'cantrips':['Minor Illusion','Mage Hand']}]
        caster.class_resources = {**(caster.class_resources or {}),'magic_initiate_spell_uses_remaining':1}
        await db_session.commit()
    combat = await open_battle(client,db_session,two_observers)
    route = f'/game/combat/{session.id}'
    scheduled = variant == 'scheduled_sound'
    variant = 'sound' if scheduled else 'image' if combined else variant
    payload = declaration(caster,combat,visitor.id,variant,resource=resource)
    if scheduled:
        payload['illusion_placement'].update(option_id='scheduled', sound_schedule=[
            {'offset_rounds': 0, 'description': '木耳坠叩在桌面上', 'sound_volume':'scream'},
            {'offset_rounds': 2, 'description': '木耳坠第二声叩响', 'sound_volume':'whisper'},
        ])
    if combined:
        payload['illusion_placement']['accompanying_sound'] = {
            'sound_schedule': [{'offset_rounds': 0, 'description': '扣锁声落下'}]}
    if description and variant == 'disguise':
        payload['disguise_cast']['appearance'].update(outfit='custom', appearance_description=description)
    elif description:
        payload['illusion_placement'].update(option_id='custom', illusion_description=description)
    dice = dice_spy(monkeypatch)
    staged = await send(client,route+'/ready-action',owner,payload)
    assert staged.json()['concentration_started'] and staged.json()['turn_state']['action_used']
    assert all(word not in staged.text for word in ('"ready_illusion_cast":','"illusion_placement":','"disguise_cast":'))
    if description:
        assert description not in staged.text
    assert (await send(client,route+'/ready-action',owner,payload)).content == staged.content
    assert (await client.post(route+'/ready-action',headers=guest,json=payload)).status_code == 403
    await db_session.refresh(session)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.concentration.startswith('准备法术:')
    expected_slots = {'1st':1 if variant=='disguise' and resource=='slot' else 2,'2nd':1}
    assert caster.spell_slots == expected_slots
    if resource == 'magic_initiate':
        assert caster.class_resources['magic_initiate_spell_uses_remaining'] == 0
    before = read_gameplay_state(session).adjudication
    assert not before.disguises and not before.narrative_cantrips
    held = get_turn_state(combat,caster.id)['ready_action']
    expected_dc = 13 if resource == 'magic_initiate' else 15
    assert held['ready_illusion_cast']['dc'] == expected_dc
    caster.ability_scores = {**caster.ability_scores, 'int':6,'cha':6}
    caster.derived = calc_derived(caster.char_class,caster.level,caster.ability_scores)
    assert caster.derived['spell_save_dc'] != expected_dc
    await db_session.commit()

    await end_turn(client,route,owner,combat)
    await db_session.refresh(combat)
    first = movement(combat,visitor,3)
    queued = await send(client,route+'/move',guest,first)
    assert queued.json()['pending_movement'] and not queued.json().get('reaction_prompt')
    found = await waiting_choice(client,route,owner,caster)
    ignored = await send(client,route+'/reaction',owner,choice(caster,combat,found,'decline'))
    assert not ignored.json()['pending_movement']
    await db_session.refresh(combat)
    assert get_turn_state(combat,caster.id)['ready_action'] == held
    assert not get_turn_state(combat,caster.id)['reaction_used']
    second = movement(combat,visitor,2)
    initial = await send(client,route+'/move',guest,second)
    assert initial.json()['pending_movement']
    found = await waiting_choice(client,route,owner,caster)
    accept = choice(caster,combat,found,'ready_spell')
    assert (await client.post(route+'/reaction',headers=guest,json=accept)).status_code == 403
    released = await send(client,route+'/reaction',owner,accept)
    assert not released.json()['pending_movement']
    final_move = await send(client,route+'/move',guest,second)
    effect_row, = final_move.json()['ready_action_results']
    assert effect_row['applied']
    assert (await send(client,route+'/reaction',owner,accept)).json() == released.json()
    assert (await send(client,route+'/move',guest,second)).json() == final_move.json()
    await db_session.refresh(caster)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    after = read_gameplay_state(session).adjudication
    assert caster.concentration is None and caster.spell_slots == expected_slots
    assert get_turn_state(combat,caster.id)['reaction_used']
    visible = await observe(client,session,visitor,guest)
    if variant == 'disguise':
        effect = after.disguises[caster.id]
        assert effect_row['target_id'] == caster.id
        assert effect.expires_at_tick == 600 and not after.narrative_cantrips
        assert effect.appearance.appearance_description == description
        assert (description or '旅行斗篷') in visible['visible_appearances'][0]['description']
        if description:
            assert description not in released.text and description not in final_move.text
    else:
        effect, = after.narrative_cantrips.values()
        assert effect.cast_id == held['ready_illusion_cast']['id']
        assert effect.point.model_dump() == payload['illusion_placement']['point']
        assert effect.illusion_mode == variant and effect.expires_at_tick == 10
        key, label = ('observed_images','object_name') if variant == 'image' else ('observed_sounds','description')
        assert visible[key]
        if combined:
            assert visible['observed_sounds'][0]['id'] == visible[key][0]['id']
            assert visible['observed_sounds'][0]['description'] == '扣锁声落下'
            assert '扣锁声落下' not in staged.text and '扣锁声落下' not in released.text
        if description:
            assert effect.illusion_description == visible[key][0][label] == description
        if scheduled:
            assert effect.sound_schedule.start_tick == 0
            assert visible[key][0][label] == '木耳坠叩在桌面上'
            assert visible[key][0]['sound_volume'] == 'scream'
            assert effect.sound_schedule.cues[1].sound_volume == 'whisper'
            assert '木耳坠' not in staged.text and '木耳坠' not in released.text
    assert effect.spell_save_dc == expected_dc
    assert not dice.call_count


@pytest.mark.parametrize('reply',['decline','counterspell'])
async def test_ready_disguise_counterspell_resolves_the_paid_declaration_only(
        client, db_session, counter_battle, reply):
    session,caster,combat,headers,_ = counter_battle
    caster.known_spells = [*caster.known_spells,'Disguise Self']
    caster.prepared_spells = [*caster.prepared_spells,'Disguise Self']
    enter_combat_clock(session,combat)
    await db_session.commit()
    body = declaration(caster,combat,'target','disguise')
    route = f'/game/combat/{session.id}'
    waiting = await send(client,route+'/ready-action',headers,body)
    assert waiting.json()['pending_counterspell'] and not waiting.json()['ready_action']
    counter = await prompt(client,session,caster,headers)
    answer = counter_choice(caster,combat,counter,reply,spell_slot_level=4 if reply=='counterspell' else None)
    resolved = await send(client,route+'/reaction',headers,answer)
    assert not resolved.json()['pending_counterspell']
    assert (await send(client,route+'/reaction',headers,answer)).json() == resolved.json()
    settled = await send(client,route+'/ready-action',headers,body)
    assert bool(settled.json()['ready_action']) == (reply=='counterspell')
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert caster.spell_slots['1st'] == 2
    assert not read_gameplay_state(session).adjudication.disguises


async def test_ready_image_checks_range_at_release_and_rejects_outside_the_board_before_payment(
        client,db_session,two_observers):
    session,caster,visitor,owner,guest = two_observers
    combat = await open_battle(client,db_session,two_observers)
    route = f'/game/combat/{session.id}'
    body = declaration(caster,combat,visitor.id,'image')
    known = caster.cantrips
    caster.cantrips = []
    await db_session.commit()
    missing = await client.post(route+'/ready-action',headers=owner,json=body)
    assert missing.status_code == 400 and '戏法来源' in missing.json()['detail']
    caster.cantrips = known
    await db_session.commit()
    body['illusion_placement']['accompanying_sound'] = {'description': '敲击声'}
    forged = await client.post(route+'/ready-action', headers=owner, json=body)
    assert forged.status_code == 400 and '精通次级幻影' in forged.json()['detail']
    del body['illusion_placement']['accompanying_sound']
    body['illusion_placement']['point']['x'] = 20
    assert (await client.post(route+'/ready-action',headers=owner,json=body)).status_code == 400
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.concentration is None and not get_turn_state(combat,caster.id)['action_used']
    body['illusion_placement']['point']['x'] = 12
    await send(client,route+'/ready-action',owner,body)
    await end_turn(client,route,owner,combat)
    await db_session.refresh(combat)
    move = movement(combat,visitor,3)
    await send(client,route+'/move',guest,move)
    found = await waiting_choice(client,route,owner,caster)
    await send(client,route+'/reaction',owner,choice(caster,combat,found,'ready_spell'))
    final = (await send(client,route+'/move',guest,move)).json()
    outcome, = final['ready_action_results']
    assert not outcome['applied'] and '30尺' in outcome['reason']
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert caster.concentration is None and not get_turn_state(combat,caster.id)['reaction_used']
    assert not read_gameplay_state(session).adjudication.narrative_cantrips


@pytest.mark.parametrize('condition, prior_x, destination', [
    ('enters_reach', 3, 4), ('leaves_reach', None, 3), ('enters_square', 3, 1),
])
async def test_ready_illumination_triggers_nearby_or_on_the_exact_square(
        client, db_session, two_observers, condition, prior_x, destination):
    session, caster, visitor, owner, guest = two_observers
    combat = await open_battle(client, db_session, two_observers)
    route = f'/game/combat/{session.id}'
    body = declaration(caster, combat, visitor.id, 'image')
    bogus = {**body, 'trigger_match': 'unknown'}
    assert (await client.post(route+'/ready-action', headers=owner, json=bogus)).status_code == 400
    body['trigger_match'] = condition
    if condition == 'enters_square':
        assert (await client.post(route+'/ready-action', headers=owner, json=body)).status_code == 422
        body['trigger_square'] = {'x': 20, 'y': 5, 'z': 0}
        assert (await client.post(route+'/ready-action', headers=owner, json=body)).status_code == 400
        await db_session.refresh(caster)
        await db_session.refresh(combat)
        assert caster.concentration is None and not get_turn_state(combat, caster.id)['action_used']
        body['trigger_square'] = {'x': 2, 'y': 5, 'z': 0}
    prepared = await send(client, route+'/ready-action', owner, body)
    assert prepared.json()['concentration_started']
    assert (await send(client, route+'/ready-action', owner, body)).content == prepared.content
    if condition == 'enters_square':
        assert prepared.json()['ready_action']['trigger_square'] == body['trigger_square']
        for page in (route, f'/game/sessions/{session.id}'):
            visible = await client.get(page, headers=guest)
            assert visible.status_code == 200 and 'trigger_square' not in visible.text and '进入 (2, 5)' not in visible.text
        forged = {**body, 'trigger_square': {'x': 3, 'y': 5}}
        assert (await client.post(route+'/ready-action', headers=owner, json=forged)).status_code == 409
    await end_turn(client, route, owner, combat)
    await db_session.refresh(combat)
    if prior_x is not None:
        earlier = (await send(client, route+'/move', guest, movement(combat, visitor, prior_x))).json()
        assert not earlier['pending_movement'] and not earlier['ready_action_results']
        await db_session.refresh(combat)
    trigger = movement(combat, visitor, destination)
    waiting = (await send(client, route+'/move', guest, trigger)).json()
    assert waiting['pending_movement']
    await db_session.refresh(combat)
    if condition == 'enters_square':
        assert combat.entity_positions[visitor.id]['x'] == 2
    prompt = await waiting_choice(client, route, owner, caster)
    accept = choice(caster, combat, prompt, 'ready_spell')
    released = await send(client, route+'/reaction', owner, accept)
    assert not released.json()['pending_movement']
    assert (await send(client, route+'/reaction', owner, accept)).json() == released.json()
    resolved = (await send(client, route+'/move', guest, trigger)).json()
    assert resolved['ready_action_results'][0]['applied']
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert combat.entity_positions[visitor.id]['x'] == destination
    stored, = read_gameplay_state(session).adjudication.narrative_cantrips.values()
    assert stored.point.model_dump() == body['illusion_placement']['point']
    assert stored.spell_save_dc == 15


async def test_fixed_ready_square_requires_destination_visibility(
        client, db_session, two_observers):
    session, caster, visitor, owner, guest = two_observers
    await enable(db_session, caster)
    combat = await open_battle(client, db_session, two_observers)
    combat.grid_data = {**combat.grid_data, '3_5': 'fog'}
    await db_session.commit()
    route = f'/game/combat/{session.id}'
    body = {**declaration(caster, combat, visitor.id, 'disguise'), 'trigger_match': 'enters_square',
        'trigger_square': {'x': 3, 'y': 5}}
    await send(client, route+'/ready-action', owner, body)
    await end_turn(client, route, owner, combat)
    await db_session.refresh(combat)
    moved = (await send(client, route+'/move', guest, movement(combat, visitor, 3))).json()
    assert not moved['pending_movement'] and not moved['ready_action_results']
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    assert get_turn_state(combat, caster.id)['ready_action'] and caster.spell_slots['1st'] == 1


async def test_unseen_movement_keeps_ready_and_lost_concentration_cannot_release(
        client,db_session,two_observers):
    from services.combat_concentration_effect_service import set_concentration_with_cleanup

    session,caster,visitor,owner,guest = two_observers
    await enable(db_session,caster)
    combat = await open_battle(client,db_session,two_observers)
    visitor.conditions = ['invisible']
    await db_session.commit()
    route = f'/game/combat/{session.id}'
    body = declaration(caster,combat,visitor.id,'disguise')
    await send(client,route+'/ready-action',owner,body)
    await end_turn(client,route,owner,combat)
    await db_session.refresh(combat)
    unseen = (await send(client,route+'/move',guest,movement(combat,visitor,3))).json()
    assert not unseen['pending_movement'] and not unseen['ready_action_results']
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    assert get_turn_state(combat,caster.id)['ready_action'] and caster.spell_slots['1st'] == 1
    visitor.conditions = []
    await db_session.commit()
    move = movement(combat,visitor,2)
    assert (await send(client,route+'/move',guest,move)).json()['pending_movement']
    found = await waiting_choice(client,route,owner,caster)
    await db_session.refresh(session)
    await set_concentration_with_cleanup(db_session,session,caster,None)
    await db_session.commit()
    launch = choice(caster,combat,found,'ready_spell')
    assert (await client.post(route+'/reaction',headers=owner,json=launch)).status_code == 409
    assert not (await send(client,route+'/reaction',owner,{**launch,'reaction_type':'decline'})).json()['pending_movement']
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert caster.spell_slots['1st'] == 1 and caster.concentration is None
    assert not read_gameplay_state(session).adjudication.disguises
