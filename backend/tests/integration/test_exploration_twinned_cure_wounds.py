"""Exploration Twinned Cure Wounds uses one paid cast and two bound targets."""

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from schemas.physical_damage import TouchPosition
from services.artificer_initiate_service import RESOURCE_KEY, SLOT_SOURCE, SOURCE_ID
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.ws_manager import ws_manager
from tests.integration.test_artificer_disguise import cantrip_scene, two_observers  # noqa: F401
from tests.integration.test_combat_minor_illusion import send
from tests.integration.test_exploration_cure_wounds import command, prepare
from tests.integration.test_exploration_disguise_observers import npc
from tests.integration.test_exploration_illusion_interaction import observe
from tests.integration.test_exploration_narrative_cantrips import endpoint
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


def learn(caster, *, points=2):
    caster.level = 3
    caster.class_resources = {**caster.class_resources, 'metamagic_known': ['twinned', 'distant'],
        'sorcery_points': points}


def twin(view, caster, first, second, *, payment=SLOT_SOURCE, rank=2):
    return {**command(view, caster, first, payment, rank), 'metamagic': 'twinned', 'second_target_id': second}


def add_guards(session, patient):
    state = read_gameplay_state(session)
    state.world.physical_scene.positions[patient.id] = TouchPosition(x=3, y=5)
    npc(state, 'guard', 5).name = '卫兵'
    npc(state, 'unseen', 4, z=5, hidden=True)
    write_gameplay_state(session, state)
    actors = [{'id': identity+'-actor', 'name': identity, 'source_monster_id': identity,
        'hp_current': 5, 'hp_max': 10, 'conditions': []} for identity in ('guard', 'unseen')]
    session.game_state = {**session.game_state, 'enemies': actors}


async def test_exploration_twinned_heals_party_and_visible_npc_in_one_interval(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice):
    session, caster, patient, owner, guest = await prepare(
        client, db_session, two_observers, sample_module, sample_user, resource=SLOT_SOURCE, hp=0)
    learn(caster)
    patient.death_saves, patient.conditions = {'successes': 1, 'failures': 1}, ['unconscious', 'prone']
    add_guards(session, patient)
    await db_session.commit()
    view = await observe(client, session, caster, owner)
    assert view['cure_wounds_twinned_levels'] == [1, 2]
    assert {patient.id, 'guard'} <= {row['id'] for row in view['cure_wounds_targets']}
    assert 'unseen' not in str(view)
    body = twin(view, caster, patient.id, 'guard')
    denied = await client.post(endpoint(session), headers=guest, json=body)
    assert denied.status_code == 403
    set_dice, rolls = recorded_dice
    set_dice(damage=[4, 5])
    socket = AsyncMock()
    await ws_manager.connect(session.id, patient.user_id, socket)
    try:
        cast = await send(client, endpoint(session), owner, body)
        outcome = cast.json()
        assert outcome['status'] == 'resolved' and outcome['elapsed_seconds'] == 6
        assert outcome['world_tick'] == view['world_tick'] + 1 and 'healing' not in outcome
        assert outcome['twinned_healing']['targets'] == [
            {'target_id': patient.id, 'restored_hp': 12}, {'target_id': 'guard', 'restored_hp': 5}]
        assert outcome['twinned_healing']['dice']['spell_mod'] == 3
        frames = [call.args[0] for call in socket.send_json.await_args_list if call.args[0]['type'] == 'gameplay_updated']
        assert len(frames) == 1 and frames[0]['session_revision'] == outcome['session_revision']
        assert 'healing_second' not in str(frames) and 'unseen' not in str(frames)
        assert (await send(client, endpoint(session), owner, body)).content == cast.content
        assert socket.send_json.await_count == 1
        swapped = {**body, 'target_id': 'guard', 'second_target_id': patient.id}
        assert (await client.post(endpoint(session), headers=owner, json=swapped)).status_code == 409
    finally:
        await ws_manager.disconnect(socket)
    for row in (caster, patient, session):
        await db_session.refresh(row)
    assert caster.spell_slots == {'1st': 2, '2nd': 0}
    assert caster.class_resources[RESOURCE_KEY] == 1 and caster.class_resources['sorcery_points'] == 0
    assert patient.hp_current == 12 and not patient.death_saves and patient.conditions == ['prone']
    assert [actor['hp_current'] for actor in session.game_state['enemies']] == [10, 5]
    assert read_gameplay_state(session).world.entities['guard'].state['hp_current'] == 10
    assert rolls == [(8, 4), (8, 5)]


async def test_exploration_twinned_rejects_bad_second_target_or_unfunded_rank_before_payment(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice):
    session, caster, patient, owner, _ = await prepare(
        client, db_session, two_observers, sample_module, sample_user, resource=SLOT_SOURCE)
    learn(caster, points=1)
    add_guards(session, patient)
    await db_session.commit()
    view = await observe(client, session, caster, owner)
    assert view['cure_wounds_twinned_levels'] == [1]
    pair = twin(view, caster, patient.id, 'guard')
    for body, expected in (
            ({**pair, 'second_target_id': patient.id}, 422),
            ({**pair, 'second_target_id': None}, 422),
            ({**pair, 'metamagic': 'distant'}, 422),
            (pair, 400),
            (twin(view, caster, patient.id, 'unseen', payment=SOURCE_ID, rank=1), 400),
            (twin(view, caster, patient.id, 'invented', payment=SOURCE_ID, rank=1), 400)):
        response = await client.post(endpoint(session), headers=owner, json={**body, 'request_id': str(uuid4())})
        assert response.status_code == expected, response.text
    await db_session.refresh(caster)
    assert caster.class_resources[RESOURCE_KEY] == caster.class_resources['sorcery_points'] == 1
    assert caster.spell_slots == {'1st': 2, '2nd': 1} and not recorded_dice[1]
    assert (await observe(client, session, caster, owner))['world_tick'] == view['world_tick']


@pytest.mark.parametrize('answer', ['decline', 'counterspell', 'second_moved'])
async def test_exploration_twinned_counterspell_preserves_both_bound_targets(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice, answer):
    session, caster, patient, owner, guest = await prepare(
        client, db_session, two_observers, sample_module, sample_user, resource=SLOT_SOURCE)
    learn(caster, points=1)
    caster.hp_current = 10
    caster.derived = {**caster.derived, 'hp_max': 30}
    patient.char_class, patient.level = 'Wizard', 5
    patient.known_spells = patient.prepared_spells = ['Counterspell']
    patient.spell_slots = {'3rd': 1}
    await db_session.commit()
    view = await observe(client, session, caster, owner)
    body = twin(view, caster, caster.id, patient.id, payment=SOURCE_ID, rank=1)
    set_dice, rolls = recorded_dice
    set_dice(damage=[4])
    waiting = await send(client, endpoint(session), owner, body)
    assert waiting.json()['status'] == 'pending_counterspell' and waiting.json()['world_tick'] == view['world_tick']
    assert (await send(client, endpoint(session), owner, body)).content == waiting.content and not rolls
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert caster.class_resources[RESOURCE_KEY] == caster.class_resources['sorcery_points'] == 0
    caster.ability_scores = {**caster.ability_scores, 'int': 6}
    caster.feats = []
    caster.class_resources = {**caster.class_resources, 'metamagic_known': ['distant', 'subtle']}
    if answer == 'second_moved':
        state = read_gameplay_state(session)
        state.world.physical_scene.positions[patient.id] = TouchPosition(x=3, y=5)
        write_gameplay_state(session, state)
    await db_session.commit()
    route = f'/game/sessions/{session.id}'
    prompt = (await client.get(route, headers=guest)).json()['game_state']['pending_exploration_reaction']
    assert prompt['spell_name'] == '治愈创伤' and 'healing_second' not in str(prompt)
    reaction = {'prompt_id': prompt['id'], 'character_id': patient.id,
        'reaction_type': 'counterspell' if answer == 'counterspell' else 'decline'}
    if answer == 'counterspell':
        reaction['spell_slot_level'] = 3
    settled = await send(client, route+'/exploration-reaction', guest, reaction)
    assert (await send(client, route+'/exploration-reaction', guest, reaction)).content == settled.content
    final = await send(client, endpoint(session), owner, body)
    outcome = final.json()
    assert outcome['status'] == {'decline': 'resolved', 'counterspell': 'countered', 'second_moved': 'interrupted'}[answer]
    assert outcome['world_tick'] == view['world_tick'] + 1 and outcome['elapsed_seconds'] == 6
    assert (await send(client, endpoint(session), owner, body)).content == final.content
    await db_session.refresh(patient)
    await db_session.refresh(caster)
    healed = answer == 'decline'
    assert (caster.hp_current, patient.hp_current) == ((17, 15) if healed else (10, 8))
    assert caster.class_resources[RESOURCE_KEY] == caster.class_resources['sorcery_points'] == 0
    assert caster.spell_slots == {'1st': 2, '2nd': 1}
    assert patient.spell_slots['3rd'] == int(answer != 'counterspell')
    assert rolls == ([(8, 4)] if healed else [])
    assert ('twinned_healing' in outcome) is healed


async def test_exploration_twinned_rolls_back_both_heals_payment_and_time_on_second_failure(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice, monkeypatch):
    from fastapi import HTTPException
    from services import exploration_cure_wounds_service as service

    session, caster, patient, owner, _ = await prepare(
        client, db_session, two_observers, sample_module, sample_user, resource=SLOT_SOURCE)
    learn(caster)
    add_guards(session, patient)
    await db_session.commit()
    view = await observe(client, session, caster, owner)
    body = twin(view, caster, patient.id, 'guard')
    set_dice, rolls = recorded_dice
    set_dice(damage=[4, 5])

    def fail_second(*_args):
        raise HTTPException(503, 'Injected NPC healing failure')

    with monkeypatch.context() as interruption:
        interruption.setattr(service, '_heal_npc', fail_second)
        failed = await client.post(endpoint(session), headers=owner, json=body)
    assert failed.status_code == 503
    for row in (caster, patient, session):
        await db_session.refresh(row)
    assert patient.hp_current == 8 and session.game_state['enemies'][0]['hp_current'] == 5
    assert caster.class_resources['sorcery_points'] == 2 and caster.spell_slots == {'1st': 2, '2nd': 1}
    assert (await observe(client, session, caster, owner))['world_tick'] == view['world_tick']
    set_dice(damage=[4, 5])
    final = await send(client, endpoint(session), owner, body)
    assert final.json()['status'] == 'resolved' and final.json()['world_tick'] == view['world_tick'] + 1
    assert (await send(client, endpoint(session), owner, body)).content == final.content
    assert rolls == [(8, 4), (8, 5)] * 2
