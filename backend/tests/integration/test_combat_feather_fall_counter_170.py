"""Check the real Feather Fall Counterspell parent through native commands."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import GameLog
from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_combat_feather_fall_169 import (
    authored_combat_drop, capture, persisted, public_only, upload_env,  # noqa: F401
)
from tests.integration.test_hazard_absorb_counterspell_159 import add_counter_pair, safe_counter
from tests.integration.test_long_casting_counterspell import choice as counter_choice


pytestmark = pytest.mark.integration


def assert_public(value):
    public_only(value)
    safe_counter(value)


async def add_reactors(db, session, actor, combat, *, offer_party_choice, obstacle=None):
    # The parent fixture starts a real battle from a formal author upload. Add
    # the same trusted encounter resources used by the environmental counter tests.
    await db.refresh(session)
    peer = await add_counter_pair(db, session, actor, combat)
    if not offer_party_choice:
        peer.known_spells = peer.prepared_spells = []
    enemy_id = session.game_state['enemies'][0]['id']
    combat.entity_positions = {**combat.entity_positions, peer.id: {'x': 5, 'y': 2, 'z': 20},
        enemy_id: {'x': 15, 'y': 10, 'z': 0} if obstacle == 'range' else {'x': 6, 'y': 1, 'z': 20}}
    if obstacle == 'wall':
        combat.grid_data = {**combat.grid_data, '4_1': {'terrain': 'wall'}}
    await db.commit()
    return peer, enemy_id


async def snapshot(db, session, actor, combat, peer):
    main = await persisted(db, session, actor, combat)
    await db.refresh(peer)
    logs = (await db.scalars(select(GameLog).where(GameLog.session_id == session.id).order_by(GameLog.id))).all()
    return main, deepcopy((peer.spell_slots, peer.hp_current,
        [(log.id, log.content, log.dice_result) for log in logs]))


async def confirm(client, url, headers, endpoint, body, label):
    result = await client.post(url + endpoint, headers=headers, json=body)
    capture(label, result)
    assert result.status_code == 200, result.text
    data = result.json()
    assert_public(data)
    return data


async def begin_fall(client, url, headers, actor, combat, label):
    move = {'entity_id': actor.id, 'to_x': 2, 'to_y': 1, 'request_id': str(uuid4()),
            'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    waiting = await confirm(client, url, headers, '/move', move, label + '-move')
    assert waiting.get('pending_movement') and waiting['reaction_prompt']['trigger'] == 'fall_damage', waiting
    fall = {'character_id': actor.id, 'combat_id': combat.id, 'target_id': actor.id,
            'pending_reaction_id': waiting['reaction_prompt']['pending_reaction_id'], 'reaction_type': 'feather_fall'}
    return move, fall


async def restored(client, url, headers, label):
    result = await client.get(url, headers=headers)
    capture(label, result)
    assert result.status_code == 200, result.text
    data = result.json()
    assert_public(data)
    return data


async def check_terminal(client, url, headers, db, session, actor, combat, peer, commands, label):
    before = await snapshot(db, session, actor, combat, peer)
    for index, (endpoint, command) in enumerate(commands):
        first = await confirm(client, url, headers, endpoint, command, f'{label}-replay-{index}-1')
        second = await confirm(client, url, headers, endpoint, command, f'{label}-replay-{index}-2')
        assert first == second
        assert not any(first.get(key) for key in (
            'pending_counterspell', 'pending_save', 'pending_movement', 'pending_damage', 'pending_concentration')), first
        assert first.get('reaction_prompt') is None, first
    assert await snapshot(db, session, actor, combat, peer) == before


@pytest.mark.parametrize('answer', ['decline', 'counterspell'])
async def test_paid_feather_fall_counter_stack_keeps_original_movement_and_receipts(
        client, db_session, authored_combat_drop, monkeypatch, answer):
    session, actor, combat, headers, queues, rolls = authored_combat_drop
    peer, enemy_id = await add_reactors(db_session, session, actor, combat, offer_party_choice=True)
    url = f'/game/combat/{session.id}'
    move, fall = await begin_fall(client, url, headers, actor, combat, answer)
    paid = await confirm(client, url, headers, '/reaction', fall, answer + '-paid')
    assert paid.get('pending_counterspell'), paid
    await snapshot(db_session, session, actor, combat, peer)
    assert actor.hp_current == 30 and actor.spell_slots == {'1st': 1}
    assert combat.entity_positions[actor.id] == {'x': 2, 'y': 1, 'z': 20}
    assert combat.turn_states[actor.id]['movement_used'] == 1
    assert combat.turn_states[actor.id]['reaction_used'] and combat.turn_states[enemy_id]['reaction_used']
    assert session.game_state['enemies'][0]['spell_slots'] == {'3rd': 0}
    assert peer.spell_slots == {'3rd': 1} and rolls == [(20, 18), (20, 1)]
    assert len(read_gameplay_state(session).adjudication.instant_counter_windows) == 1

    before = await snapshot(db_session, session, actor, combat, peer)
    first, second = [await restored(client, url, headers, f'{answer}-window-{i}') for i in (1, 2)]
    prompt = first['turn_states'][peer.id]['pending_spell_reaction']
    assert second['turn_states'][peer.id]['pending_spell_reaction'] == prompt
    assert paid['reaction_prompt']['pending_reaction_id'] == prompt['pending_reaction_id']
    assert prompt['caster_id'] == enemy_id and prompt['spell_level'] == 3
    assert [option['spell_slot_level'] for option in prompt['options']] == [3]
    assert await confirm(client, url, headers, '/reaction', fall, answer + '-paid-retrieved') == paid
    resumed = await confirm(client, url, headers, '/move', move, answer + '-move-retrieved')
    assert resumed.get('pending_counterspell') and resumed['reaction_prompt']['pending_reaction_id'] == prompt['pending_reaction_id']
    assert await snapshot(db_session, session, actor, combat, peer) == before
    assert rolls == [(20, 18), (20, 1)]

    reaction = counter_choice(peer, combat, prompt, answer,
        **({'spell_slot_level': 3} if answer == 'counterspell' else {}))
    if answer == 'counterspell':
        anonymous = await client.post(url + '/reaction', json=reaction)
        capture(answer + '-anonymous', anonymous)
        assert anonymous.status_code in {401, 403}, anonymous.text
        wrong = await client.post(url + '/reaction', headers=headers, json={**reaction, 'target_id': actor.id})
        capture(answer + '-wrong-caster', wrong)
        assert wrong.status_code == 409, wrong.text
        assert await snapshot(db_session, session, actor, combat, peer) == before

    done = await confirm(client, url, headers, '/reaction', reaction, answer + '-resolved')
    assert not done.get('pending_counterspell') and not done.get('pending_movement'), done
    await snapshot(db_session, session, actor, combat, peer)
    protected = answer == 'counterspell'
    assert actor.hp_current == (30 if protected else 23) and actor.spell_slots == {'1st': 1}
    assert combat.turn_states[actor.id]['reaction_used'] and combat.turn_states[enemy_id]['reaction_used']
    assert bool(combat.turn_states[peer.id].get('reaction_used')) == protected
    assert combat.turn_states[actor.id]['movement_used'] == 1
    assert combat.entity_positions[actor.id] == {'x': 2, 'y': 1, 'z': 20 if protected else 0}
    assert ('prone' in actor.conditions) == (not protected)
    assert session.game_state['enemies'][0]['spell_slots'] == {'3rd': 0}
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert peer.spell_slots == {'3rd': int(not protected)}
    expected = [(20, 18), (20, 1)] + ([] if protected else [(6, 3), (6, 4)])
    assert rolls == expected
    await check_terminal(client, url, headers, db_session, session, actor, combat, peer,
        [('/move', move), ('/reaction', fall), ('/reaction', reaction)], answer)
    assert rolls == expected
    if not protected:
        assert not any(queues.values())
        return

    from services import ai_combat_agent
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', AsyncMock(return_value={
        'action_type': 'dodge', 'action_name': 'Dodge', '_planned': True, 'reason': 'offline clock'}))
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    for _ in range(len(combat.turn_order)):
        await db_session.refresh(combat)
        entry = combat.turn_order[combat.current_turn_index]
        is_player = entry.get('is_player') is True
        command = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat),
                   **({'request_id': str(uuid4())} if is_player else {})}
        await confirm(client, url, headers, '/end-turn' if is_player else '/ai-turn', command,
            f'{answer}-advance-{combat.current_turn_index}')
    await db_session.refresh(actor)
    final = await restored(client, url, headers, answer + '-round2')
    assert final['round_number'] == 2 and final['entity_positions'][actor.id]['z'] == 0
    assert actor.hp_current == 30 and actor.spell_slots == {'1st': 1} and 'prone' not in actor.conditions
    assert rolls == expected


@pytest.mark.parametrize('obstacle', [None, 'wall', 'range'], ids=['visible', 'wall', 'out-of-range'])
async def test_feather_fall_checks_real_enemy_sight_and_range_before_spend(
        client, db_session, authored_combat_drop, obstacle):
    session, actor, combat, headers, _, rolls = authored_combat_drop
    peer, enemy_id = await add_reactors(db_session, session, actor, combat,
        offer_party_choice=False, obstacle=obstacle)
    url = f'/game/combat/{session.id}'
    label = obstacle or 'visible'
    move, fall = await begin_fall(client, url, headers, actor, combat, label)
    done = await confirm(client, url, headers, '/reaction', fall, label + '-resolved')
    assert not done.get('pending_counterspell') and not done.get('pending_movement'), done
    await snapshot(db_session, session, actor, combat, peer)
    countered = obstacle is None
    assert actor.hp_current == (23 if countered else 30)
    assert actor.spell_slots == {'1st': 1} and combat.turn_states[actor.id]['reaction_used']
    assert combat.turn_states[actor.id]['movement_used'] == 1
    assert combat.entity_positions[actor.id] == {'x': 2, 'y': 1, 'z': 0 if countered else 20}
    assert ('prone' in actor.conditions) == countered
    assert session.game_state['enemies'][0]['spell_slots'] == {'3rd': int(not countered)}
    assert bool(combat.turn_states.get(enemy_id, {}).get('reaction_used')) == countered
    assert peer.spell_slots == {'3rd': 1}
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    expected = [(20, 18), (20, 1)] + ([(6, 3), (6, 4)] if countered else [])
    assert rolls == expected
    await check_terminal(client, url, headers, db_session, session, actor, combat, peer,
        [('/move', move), ('/reaction', fall)], label)
    assert rolls == expected


async def test_countered_feather_fall_resumes_actual_damage_and_indomitable_once(
        client, db_session, authored_combat_drop):
    session, actor, combat, headers, queues, rolls = authored_combat_drop
    actor.char_class, actor.subclass, actor.level = 'Fighter', 'Eldritch Knight', 9
    actor.derived = {**calc_derived(actor.char_class, actor.level, actor.ability_scores), 'hp_max': 30}
    actor.proficient_saves = ['str', 'con']
    actor.class_resources = {'indomitable_remaining': 1}
    actor.concentration = 'Protection from Evil and Good'
    await db_session.commit()
    queues[20].extend([1, 20])
    peer, enemy_id = await add_reactors(db_session, session, actor, combat, offer_party_choice=True)
    url = f'/game/combat/{session.id}'
    label = 'countered-concentration'
    move, fall = await begin_fall(client, url, headers, actor, combat, label)
    paid = await confirm(client, url, headers, '/reaction', fall, label + '-paid')
    assert paid.get('pending_counterspell') and rolls == [(20, 18), (20, 1)]
    decline = counter_choice(peer, combat, paid['reaction_prompt'], 'decline')
    damage = await confirm(client, url, headers, '/reaction', decline, label + '-damage')
    assert damage.get('pending_save') and not damage.get('pending_counterspell'), damage
    await snapshot(db_session, session, actor, combat, peer)
    assert actor.hp_current == 23 and 'prone' in actor.conditions and actor.spell_slots == {'1st': 1}
    assert actor.class_resources['indomitable_remaining'] == 1 and actor.concentration == 'Protection from Evil and Good'
    assert combat.entity_positions[actor.id] == {'x': 2, 'y': 1, 'z': 0}
    assert combat.turn_states[actor.id]['movement_used'] == 1 and combat.turn_states[actor.id]['reaction_used']
    assert combat.turn_states[enemy_id]['reaction_used'] and peer.spell_slots == {'3rd': 1}
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert rolls == [(20, 18), (20, 1), (6, 3), (6, 4), (20, 1)]
    state = await restored(client, url, headers, label + '-save-window')
    indomitable = state['turn_states'][actor.id]['pending_indomitable']
    assert indomitable['pending_reaction_id'] == damage['reaction_prompt']['pending_reaction_id']
    save = indomitable['save_result']
    assert save['ability'] == 'con' and save['dc'] == 10 and save['d20'] == 1 and not save['success']
    answer = {'character_id': actor.id, 'combat_id': combat.id,
        'pending_reaction_id': indomitable['pending_reaction_id'], 'reaction_type': 'indomitable'}
    finished = await confirm(client, url, headers, '/reaction', answer, label + '-resolved')
    assert not finished.get('pending_movement') and not finished.get('pending_save'), finished
    await snapshot(db_session, session, actor, combat, peer)
    assert actor.class_resources['indomitable_remaining'] == 0 and actor.concentration == 'Protection from Evil and Good'
    assert actor.hp_current == 23 and actor.spell_slots == {'1st': 1}
    assert combat.entity_positions[actor.id] == {'x': 2, 'y': 1, 'z': 0}
    assert combat.turn_states[actor.id]['movement_used'] == 1
    assert not any(queues.values()) and rolls == [(20, 18), (20, 1), (6, 3), (6, 4), (20, 1), (20, 20)]
    await check_terminal(client, url, headers, db_session, session, actor, combat, peer,
        [('/move', move), ('/reaction', fall), ('/reaction', decline), ('/reaction', answer)], label)
    assert rolls == [(20, 18), (20, 1), (6, 3), (6, 4), (20, 1), (20, 20)]


@pytest.mark.parametrize('answer', ['decline', 'counterspell'])
async def test_final_counter_receipt_fault_rolls_back_only_new_cost_and_fall(
        client, db_session, authored_combat_drop, monkeypatch, answer):
    from services import instant_counterspell_service as counters

    session, actor, combat, headers, queues, rolls = authored_combat_drop
    peer, enemy_id = await add_reactors(db_session, session, actor, combat, offer_party_choice=True)
    url = f'/game/combat/{session.id}'
    label = f'atomic-{answer}'
    protected = answer == 'counterspell'
    if not protected:
        queues[6].extend([3, 4])
    move, fall = await begin_fall(client, url, headers, actor, combat, label)
    paid = await confirm(client, url, headers, '/reaction', fall, label + '-paid')
    prompt = paid['reaction_prompt']
    reply = counter_choice(peer, combat, prompt, answer,
        **({'spell_slot_level': 3} if protected else {}))
    key = f"reaction:{prompt['pending_reaction_id']}"
    before = await snapshot(db_session, session, actor, combat, peer)
    assert actor.hp_current == 30 and peer.spell_slots == {'3rd': 1}
    assert actor.spell_slots == {'1st': 1} and session.game_state['enemies'][0]['spell_slots'] == {'3rd': 0}
    assert combat_receipt(session, key) is None and rolls == [(20, 18), (20, 1)]
    installed = counters.remember_choices
    failures = []

    async def fail_after_writing(request_db, request_session, request_combat, window, response):
        answers = await installed(request_db, request_session, request_combat, window, response)
        assert answers[prompt['pending_reaction_id']]['reaction_resolved']
        assert combat_receipt(request_session, key) is not None
        assert not read_gameplay_state(request_session).adjudication.instant_counter_windows
        falling = await request_db.get(type(actor), actor.id)
        defender = await request_db.get(type(peer), peer.id)
        assert falling.hp_current == (30 if protected else 23)
        assert falling.spell_slots == {'1st': 1} and defender.spell_slots == {'3rd': int(not protected)}
        assert request_combat.entity_positions[actor.id]['z'] == (20 if protected else 0)
        assert window.outcome == ('resolved' if protected else 'countered')
        await request_db.flush()
        failures.append(key)
        raise RuntimeError('batch 170 final counter receipt fault')

    with monkeypatch.context() as fault:
        fault.setattr(counters, 'remember_choices', fail_after_writing)
        with pytest.raises(RuntimeError, match='batch 170 final counter receipt fault'):
            await client.post(url + '/reaction', headers=headers, json=reply)
    assert failures == [key] and counters.remember_choices is installed
    assert await snapshot(db_session, session, actor, combat, peer) == before
    assert combat_receipt(session, key) is None
    cold = await restored(client, url, headers, label + '-after-rollback')
    assert cold['turn_states'][peer.id]['pending_spell_reaction']['pending_reaction_id'] == prompt['pending_reaction_id']
    assert cold['entity_positions'][actor.id]['z'] == 20 and cold['entities'][actor.id]['hp_current'] == 30
    assert await confirm(client, url, headers, '/reaction', fall, label + '-paid-retrieved') == paid
    attempt_dice = [] if protected else [(6, 3), (6, 4)]
    assert rolls == [(20, 18), (20, 1), *attempt_dice]

    done = await confirm(client, url, headers, '/reaction', reply, label + '-same-reply')
    assert not done.get('pending_counterspell') and not done.get('pending_movement'), done
    await snapshot(db_session, session, actor, combat, peer)
    assert actor.hp_current == (30 if protected else 23) and actor.spell_slots == {'1st': 1}
    assert combat.entity_positions[actor.id] == {'x': 2, 'y': 1, 'z': 20 if protected else 0}
    assert combat.turn_states[actor.id]['movement_used'] == 1
    assert combat.turn_states[actor.id]['reaction_used'] and combat.turn_states[enemy_id]['reaction_used']
    assert peer.spell_slots == {'3rd': int(not protected)} and session.game_state['enemies'][0]['spell_slots'] == {'3rd': 0}
    if not protected:
        assert done['dice_result']['hazard']['damage_roll']['rolls'] == [3, 4]
        assert done['dice_result']['hazard']['final_damage'] == 7
    await check_terminal(client, url, headers, db_session, session, actor, combat, peer,
        [('/move', move), ('/reaction', fall), ('/reaction', reply)], label)
    assert rolls == [(20, 18), (20, 1), *attempt_dice, *attempt_dice]
