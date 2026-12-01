import json
from collections import deque
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.auth import create_token
from services.artificer_initiate_service import RESOURCE_KEY, SLOT_SOURCE, SOURCE_ID
from services.banishment_continuation_service import LEDGER
from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from services.exploration_reaction_service import pending_exploration_reaction
from services.instant_counterspell_service import windows
from services.langgraph_client import langgraph_client
from services.world_banishment_return_service import journal
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_hazard_absorb_counterspell_159 import add_counter_pair, assert_terminal_replays
from tests.integration.test_hazard_absorb_native_156 import absorb_choice, dice_plan, public_prompt
from tests.integration.test_hazard_absorb_return_158 import allow_absorb
from tests.integration.test_indomitable_hazards import hazard_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice, prompt as counter_prompt
from tests.integration.test_mending_targets import scene
from tests.integration.test_spell_hit_shield import shield_battle, start, choice  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401
from tests.integration.test_world_banishment_absorb_164 import public_only, saved_state
from tests.integration.test_world_banishment_returns import command, prepare

pytestmark = pytest.mark.integration


def learn(reactor, *, used=False):
    reactor.known_spells = reactor.prepared_spells = []
    reactor.feats = [{'name': 'Artificer Initiate', 'cantrip': 'Mending', 'spell': 'Absorb Elements', 'tool': 'smith'}]
    reactor.class_resources = {**(reactor.class_resources or {}), RESOURCE_KEY: int(not used)}
    reactor.equipment = {}


def selection(source):
    return {'absorb_elements_source': source, **({'spell_slot_level': 3} if source == SLOT_SOURCE else {})}


def projected_choices(prompt):
    return [(row.get('absorb_elements_source'), row['spell_slot_level']) for row in prompt['options']
            if row['type'] == 'absorb_elements']


@pytest.mark.parametrize('source', [SOURCE_ID, SLOT_SOURCE])
async def test_spell_hit_absorb_elements_pays_feat_or_slot(client, db_session, shield_battle, combat_server_dice, source):
    session, _, combat, headers, body, reactor = shield_battle
    learn(reactor)
    if source == SOURCE_ID:
        reactor.char_class = 'Artificer'
    reactor.spell_slots = {'1st': 2, '3rd': 1}
    set_character_control(session, reactor, user_id=session.user_id)
    body['spell_name'] = '火焰射线'
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[3])
    url, root, waiting = await start(client, shield_battle)
    assert waiting['pending_save'], waiting
    board = (await client.get(url, headers=headers)).json()
    prompt = board['turn_states'][reactor.id]['pending_attack_reaction']
    assert projected_choices(prompt) == [(SOURCE_ID, 1), (SLOT_SOURCE, 1), (SLOT_SOURCE, 3)]
    answer = {**choice(reactor, combat, prompt, 'absorb_elements'), **selection(source)}
    paid = await client.post(url + '/reaction', headers=headers, json=answer)
    assert paid.status_code == 200 and paid.json()['damage'] == 3, paid.text
    await db_session.refresh(reactor)
    level = 1 if source == SOURCE_ID else 3
    assert reactor.hp_current == 97
    assert reactor.class_resources[RESOURCE_KEY] == int(source == SLOT_SOURCE)
    assert reactor.spell_slots == {'1st': 2, '3rd': int(source == SOURCE_ID)}
    rider = reactor.class_resources['absorb_elements']
    assert rider['damage_dice'] == f'{level}d6' and rider['damage_type'] == 'fire'
    replay = await client.post(url + '/reaction', headers=headers, json=answer)
    assert replay.status_code == 200 and replay.json() == paid.json()
    alternate = {**choice(reactor, combat, prompt, 'absorb_elements'),
        **selection(SLOT_SOURCE if source == SOURCE_ID else SOURCE_ID)}
    assert (await client.post(url + '/reaction', headers=headers, json=alternate)).status_code == 409
    assert (await client.post(url + '/spell-confirm', headers=headers, json=root)).json()['damage'] == 3


@pytest.mark.parametrize('source,response_kind', [(SOURCE_ID, 'decline'), (SLOT_SOURCE, 'counterspell')])
async def test_movement_hazard_counter_keeps_paid_feat_source(
        client, db_session, hazard_battle, monkeypatch, source, response_kind):
    session, reactor, combat, headers, move = hazard_battle
    await allow_absorb(db_session, reactor)
    learn(reactor)
    reactor.spell_slots = {'1st': 2, '3rd': 1}
    peer = await add_counter_pair(db_session, session, reactor, combat)
    queues, rolls = dice_plan(monkeypatch, d20=[1], damage=[6, 6])
    url = f'/game/combat/{session.id}'
    moving = await client.post(url + '/move', headers=headers, json=move)
    assert moving.status_code == 200, moving.text
    offered = await public_prompt(client, url, headers, reactor, 'hazard_absorb')
    assert projected_choices(offered) == [(SOURCE_ID, 1), (SLOT_SOURCE, 1), (SLOT_SOURCE, 3)]
    answer = absorb_choice(reactor, combat, offered)
    answer.pop('spell_slot_level')
    answer.update(selection(source))
    paid = await client.post(url + '/reaction', headers=headers, json=answer)
    assert paid.status_code == 200 and paid.json().get('pending_counterspell'), paid.text
    for obj in (session, reactor, combat):
        await db_session.refresh(obj)
    level = 1 if source == SOURCE_ID else 3
    saved, = windows(session).values()
    assert saved.stack[0].spell_level == level and saved.cast_state['payment']['absorb_elements_source'] == source
    assert reactor.hp_current == 60 and reactor.class_resources[RESOURCE_KEY] == int(source == SLOT_SOURCE)
    assert reactor.spell_slots == {'1st': 2, '3rd': int(source == SOURCE_ID)}
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == paid.json()
    prompt = await counter_prompt(client, session, peer, headers)
    finish = counter_choice(peer, combat, prompt, response_kind,
        **({'spell_slot_level': 3} if response_kind == 'counterspell' else {}))
    ended = await client.post(url + '/reaction', headers=headers, json=finish)
    assert ended.status_code == 200 and not ended.json().get('pending_counterspell'), ended.text
    await db_session.refresh(reactor)
    await db_session.refresh(session)
    if response_kind == 'counterspell':
        assert reactor.hp_current == 54 and reactor.class_resources['absorb_elements']['damage_dice'] == '3d6'
    else:
        assert reactor.hp_current == 48 and 'absorb_elements' not in reactor.class_resources
    assert reactor.class_resources[RESOURCE_KEY] == int(source == SLOT_SOURCE)
    assert not windows(session) and len(rolls) == 3 and not any(queues.values())
    await assert_terminal_replays(client, db_session, session, reactor, peer, combat, headers, url,
        [('/move', move), ('/reaction', answer), ('/reaction', finish)])


async def test_trap_absorb_locked_offer_does_not_gain_new_feat_slot(client, db_session, sample_user,
        sample_session, sample_character, recorded_dice, monkeypatch):
    session, reactor = sample_session, sample_character
    learn(reactor)
    reactor.hp_current = 30
    reactor.spell_slots = {}
    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    scene(session, reactor, {reactor.id: {'x': 5, 'y': 5}})
    await db_session.commit()
    trap = {'id': str(uuid4()), 'name': '火焰陷阱', 'save_ability': 'dex', 'save_dc': 15,
        'damage_dice': '1d6', 'damage_type': 'fire'}
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': '机关喷出火焰。', 'needs_check': {'required': False},
        'state_delta': {'trap_triggers': [{'target_id': reactor.id, 'trap': trap}]}, 'player_choices': [],
    })})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    dice, rolls = recorded_dice
    dice(d20=[1], damage=[6])
    root = {'session_id': session.id, 'character_id': reactor.id,
        'action_text': '我转动闸门把手。', 'idempotency_key': str(uuid4())}
    started = await client.post('/game/action', headers=headers, json=root)
    assert started.status_code == 200, started.text
    prompt = started.json()['exploration_reaction_prompt']
    assert projected_choices(prompt) == [(SOURCE_ID, 1)]
    await db_session.refresh(reactor)
    reactor.spell_slots = {'3rd': 1}
    await db_session.commit()
    url = f'/game/sessions/{session.id}/exploration-reaction'
    answer = {'prompt_id': prompt['id'], 'character_id': reactor.id, 'reaction_type': 'absorb_elements'}
    denied = await client.post(url, headers=headers, json={**answer, **selection(SLOT_SOURCE)})
    assert denied.status_code == 409, denied.text
    await db_session.refresh(reactor)
    assert reactor.spell_slots == {'3rd': 1} and reactor.hp_current == 30 and reactor.class_resources[RESOURCE_KEY] == 1
    answer.update(selection(SOURCE_ID))
    done = await client.post(url, headers=headers, json=answer)
    assert done.status_code == 200, done.text
    effect = done.json()['reaction_effect']
    assert effect['absorb_elements_source'] == SOURCE_ID and effect['damage_dice'] == '1d6'
    await db_session.refresh(reactor)
    assert reactor.hp_current == 27 and reactor.spell_slots == {'3rd': 1} and reactor.class_resources[RESOURCE_KEY] == 0
    assert (await client.post(url, headers=headers, json=answer)).content == done.content
    assert (await client.post('/game/action', headers=headers, json=root)).status_code == 200
    assert rolls == [(20, 1), (6, 6)]
    dm.assert_awaited_once()


async def test_world_return_absorb_slot_locks_original_source_rank(client, db_session, fighter_battle, monkeypatch):
    from services import dnd_dice

    session, reactor, _, headers = fighter_battle
    key, _, return_id = await prepare(db_session, fighter_battle, saving=True)
    reactor.char_class, reactor.subclass, reactor.level = 'Wizard', None, 5
    reactor.derived = {**calc_derived('Wizard', 5, reactor.ability_scores), 'hp_max': 100}
    reactor.hp_current = 100
    learn(reactor, used=True)
    reactor.class_resources.pop('indomitable_remaining', None)
    reactor.spell_slots = {'1st': 2, '3rd': 1}
    ledger = deepcopy(session.game_state[LEDGER])
    for hazard in ledger['casts'][key]['arena']['grid_data'].values():
        hazard['damage_dice'] = '2d6'
    session.game_state = {**session.game_state, LEDGER: ledger}
    await db_session.commit()
    dice = {6: deque([6, 6]), 20: deque([1])}
    monkeypatch.setattr(dnd_dice.random, 'randint', lambda low, high: dice[high].popleft())
    url = f'/game/sessions/{session.id}'
    parent = command(reactor, return_id)
    waiting = await client.post(url + '/banishment-returns', headers=headers, json=parent)
    assert waiting.status_code == 200 and waiting.json()['status'] == 'awaiting_choice', waiting.text
    await db_session.refresh(session)
    prompt = pending_exploration_reaction(session)
    assert projected_choices(prompt) == [(SLOT_SOURCE, 1), (SLOT_SOURCE, 3)]
    assert journal(session)['events'][return_id]['absorb_offer']['version'] == 4
    await db_session.refresh(reactor)
    reactor.class_resources = {**reactor.class_resources, RESOURCE_KEY: 1}
    await db_session.commit()
    path = url + '/exploration-reaction'
    answer = {'prompt_id': prompt['id'], 'character_id': reactor.id, 'reaction_type': 'absorb_elements'}
    rejected = await client.post(path, headers=headers, json={**answer, **selection(SOURCE_ID)})
    assert rejected.status_code == 409, rejected.text
    done = await client.post(path, headers=headers, json={**answer, **selection(SLOT_SOURCE)})
    assert done.status_code == 200, done.text
    public_only(done.json())
    terminal = await saved_state(db_session, session, reactor)
    assert reactor.hp_current == 94 and reactor.spell_slots == {'1st': 2, '3rd': 0}
    assert reactor.class_resources[RESOURCE_KEY] == 1 and reactor.class_resources['absorb_elements']['damage_dice'] == '3d6'
    assert (await client.post(path, headers=headers, json={**answer, **selection(SLOT_SOURCE)})).content == done.content
    assert (await client.post(url + '/banishment-returns', headers=headers, json=parent)).json()['damage'] == 6
    assert await saved_state(db_session, session, reactor) == terminal and not any(dice.values())
