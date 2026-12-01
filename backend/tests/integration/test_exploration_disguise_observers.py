"""NPC perception is settled once per cast, from each observer's own senses."""
import json
import os
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services import exploration_npc_ruling_service as rulings
from services.context_builder_snapshots import build_game_state_payload
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_exploration_disguise import (
    apparent, cast_command, enable, interaction, submit,
)
from tests.integration.test_exploration_illusion_interaction import cast_image, observe, two_observers  # noqa: F401
from tests.integration.test_exploration_narrative_cantrips import (
    add_observer, cantrip_scene, endpoint, synthetic_provider,  # noqa: F401
)


pytestmark = pytest.mark.integration


async def view_logs(client, session, headers):
    response = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert response.status_code == 200
    return response.json()['logs']


def npc(state, identity, x, *, y=5, z=0, hidden=False, sight=25, truesight=None, **flags):
    add_observer(state, identity, {'x':x, 'y':y, 'z':z}, hidden=hidden, sight=sight, **flags)
    entity = state.world.entities[identity]
    entity.name = identity
    entity.exploration_observer.truesight_ft = truesight
    return entity


@pytest.mark.parametrize('custom', [False, True])
async def test_real_cast_stores_separate_npc_knowledge_and_private_social_response(
        client, db_session, two_observers, combat_server_dice, monkeypatch, custom):
    session, caster, visitor, owner, guest = two_observers
    await enable(db_session, caster)
    state = read_gameplay_state(session)
    npc(state, 'examiner', 7)
    npc(state, 'greeter', 8)
    npc(state, 'unseen-observer', 9, hidden=True)
    npc(state, 'true-sight', 10, truesight=25)
    write_gameplay_state(session, state)
    await db_session.commit()
    model = AsyncMock(return_value='{"choices":{"1":"inspect_appearance","2":"address_appearance","3":"inspect_appearance"}}')
    monkeypatch.setattr(rulings, 'request_reactions', model)
    combat_server_dice(d20=[13, 12])
    dice = dice_spy(monkeypatch)
    command = cast_command(await observe(client, session, caster, owner), caster)
    description = '眉心涂蓝，披青布罩衫，腰挂一串旧钥匙'
    if custom:
        command['appearance'].update(outfit='custom', appearance_description=description)
    result = await submit(client, session, owner, command)
    assert result.json()['world_tick'] == 1 and result.json()['elapsed_seconds'] == 6
    assert (await submit(client, session, owner, command)).content == result.content
    assert (await client.post(endpoint(session), headers=guest, json=command)).status_code == 403
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st':1,'2nd':1}
    state = read_gameplay_state(session)
    recorded = state.adjudication.disguises[caster.id].npc_observations
    assert recorded['examiner'].check.model_dump() == {'dc':15,'d20':13,'total':15,'discerned':True}
    assert recorded['examiner'].action_tick == 1
    assert recorded['greeter'].option_id == 'address_appearance' and not recorded['greeter'].check
    assert recorded['unseen-observer'].check.model_dump() == {'dc':15,'d20':12,'total':14,'discerned':False}
    assert recorded['true-sight'].recognized and not recorded['true-sight'].check
    assert model.await_count == 1 and sum(item.args == (1,20) for item in dice.call_args_list) == 2
    prompt = json.dumps(model.await_args.args, ensure_ascii=False)
    expected_appearance = description if custom else '一件整洁的礼服'
    assert expected_appearance in prompt
    assert all(name not in prompt for name in (*recorded.keys(), '深蓝头巾', str(caster.id), 'spell_save_dc'))
    assert 'address_appearance' not in model.await_args.args[1]['3']['options']

    observed = apparent(await observe(client, session, visitor, guest), caster)
    assert expected_appearance in observed['description'] and 'discerned' not in observed
    briefing = build_game_state_payload(session=session, characters=[caster, visitor], current_actor_id=caster.id)
    views = briefing['npc_appearance_perceptions']
    assert views['examiner'] == {'appearance':'深蓝头巾，着灰袍'}
    assert views['true-sight'] == views['examiner']
    assert views['greeter'] == {'appearance':observed['description'],'addressed_actor':True}
    assert 'unseen-observer' not in views
    briefing = build_game_state_payload(session=session, characters=[caster, visitor], current_actor_id=visitor.id)
    assert 'npc_appearance_perceptions' not in briefing

    owner_logs, guest_logs = [json.dumps(await view_logs(client, session, credentials), ensure_ascii=False)
        for credentials in (owner, guest)]
    assert 'examiner仔细打量' in owner_logs and '你为何到此' in owner_logs
    assert 'examiner仔细打量' not in guest_logs and '你为何到此' not in guest_logs
    assert all(word not in owner_logs for word in ('unseen-observer','discerned','spell_save_dc'))
    assert model.await_count == 1


@pytest.mark.parametrize('legitimate', [True, False])
async def test_npc_touch_uses_only_an_authored_reachable_item(
        client, db_session, two_observers, monkeypatch, legitimate):
    session, caster, visitor, owner, guest = two_observers
    await enable(db_session, caster)
    state = read_gameplay_state(session)
    npc(state, 'near-guard', 6).exploration_observer.may_touch_appearance = True
    npc(state, 'too-far', 8).exploration_observer.may_touch_appearance = True
    npc(state, 'concealed', 4, hidden=True).exploration_observer.may_touch_appearance = True
    write_gameplay_state(session, state)
    await db_session.commit()
    hat = '一顶红绒帽'

    async def answer(stimulus, menus):
        eligible = {key: options for key, options in menus.items()
            if any(name.startswith('touch_belonging_') for name in options['options'])}
        key, = eligible
        choice, = [name for name, title in eligible[key]['options'].items() if hat in title]
        assert caster.id not in str(menus) and 'near-guard' not in str(menus)
        return json.dumps({'choices': {key: choice if legitimate else 'touch_belonging_999'}})

    model = AsyncMock(side_effect=answer)
    monkeypatch.setattr(rulings, 'request_reactions', model)
    dice = dice_spy(monkeypatch)
    command = cast_command(await observe(client, session, caster, owner), caster)
    command['appearance'].update(illusory_accessories=[hat])
    cast = await submit(client, session, owner, command)
    assert (await submit(client, session, owner, command)).content == cast.content
    await db_session.refresh(session)
    observed = read_gameplay_state(session).adjudication.disguises[caster.id].npc_observations
    assert observed['near-guard'].recognized is legitimate
    assert (observed['near-guard'].action_tick == 1) is legitimate
    assert observed['near-guard'].option_id == ('touch_appearance' if legitimate else 'watch_appearance')
    assert not observed['too-far'].recognized and not observed['concealed'].recognized
    assert not dice.call_count and model.await_count == 1
    projected = apparent(await observe(client, session, visitor, guest), caster)
    assert hat in str(projected) and not projected.get('discerned')
    owner_logs = json.dumps(await view_logs(client, session, owner), ensure_ascii=False)
    guest_logs = json.dumps(await view_logs(client, session, guest), ensure_ascii=False)
    assert ('伸手碰了碰' in owner_logs) is legitimate
    assert '伸手碰了碰' not in guest_logs


@pytest.mark.parametrize('provider', ['{"choices":{"1":"grant_access"}}', '{"choices":{"unknown":"inspect_appearance"}}', 'bad JSON'])
async def test_invalid_social_choice_falls_back_before_any_dice(
        client, db_session, two_observers, monkeypatch, combat_server_dice, provider):
    session, caster, visitor, owner, guest = two_observers
    await enable(db_session, caster)
    state = read_gameplay_state(session)
    npc(state, 'guard', 7, busy=True)
    npc(state, 'talker', 8)
    write_gameplay_state(session, state)
    await db_session.commit()
    combat_server_dice(d20=[])
    dice = dice_spy(monkeypatch)
    model = AsyncMock(return_value=provider)
    monkeypatch.setattr(rulings, 'request_reactions', model)
    body = cast_command(await observe(client, session, caster, owner), caster)
    await submit(client, session, owner, body)
    await db_session.refresh(session)
    state = read_gameplay_state(session)
    recorded = state.adjudication.disguises[caster.id].npc_observations
    assert [row.option_id for row in recorded.values()] == ['watch_appearance','watch_appearance']
    assert recorded['guard'].selection == 'forced_by_scene'
    assert recorded['talker'].selection == 'fallback'
    assert not dice.call_count and model.await_count == 1
    assert [*model.await_args.args[1]] == ['2']
    assert state.world.entities['talker'].state == {}


async def test_approach_recomputes_the_casters_final_position_and_original_dc(
        client, db_session, two_observers, monkeypatch, combat_server_dice):
    session, caster, _, owner, _ = two_observers
    await enable(db_session, caster)
    state = read_gameplay_state(session)
    npc(state, 'late-guard', 11, sight=10)
    write_gameplay_state(session, state)
    await db_session.commit()
    model = AsyncMock(return_value='{"choices":{"1":"inspect_appearance"}}')
    monkeypatch.setattr(rulings, 'request_reactions', model)
    combat_server_dice(d20=[13])
    await submit(client, session, owner, cast_command(await observe(client, session, caster, owner), caster))
    assert not model.await_count
    await db_session.refresh(caster)
    caster.ability_scores = {**caster.ability_scores,'int':6}
    await db_session.commit()
    route = f'/game/sessions/{session.id}/approach'
    view = (await client.get(f'{route}/{caster.id}', headers=owner)).json()
    move = {'character_id':caster.id,'request_id':str(uuid4()),'target':{'kind':'world','id':'late-guard'},
        'expected_world_tick':view['world_tick'],'expected_session_revision':view['session_revision']}
    moved = await client.post(route, headers=owner, json=move)
    assert moved.status_code == 200, moved.text
    assert moved.json()['status'] == 'moved' and moved.json()['elapsed_seconds'] == 6
    await db_session.refresh(session)
    session.session_revision += 1
    await db_session.commit()
    assert (await client.post(route, headers=owner, json=move)).content == moved.content
    await db_session.refresh(session)
    state = read_gameplay_state(session)
    assert state.world.physical_scene.positions[caster.id].x == 10
    observation = state.adjudication.disguises[caster.id].npc_observations['late-guard']
    assert observation.action_tick == 2 and observation.check.discerned and observation.check.dc == 15
    assert model.await_count == 1


async def test_sensory_limits_survive_true_sight_and_reads_do_not_settle_reactions(
        client, db_session, two_observers, monkeypatch):
    session, caster, _, owner, _ = two_observers
    await enable(db_session, caster)
    state = read_gameplay_state(session)
    npc(state, 'behind-wall', 5, y=3, truesight=25)
    npc(state, 'too-high', 6, z=30, sight=25, truesight=25)
    npc(state, 'blind', 8, blinded=True, truesight=25)
    npc(state, 'unarrived', 9, present_in_scene=False, truesight=25)
    npc(state, 'sighted', 7, truesight=25)
    npc(state, 'ordinary', 10)
    write_gameplay_state(session, state)
    caster.conditions = ['invisible']
    await db_session.commit()
    model = AsyncMock()
    monkeypatch.setattr(rulings, 'request_reactions', model)
    await submit(client, session, owner, cast_command(await observe(client, session, caster, owner), caster))
    await db_session.refresh(session)
    recorded = read_gameplay_state(session).adjudication.disguises[caster.id].npc_observations
    assert list(recorded) == ['sighted'] and recorded['sighted'].recognized
    assert not model.await_count
    await observe(client, session, caster, owner)
    assert not model.await_count


async def test_recast_and_dismiss_are_bound_to_the_original_appearance(
        client, db_session, two_observers, monkeypatch, combat_server_dice):
    session, caster, _, owner, _ = two_observers
    await enable(db_session,caster)
    state = read_gameplay_state(session)
    npc(state, 'guard', 7)
    write_gameplay_state(session, state)
    await db_session.commit()
    combat_server_dice(d20=[13])
    model = AsyncMock(side_effect=['{"choices":{"1":"inspect_appearance"}}', '{"choices":{"1":"watch_appearance"}}'])
    monkeypatch.setattr(rulings, 'request_reactions', model)
    await submit(client, session, owner, cast_command(await observe(client, session, caster, owner), caster))
    await db_session.refresh(session)
    first = read_gameplay_state(session).adjudication.disguises[caster.id]
    assert first.npc_observations['guard'].recognized
    next_cast = cast_command(await observe(client, session, caster, owner), caster,
        appearance={'height_inches':4,'build':'broader','outfit':'traveler'})
    await submit(client, session, owner, next_cast)
    await db_session.refresh(session)
    updated = read_gameplay_state(session).adjudication.disguises[caster.id]
    assert updated.cast_id != first.cast_id and not updated.npc_observations['guard'].recognized
    view = await observe(client, session, caster, owner)
    dismissed = await submit(client, session, owner, interaction(view, caster, caster, 'dismiss', effect_id=updated.cast_id))
    assert dismissed.json()['elapsed_seconds'] == 6 and model.await_count == 2
    await db_session.refresh(session)
    assert caster.id not in read_gameplay_state(session).adjudication.disguises


async def test_appearance_and_image_share_one_npc_action_per_interval(
        client, db_session, two_observers, monkeypatch, combat_server_dice):
    session, caster, _, owner, _ = two_observers
    await enable(db_session, caster)
    state = read_gameplay_state(session)
    npc(state, 'late-guard', 8, present_in_scene=False)
    write_gameplay_state(session, state)
    await db_session.commit()
    await cast_image(client, db_session, two_observers)
    state = read_gameplay_state(session)
    state.world.entities['late-guard'].state['present_in_scene'] = True
    write_gameplay_state(session, state)
    await db_session.commit()
    model = AsyncMock(side_effect=[
        '{"choices":{"1":"examine_image"}}',
        '{"choices":{"1":"inspect_appearance"}}',
    ])
    monkeypatch.setattr(rulings, 'request_reactions', model)
    combat_server_dice(d20=[13])
    dice = dice_spy(monkeypatch)
    await submit(client, session, owner, cast_command(await observe(client, session, caster, owner), caster))
    await db_session.refresh(session)
    state = read_gameplay_state(session).adjudication
    image, = state.narrative_cantrips.values()
    assert image.observer_rulings['late-guard'].action_tick == 2
    appearance = state.disguises[caster.id].npc_observations['late-guard']
    assert appearance.selection == 'fallback' and not appearance.check
    assert 'inspect_appearance' not in model.await_args.args[1]['1']['options']
    assert sum(item.args == (1,20) for item in dice.call_args_list) == 1


@pytest.mark.parametrize('choice', ['decline','counterspell'])
async def test_npc_observes_only_a_disguise_that_survives_counterspell(
        client, db_session, two_observers, monkeypatch, choice):
    session, caster, reactor, owner, guest = two_observers
    await enable(db_session, caster)
    reactor.char_class, reactor.level = 'Wizard', 5
    reactor.derived = calc_derived(reactor.char_class, reactor.level, reactor.ability_scores)
    reactor.known_spells = reactor.prepared_spells = ['Counterspell']
    reactor.spell_slots = {'3rd':1}
    state = read_gameplay_state(session)
    npc(state, 'guard', 7)
    write_gameplay_state(session, state)
    await db_session.commit()
    model = AsyncMock(return_value='{"choices":{"1":"address_appearance"}}')
    monkeypatch.setattr(rulings, 'request_reactions', model)
    body = cast_command(await observe(client, session, caster, owner), caster)
    waiting = await submit(client, session, owner, body)
    assert waiting.json()['status'] == 'pending_counterspell' and not model.await_count
    shared = await client.get(f'/game/sessions/{session.id}', headers=guest)
    prompt = shared.json()['game_state']['pending_exploration_reaction']
    request = {'prompt_id':prompt['id'],'character_id':reactor.id,'reaction_type':choice}
    if choice == 'counterspell':
        request['spell_slot_level'] = 3
    route = f'/game/sessions/{session.id}/exploration-reaction'
    answer = await client.post(route, headers=guest, json=request)
    assert answer.status_code == 200, answer.text
    assert (await client.post(route, headers=guest, json=request)).content == answer.content
    terminal = await submit(client, session, owner, body)
    await db_session.refresh(session)
    state = read_gameplay_state(session).adjudication
    if choice == 'decline':
        assert terminal.json()['status'] == 'resolved' and model.await_count == 1
        assert state.disguises[caster.id].npc_observations['guard'].option_id == 'address_appearance'
    else:
        assert terminal.json()['status'] == 'countered' and not model.await_count and not state.disguises


@pytest.mark.skipif(not os.environ.get('DND_PILOT_LIVE_SETTINGS'), reason='Explicit synthetic online probe only')
async def test_configured_provider_chooses_an_authorized_appearance_reaction(
        client, db_session, two_observers, monkeypatch, combat_server_dice, synthetic_provider):
    session, caster, _, owner, _ = two_observers
    await enable(db_session, caster)
    state = read_gameplay_state(session)
    npc(state, 'synthetic-host', 7)
    write_gameplay_state(session, state)
    await db_session.commit()
    model = AsyncMock(wraps=rulings.request_reactions)
    monkeypatch.setattr(rulings, 'request_reactions', model)
    combat_server_dice(d20=[13])
    body = cast_command(await observe(client, session, caster, owner), caster)
    result = await submit(client, session, owner, body)
    assert (await submit(client, session, owner, body)).content == result.content
    await db_session.refresh(session)
    observation = read_gameplay_state(session).adjudication.disguises[caster.id].npc_observations['synthetic-host']
    assert observation.selection == 'model' and model.await_count == 1
    assert observation.option_id in model.await_args.args[1]['1']['options']
    print('APPEARANCE_PROVIDER_RESULT', synthetic_provider, observation.option_id, model.await_count)
