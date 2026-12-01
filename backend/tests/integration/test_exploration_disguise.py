"""The native exploration route owns appearance, payment and recognition."""
from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.auth import create_token
from models import SessionMember, User
from schemas.physical_damage import TouchPosition
from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import advance_clock_interval, world_tick
from services.world_state_service import advance_world_time
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_exploration_illusion_interaction import observe, two_observers  # noqa: F401
from tests.integration.test_exploration_narrative_cantrips import cantrip_scene, endpoint  # noqa: F401
from tests.integration.test_mending_targets import companion

pytestmark = pytest.mark.integration


async def enable(db, caster):
    caster.known_spells = caster.prepared_spells = ['Disguise Self']
    caster.spell_slots = {'1st':2, '2nd':1}
    caster.appearance_description = '深蓝头巾，着灰袍'
    await db.commit()


def cast_command(view, caster, **changes):
    return {'character_id':str(caster.id), 'request_id':str(uuid4()), 'spell':'disguise-self',
        'expected_world_tick':view['world_tick'], 'expected_session_revision':view['session_revision'], 'spell_level':1,
        'appearance':{'height_inches':0, 'build':'slimmer', 'outfit':'formal'}, **changes}


def interaction(view, viewer, subject, operation, **changes):
    return {'character_id':str(viewer.id), 'request_id':str(uuid4()), 'operation':operation,
        'expected_world_tick':view['world_tick'], 'expected_session_revision':view['session_revision'],
        'subject_id':str(subject.id), **changes}


async def submit(client, session, headers, body):
    response = await client.post(endpoint(session), headers=headers, json=body)
    assert response.status_code == 200, response.text
    return response


def apparent(view, subject):
    return next(row for row in view['visible_appearances'] if row['subject_id']==str(subject.id))


async def add_witness(db, session, caster):
    account = User(id=str(uuid4()), username='disguise-third-witness', password_hash='fixture-only')
    db.add(account)
    await db.flush()
    witness = await companion(db, session, caster)
    witness.is_player, witness.user_id, witness.name = True, account.id, '第二个观察者'
    witness.ability_scores = {**witness.ability_scores,'int':10}
    witness.derived = calc_derived(witness.char_class,witness.level,witness.ability_scores)
    witness.proficient_skills = []
    set_character_control(session, witness, user_id=account.id)
    db.add(SessionMember(session_id=session.id, user_id=account.id, character_id=witness.id, role='player',
        last_seen_at=datetime.now(UTC).replace(tzinfo=None)))
    state = read_gameplay_state(session)
    state.world.physical_scene.positions[str(witness.id)] = TouchPosition(x=9,y=5)
    write_gameplay_state(session,state)
    await db.commit()
    return witness, {'Authorization': f'Bearer {create_token(account.id, account.username)}'}


@pytest.mark.parametrize('custom', [False, True])
async def test_cast_touch_and_original_dc_are_private_to_each_observer(
        client, db_session, two_observers, combat_server_dice, monkeypatch, custom):
    session, caster, visitor, owner, guest = two_observers
    await enable(db_session,caster)
    witness, witness_auth = await add_witness(db_session,session,caster)
    normal = apparent(await observe(client,session,visitor,guest),caster)
    assert normal['description'] == '深蓝头巾，着灰袍'
    before = await observe(client,session,caster,owner)
    assert before['disguise_slots'] == [{'level':1,'remaining':2,'resource':'slot'},{'level':2,'remaining':1,'resource':'slot'}]
    body = cast_command(before,caster,spell_level=2)
    description = '左颊一道旧疤，着银扣短衣，腰间佩黑漆剑鞘'
    if custom:
        body['appearance'].update(outfit='custom', appearance_description=f'  {description}  ')
    from services import exploration_narrative_cantrip_service as scenes
    choose = AsyncMock()
    monkeypatch.setattr(scenes, 'request_presentation', choose)
    result = await submit(client,session,owner,body)
    choose.assert_not_called()
    assert description not in result.text
    assert result.json()['elapsed_seconds'] == 6 and result.json()['expires_at_tick'] == 601
    assert (await submit(client,session,owner,body)).content == result.content
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert caster.appearance_description == '深蓝头巾，着灰袍' and caster.spell_slots == {'1st':2,'2nd':0}
    effect = read_gameplay_state(session).adjudication.disguises[str(caster.id)]
    assert effect.spell_save_dc == 15 and effect.spell_level == 2 and caster.concentration is None
    assert effect.appearance.appearance_description == (description if custom else None)
    assert effect.appearance.height_inches == 0 and effect.appearance.build == 'slimmer'
    caster.ability_scores = {**caster.ability_scores,'int':8}
    await db_session.commit()
    guest_view = await observe(client,session,visitor,guest)
    appearance = f'{description}，体态纤细' if custom else '一件整洁的礼服，体态纤细'
    assert apparent(guest_view,caster)['description'] == appearance
    assert 'dismissible_disguise_id' not in guest_view
    touch = interaction(guest_view,visitor,caster,'touch')
    seen = await submit(client,session,guest,touch)
    assert '识破' in seen.json()['narration'] and 'investigation' not in seen.json()
    assert (await submit(client,session,guest,touch)).content == seen.content
    second_view = await observe(client,session,witness,witness_auth)
    assert 'discerned' not in apparent(second_view,caster) and not apparent(second_view,caster)['can_touch']
    assert apparent(second_view,caster)['description'] == appearance
    combat_server_dice(d20=[15])
    dice = dice_spy(monkeypatch)
    check = interaction(second_view,witness,caster,'examine')
    crossed = await client.post(endpoint(session),headers=witness_auth,json={**check,'operation':'touch'})
    assert crossed.status_code == 409 and not dice.call_count
    examined = await submit(client,session,witness_auth,check)
    assert examined.json()['investigation'] == {'dc':15,'d20':15,'total':15,'success':True}
    assert (await submit(client,session,witness_auth,check)).content == examined.content
    assert sum(call.args==(1,20) for call in dice.call_args_list)==1
    assert apparent(await observe(client,session,visitor,guest),caster)['discerned']
    assert apparent(await observe(client,session,witness,witness_auth),caster)['description']==normal['description']
    assert (await client.post(endpoint(session),headers=owner,json=check)).status_code == 403
    shared = await client.get(f'/game/sessions/{session.id}',headers=owner)
    assert 'disguises' not in shared.text and examined.json()['narration'] not in shared.text
    assert description not in shared.text


async def test_model_choice_is_bounded_and_pure_outfit_touch_is_inconclusive(
        client, db_session, two_observers, monkeypatch):
    session, caster, visitor, owner, guest = two_observers
    await enable(db_session,caster)
    from services import exploration_narrative_cantrip_service as scenes
    model = AsyncMock(return_value='{"option_id":"transform-into-spider"}')
    monkeypatch.setattr(scenes,'request_presentation',model)
    start = await observe(client,session,caster,owner)
    command = cast_command(start,caster,intent='改换装束',appearance={'height_inches':0,'build':'same','outfit':None})
    outcome = await submit(client,session,owner,command)
    assert outcome.json()['selection']=='fallback' and model.await_count==1
    assert (await submit(client,session,owner,command)).content==outcome.content and model.await_count==1
    guest_view = await observe(client,session,visitor,guest)
    assert apparent(guest_view,caster)['description']=='一身旅行斗篷'
    touch = await submit(client,session,guest,interaction(guest_view,visitor,caster,'touch'))
    assert touch.json()['narration']=='触碰没有提供足够线索。' and 'investigation' not in touch.json()
    assert 'discerned' not in apparent(await observe(client,session,visitor,guest),caster)
    own = await observe(client,session,caster,owner)
    other = await observe(client,session,visitor,guest)
    dismiss = interaction(other,visitor,caster,'dismiss',effect_id=own['dismissible_disguise_id'])
    assert (await client.post(endpoint(session),headers=guest,json=dismiss)).status_code==403
    remove = await submit(client,session,owner,interaction(own,caster,caster,'dismiss',effect_id=own['dismissible_disguise_id']))
    assert remove.json()['elapsed_seconds']==6
    assert 'dismissible_disguise_id' not in await observe(client,session,caster,owner)
    assert apparent(await observe(client,session,visitor,guest),caster)['description']=='深蓝头巾，着灰袍'


async def test_bad_form_and_components_fail_before_payment(client,db_session,two_observers):
    session, caster, visitor, owner, guest = two_observers
    await enable(db_session,caster)
    start = await observe(client,session,caster,owner)
    for change in (
        {'appearance':{'height_inches':13,'build':'same','outfit':'plain'}},
        {'appearance':{'height_inches':0,'build':'same','body_type':'quadruped'}},
        {'appearance':{'height_inches':0,'build':'same','outfit':'custom'}},
        {'appearance':{'height_inches':0,'build':'same','outfit':'plain','appearance_description':'金扣披肩'}},
        {'appearance':{'height_inches':0,'build':'same','outfit':'custom','appearance_description':'甲\n衣'}},
        {'appearance':{'height_inches':0,'build':'same','outfit':'custom','appearance_description':'甲'*201}},
        {'appearance':{'height_inches':0,'build':'same','outfit':'custom','appearance_description':' '}},
        {'appearance':{'height_inches':0,'build':'same','outfit':'custom','appearance_description':'金扣披肩'},
         'intent':'请替我选一套衣服'},
        {'subject_id':str(visitor.id)},
    ):
        assert (await client.post(endpoint(session),headers=owner,json=cast_command(start,caster,**change))).status_code==422
    assert (await client.post(endpoint(session),headers=guest,json=cast_command(start,caster))).status_code==403
    caster.conditions=['silenced']
    await db_session.commit()
    assert (await client.post(endpoint(session),headers=owner,json=cast_command(start,caster))).status_code==400
    caster.conditions=[]
    caster.prepared_spells=[]
    await db_session.commit()
    assert (await client.post(endpoint(session),headers=owner,json=cast_command(start,caster))).status_code==400
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert caster.spell_slots=={'1st':2,'2nd':1} and world_tick(session)==0
    assert not read_gameplay_state(session).adjudication.disguises


@pytest.mark.parametrize('choice',['decline','counterspell'])
async def test_paid_disguise_waits_for_original_exploration_counterspell(
        client,db_session,two_observers,monkeypatch,choice):
    session,caster,reactor,owner,guest = two_observers
    await enable(db_session,caster)
    reactor.char_class,reactor.level='Wizard',5
    reactor.derived=calc_derived(reactor.char_class,reactor.level,reactor.ability_scores)
    reactor.known_spells=reactor.prepared_spells=['Counterspell']
    reactor.spell_slots={'3rd':1}
    await db_session.commit()
    from services import exploration_narrative_cantrip_service as scenes
    model=AsyncMock(return_value='{"option_id":"plain"}')
    monkeypatch.setattr(scenes,'request_presentation',model)
    initial=await observe(client,session,caster,owner)
    accessory = '一顶绣花软帽'
    body=cast_command(initial,caster,intent='朴素打扮',appearance={'height_inches':0,'build':'same','illusory_accessories':[accessory]})
    waiting=(await submit(client,session,owner,body)).json()
    assert waiting['status']=='pending_counterspell' and waiting['world_tick']==0 and model.await_count==0
    assert accessory not in str(waiting)
    await db_session.refresh(caster)
    assert caster.spell_slots['1st']==1
    shared=await client.get(f'/game/sessions/{session.id}',headers=guest)
    prompt=shared.json()['game_state']['pending_exploration_reaction']
    request={'prompt_id':prompt['id'],'character_id':str(reactor.id),'reaction_type':choice}
    if choice=='counterspell':
        request['spell_slot_level']=3
    route=f'/game/sessions/{session.id}/exploration-reaction'
    response=await client.post(route,headers=guest,json=request)
    assert response.status_code==200,response.text
    assert (await client.post(route,headers=guest,json=request)).content==response.content
    terminal=(await submit(client,session,owner,body)).json()
    assert terminal['status']==('resolved' if choice=='decline' else 'countered') and terminal['elapsed_seconds']==6
    projected=apparent(await observe(client,session,reactor,guest),caster)
    assert projected['description']==('一套朴素的便装' if choice=='decline' else '深蓝头巾，着灰袍')
    assert (accessory in str(projected.get('items', []))) is (choice == 'decline')
    assert model.await_count==int(choice=='decline')


async def test_disguise_follows_its_actor_and_expires_at_an_hour(client,db_session,two_observers):
    session,caster,visitor,owner,guest = two_observers
    await enable(db_session,caster)
    start=await observe(client,session,caster,owner)
    await submit(client,session,owner,cast_command(start,caster))
    await db_session.refresh(session)
    state=read_gameplay_state(session)
    session.current_scene='另一处场景'
    state.world.physical_scene.scene=session.current_scene
    state.world.physical_scene.positions[str(caster.id)]=TouchPosition(x=6,y=5,z=15)
    write_gameplay_state(session,state)
    await db_session.commit()
    current=await observe(client,session,visitor,guest)
    moved=apparent(current,caster)
    assert moved['point']=={'x':6,'y':5,'z':15.0} and not moved['can_touch']
    assert '礼服' in moved['description']
    await db_session.refresh(session)
    advance_world_time(session,59,source_action_id='disguise-59-minutes')
    for clock in range(9):
        await advance_clock_interval(db_session,session,f'disguise-remaining-{clock}')
    await db_session.commit()
    just_before=await observe(client,session,visitor,guest)
    assert just_before['world_tick']==600 and '礼服' in apparent(just_before,caster)['description']
    await db_session.refresh(session)
    await advance_clock_interval(db_session,session,'disguise-last-tick')
    await db_session.commit()
    expired=await observe(client,session,visitor,guest)
    assert expired['world_tick']==601 and apparent(expired,caster)['description']=='深蓝头巾，着灰袍'


async def test_magic_initiate_disguise_uses_its_own_source_ability(client,db_session,two_observers):
    session,caster,_,owner,_ = two_observers
    caster.ability_scores={**caster.ability_scores,'cha':16}
    caster.feats=[{'name':'Magic Initiate','spellcasting_class':'Bard','spell':'Disguise Self',
                   'cantrips':['Minor Illusion','Mage Hand']}]
    caster.class_resources={**(caster.class_resources or {}),'magic_initiate_spell_uses_remaining':1}
    caster.spell_slots={'1st':1}
    await db_session.commit()
    view=await observe(client,session,caster,owner)
    assert view['disguise_slots']==[{'level':1,'resource':'magic_initiate','remaining':1}]
    body=cast_command(view,caster,resource='magic_initiate')
    response=await submit(client,session,owner,body)
    assert (await submit(client,session,owner,body)).content==response.content
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert caster.spell_slots=={'1st':1}
    assert caster.class_resources['magic_initiate_spell_uses_remaining']==0
    assert read_gameplay_state(session).adjudication.disguises[caster.id].spell_save_dc==13
