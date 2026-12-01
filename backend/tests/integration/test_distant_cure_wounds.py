"""Distant Cure Wounds uses three-dimensional range and exactly one sorcery point."""
import json
from unittest.mock import AsyncMock

import pytest

from services.artificer_initiate_service import RESOURCE_KEY, SLOT_SOURCE, SOURCE_ID
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.ws_manager import ws_manager
from tests.integration.test_artificer_disguise import cantrip_scene, two_observers  # noqa: F401
from tests.integration.test_artificer_initiate_ready_cure_wounds import ready_body
from tests.integration.test_combat_disguise import open_battle
from tests.integration.test_combat_minor_illusion import send
from tests.integration.test_exploration_cure_wounds import command, prepare
from tests.integration.test_exploration_illusion_interaction import observe
from tests.integration.test_exploration_narrative_cantrips import endpoint
from tests.integration.test_long_casting_counterspell import choice as counter_choice, prompt as counter_prompt
from tests.integration.test_ready_illusions import choice, end_turn, movement, waiting_choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


def learn(caster):
    caster.level = 3
    caster.class_resources = {**caster.class_resources,
        'metamagic_known': ['distant', 'subtle'], 'sorcery_points': 1}


@pytest.mark.parametrize('staged', [True, False])
async def test_distant_cure_wounds_validates_range_and_projects_same_heal_to_guest(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice, staged):
    setup = await prepare(client, db_session, two_observers, sample_module, sample_user, resource=SLOT_SOURCE)
    session, caster, target, host, guest = setup
    learn(caster)
    combat = await open_battle(client, db_session, setup)
    origin, end = {'x': 4, 'y': 5, 'z': 0}, {'x': 10, 'y': 5, 'z': 30}
    combat.entity_positions = {**combat.entity_positions, caster.id: origin, target.id: {**end, 'z': 31}}
    await db_session.commit()

    route = f'/game/combat/{session.id}'
    request = ready_body(caster, combat, target.id, SOURCE_ID, 1)
    body = {**{k: v for k, v in request.items() if k not in {'entity_id', 'action_type', 'target_id'}},
        'caster_id': caster.id, 'target_ids': [target.id], 'metamagic': 'distant'}
    far = await client.post(route+'/spell-roll', headers=host, json=body)
    assert far.status_code == 400 and '30' in far.text
    combat.entity_positions = {**combat.entity_positions, target.id: end}
    await db_session.commit()
    touch = await client.post(route+'/spell-roll', headers=host,
        json={key: value for key, value in body.items() if key != 'metamagic'})
    assert touch.status_code == 400
    await db_session.refresh(caster)
    assert caster.class_resources['sorcery_points'] == caster.class_resources[RESOURCE_KEY] == 1

    set_dice, rolls = recorded_dice
    set_dice(damage=[4])
    socket = AsyncMock()
    await ws_manager.connect(session.id, target.user_id, socket)
    try:
        if staged:
            offered = (await send(client, route+'/spell-roll', host, body)).json()
            await db_session.refresh(caster)
            assert caster.class_resources['sorcery_points'] == 1 and not rolls
            post_route, request = route+'/spell-confirm', {'pending_spell_id': offered['pending_spell_id']}
        else:
            post_route, request = route+'/spell', body
        settled = (await send(client, post_route, host, request)).json()
        frames = [call.args[0] for call in socket.send_json.await_args_list
            if call.args[0].get('action') == 'spell']
        assert len(frames) == 1
        frame, = frames
        assert frame['type'] == 'combat_update' and frame['target_id'] == target.id
        assert frame['target_new_hp'] == 15 and frame['combat']['entities'][target.id]['hp_current'] == 15
        assert 'distant_roll_origin' not in json.dumps(frame) and 'artificer_initiate_casting' not in (
            frame['combat']['entities'][caster.id].get('derived') or {})
        count = socket.send_json.await_count
        assert (await send(client, post_route, host, request)).json() == settled
        assert socket.send_json.await_count == count
    finally:
        await ws_manager.disconnect(socket)
    assert settled['heal'] == 7 and rolls == [(8, 4)]
    for row in (caster, target, combat):
        await db_session.refresh(row)
    assert target.hp_current == 15
    assert get_turn_state(combat, caster.id)['action_used']
    assert caster.class_resources['sorcery_points'] == caster.class_resources[RESOURCE_KEY] == 0
    assert caster.spell_slots == {'1st': 2, '2nd': 1}


async def test_distant_combat_counterspell_continuation_retains_the_paid_range(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice):
    setup = await prepare(client, db_session, two_observers, sample_module, sample_user, resource=SLOT_SOURCE)
    session, caster, target, host, guest = setup
    learn(caster)
    target.char_class, target.level = 'Wizard', 5
    target.known_spells = target.prepared_spells = ['Counterspell']
    target.spell_slots = {'3rd': 1}
    await db_session.commit()
    combat = await open_battle(client, db_session, setup)
    combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 4, 'y': 5, 'z': 0},
        target.id: {'x': 10, 'y': 5, 'z': 30}}
    await db_session.commit()

    body = ready_body(caster, combat, target.id, SOURCE_ID, 1)
    cast = {**{k: v for k, v in body.items() if k not in {'entity_id', 'action_type'}},
        'caster_id': caster.id, 'metamagic': 'distant'}
    route = f'/game/combat/{session.id}'
    set_dice, rolls = recorded_dice
    set_dice(damage=[4])
    offered = (await send(client, route+'/spell-roll', host, cast)).json()
    req = {'pending_spell_id': offered['pending_spell_id']}
    await db_session.refresh(combat)
    state = get_turn_state(combat, caster.id)
    original = state['pending_spell']
    save_turn_state(combat, caster.id, {**state, 'pending_spell': {**original, 'metamagic': 'subtle'}})
    await db_session.commit()
    denied = await client.post(route+'/spell-confirm', headers=host, json=req)
    assert denied.status_code == 409 and not rolls
    save_turn_state(combat, caster.id, state)
    await db_session.commit()
    waiting = (await send(client, route+'/spell-confirm', host, req)).json()
    assert waiting.get('action') == 'reaction_prompt' and waiting.get('pending_save') and not rolls, waiting
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.class_resources['sorcery_points'] == caster.class_resources[RESOURCE_KEY] == 0
    caster.class_resources = {**caster.class_resources, 'metamagic_known': ['subtle']}
    await db_session.commit()
    prompt = await counter_prompt(client, session, target, guest)
    await send(client, route+'/reaction', guest, counter_choice(target, combat, prompt, 'decline'))
    final = (await send(client, route+'/spell-confirm', host, req)).json()
    assert final['heal'] == 7 and rolls == [(8, 4)]
    await db_session.refresh(caster)
    await db_session.refresh(target)
    assert target.hp_current == 15 and not caster.class_resources['sorcery_points']


async def test_readied_distant_cure_wounds_uses_the_original_payment_at_release(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice):
    setup = await prepare(client, db_session, two_observers, sample_module, sample_user, resource=SLOT_SOURCE)
    session, caster, target, host, guest = setup
    learn(caster)
    combat = await open_battle(client, db_session, setup)
    combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 4, 'y': 5, 'z': 0},
        target.id: {'x': 2, 'y': 5, 'z': 30}}
    await db_session.commit()
    set_dice, rolls = recorded_dice
    set_dice(damage=[4, 5])
    route = f'/game/combat/{session.id}'
    body = {**ready_body(caster, combat, target.id, SLOT_SOURCE, 2), 'metamagic': 'distant'}
    staged = (await send(client, route+'/ready-action', host, body)).json()
    assert staged['concentration_started'] and not rolls
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.class_resources['sorcery_points'] == 0 and caster.spell_slots['2nd'] == 0
    caster.class_resources = {**caster.class_resources, 'metamagic_known': ['subtle']}
    await db_session.commit()
    await end_turn(client, route, host, combat)
    await db_session.refresh(combat)
    move = movement(combat, target, 3)
    assert (await send(client, route+'/move', guest, move)).json()['pending_movement']
    prompt = await waiting_choice(client, route, host, caster)
    body = choice(caster, combat, prompt, 'ready_spell')
    released = (await send(client, route+'/reaction', host, body)).json()
    assert (await send(client, route+'/reaction', host, body)).json() == released
    await db_session.refresh(target)
    await db_session.refresh(caster)
    assert target.hp_current == 20 and rolls == [(8, 4), (8, 5)]
    assert caster.class_resources['sorcery_points'] == 0 and caster.class_resources[RESOURCE_KEY] == 1
    assert caster.spell_slots == {'1st': 2, '2nd': 0}


@pytest.mark.parametrize('countered', [False, True])
async def test_exploration_distant_cure_wounds_pays_once_before_counterspell(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice, countered):
    session, caster, target, host, guest = await prepare(
        client, db_session, two_observers, sample_module, sample_user, resource=SLOT_SOURCE, z=30)
    learn(caster)
    target.char_class, target.level = 'Wizard', 5
    target.known_spells = target.prepared_spells = ['Counterspell']
    target.spell_slots = {'3rd': 1}
    await db_session.commit()
    view = await observe(client, session, caster, host)
    assert target.id not in {t['id'] for t in view['cure_wounds_targets']}
    assert target.id in {t['id'] for t in view['cure_wounds_distant_targets']}
    set_dice, rolls = recorded_dice
    set_dice(damage=[4])
    body = {**command(view, caster, target.id), 'metamagic': 'distant'}
    waiting = (await send(client, endpoint(session), host, body)).json()
    assert waiting['status'] == 'pending_counterspell' and waiting['world_tick'] == view['world_tick'] and not rolls
    await db_session.refresh(caster)
    assert caster.class_resources['sorcery_points'] == caster.class_resources[RESOURCE_KEY] == 0
    caster.class_resources = {**caster.class_resources, 'metamagic_known': ['subtle']}
    await db_session.commit()
    route = f'/game/sessions/{session.id}'
    view_guest = (await client.get(route, headers=guest)).json()
    prompt = view_guest['game_state']['pending_exploration_reaction']
    reaction = {'prompt_id': prompt['id'], 'character_id': target.id,
        'reaction_type': 'counterspell' if countered else 'decline'}
    if countered:
        reaction['spell_slot_level'] = 3
    await send(client, route+'/exploration-reaction', guest, reaction)
    final = (await send(client, endpoint(session), host, body)).json()
    assert final['status'] == ('countered' if countered else 'resolved')
    assert final['world_tick'] == view['world_tick'] + 1
    assert (await send(client, endpoint(session), host, body)).json() == final
    await db_session.refresh(caster)
    await db_session.refresh(target)
    assert target.hp_current == (8 if countered else 15)
    assert caster.class_resources['sorcery_points'] == caster.class_resources[RESOURCE_KEY] == 0
    assert caster.spell_slots == {'1st': 2, '2nd': 1}
    assert rolls == ([] if countered else [(8, 4)])
