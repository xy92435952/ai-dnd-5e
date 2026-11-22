"""Environmental saves, paid Absorb, concentration and original commands via HTTP."""
from collections import deque
from copy import deepcopy

import pytest
from sqlalchemy import select

from models import GameLog
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_indomitable_hazards import hazard_battle, add_passenger, choice  # noqa: F401
from tests.integration.test_turn_start_indomitable_hazards import turn_hazard_battle, turn_request  # noqa: F401

pytestmark = pytest.mark.integration
PRIVATE = {'continuation', 'completed_hazard', 'hazard_receipts',
           'hazard_absorb', 'hazard_absorption_resolved', 'hazard_absorption_effect'}


def private_free(value):
    if isinstance(value, dict):
        assert not PRIVATE.intersection(value), PRIVATE.intersection(value)
        for child in value.values():
            private_free(child)
    elif isinstance(value, list):
        for child in value:
            private_free(child)


def dice_plan(monkeypatch, *, d20, damage):
    queues = {'d20': deque(d20), 'damage': deque(damage)}
    calls = []
    def roll(low, high):
        kind = 'd20' if high == 20 else 'damage'
        assert queues[kind], f'Unexpected new {kind} die after original saved facts: {calls}'
        result = queues[kind].popleft()
        assert low <= result <= high
        calls.append((low, high, result))
        return result
    monkeypatch.setattr('services.dnd_dice.random.randint', roll)
    return queues, calls


async def configure(db, actor, combat, *, concentration=None, indomitable=2):
    actor.char_class, actor.subclass, actor.level = 'Fighter', 'Eldritch Knight', 13
    actor.derived = calc_derived('Fighter', 13, actor.ability_scores, 'Eldritch Knight')
    actor.equipment = {}
    actor.known_spells = ['Absorb Elements']
    actor.prepared_spells = []
    actor.spell_slots = {'1st': 2, '2nd': 0, '3rd': 1}
    actor.class_resources = {'indomitable_remaining': indomitable}
    actor.concentration = concentration
    combat.grid_data = {key: {**cell, 'damage_dice': '4d10', 'damage_type': 'fire'}
                        for key, cell in combat.grid_data.items()}
    await db.commit()


async def public_prompt(client, url, headers, actor, trigger):
    response = await client.get(url, headers=headers)
    assert response.status_code == 200, response.text
    public = response.json()
    private_free(public)
    prompts = [value for value in public['turn_states'][actor.id].values()
               if isinstance(value, dict) and value.get('trigger') == trigger]
    assert len(prompts) == 1, public
    return prompts[0]


async def saved_state(db, session, actor, combat):
    for obj in (session, actor, combat):
        await db.refresh(obj)
    logs = list((await db.scalars(select(GameLog.id).where(GameLog.session_id == session.id)
                                 .order_by(GameLog.id))).all())
    return deepcopy((session.game_state, combat.entity_positions, combat.turn_states,
                     combat.round_number, combat.current_turn_index, actor.hp_current,
                     actor.spell_slots, actor.class_resources, actor.concentration,
                     actor.conditions, actor.condition_durations, logs))


def absorb_choice(actor, combat, prompt, *, kind='absorb_elements', level=3):
    return choice(actor, combat, prompt, kind, target_id=actor.id,
                  **({'spell_slot_level': level} if kind == 'absorb_elements' else {}))


async def exact_final_receipts(client, db, url, headers, session, actor, combat, commands):
    before = await saved_state(db, session, actor, combat)
    result = []
    for endpoint, body in commands:
        first = await client.post(url + endpoint, headers=headers, json=body)
        second = await client.post(url + endpoint, headers=headers, json=body)
        assert first.status_code == second.status_code == 200, (first.text, second.text)
        assert first.json() == second.json()
        private_free(first.json())
        assert not first.json().get('pending_save'), first.text
        assert not first.json().get('pending_movement'), first.text
        result.append(first.json())
    assert await saved_state(db, session, actor, combat) == before
    return result


async def test_move_original_indomitable_then_high_absorb_then_final_damage_concentration(
    client, db_session, hazard_battle, monkeypatch,
):
    session, actor, combat, headers, command = hazard_battle
    await configure(db_session, actor, combat, concentration='Bless')
    queues, calls = dice_plan(monkeypatch, d20=[1, 1, 1, 20], damage=[10] * 4)
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/move', headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    private_free(first.json())
    initial = await public_prompt(client, url, headers, actor, 'failed_saving_throw')
    assert initial['save_result']['ability'] == 'dex'
    await db_session.refresh(actor)
    assert actor.hp_current == 60
    original_choice = choice(actor, combat, initial)
    rerolled = await client.post(url + '/reaction', headers=headers, json=original_choice)
    assert rerolled.status_code == 200, rerolled.text
    pending = await public_prompt(client, url, headers, actor, 'hazard_absorb')
    assert pending['target_id'] == pending['reactor_character_id'] == actor.id
    assert [o['spell_slot_level'] for o in pending['options'] if o['type'] == 'absorb_elements'] == [1, 3]
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.hp_current == 60 and actor.class_resources['indomitable_remaining'] == 1
    assert combat.entity_positions[actor.id] == {'x': 2, 'y': 1}
    assert combat.turn_states[actor.id]['movement_used'] == 1
    before_calls = list(calls)
    replay = (await client.post(url + '/move', headers=headers, json=command)).json()
    assert replay['pending_movement'] and replay['reaction_prompt']['trigger'] == 'hazard_absorb'
    assert calls == before_calls
    payment = absorb_choice(actor, combat, pending)
    after = await client.post(url + '/reaction', headers=headers, json=payment)
    assert after.status_code == 200 and after.json()['pending_save'], after.text
    con = await public_prompt(client, url, headers, actor, 'failed_saving_throw')
    assert con['save_result']['ability'] == 'con' and con['save_result']['dc'] == 10
    await db_session.refresh(actor)
    assert actor.hp_current == 40 and actor.spell_slots == {'1st': 2, '2nd': 0, '3rd': 0}
    assert actor.class_resources['absorb_elements']['damage_dice'] == '3d6'
    final_choice = choice(actor, combat, con)
    completed = await client.post(url + '/reaction', headers=headers, json=final_choice)
    assert completed.status_code == 200 and not completed.json()['pending_movement'], completed.text
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.hp_current == 40 and actor.concentration == 'Bless'
    assert actor.class_resources['indomitable_remaining'] == 0
    assert combat.entity_positions[actor.id] == {'x': 3, 'y': 1}
    assert combat.turn_states[actor.id]['movement_used'] == 2
    assert all(not q for q in queues.values())
    receipts = await exact_final_receipts(client, db_session, url, headers, session, actor, combat,
        [('/move', command), ('/reaction', original_choice), ('/reaction', payment), ('/reaction', final_choice)])
    hazard = receipts[0]['hazard_results'][0]
    assert hazard['rolled_damage'] == 40 and hazard['final_damage'] == 20
    assert hazard['saving_throw']['d20'] == 1
    assert not hazard['concentration_check']['broke']


async def test_turn_start_saved_success_then_absorb_keeps_same_turn_and_original_receipt(
    client, db_session, turn_hazard_battle, monkeypatch,
):
    session, _, actor, combat, headers, url = turn_hazard_battle
    await configure(db_session, actor, combat)
    queues, _ = dice_plan(monkeypatch, d20=[20], damage=[10] * 4)
    command = turn_request(combat)
    first = await client.post(url + '/end-turn', headers=headers, json=command)
    assert first.status_code == 200 and first.json().get('reaction_prompt', {}).get('trigger') == 'hazard_absorb', first.text
    pending = await public_prompt(client, url, headers, actor, 'hazard_absorb')
    assert [o['spell_slot_level'] for o in pending['options'] if o['type'] == 'absorb_elements'] == [1, 3]
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.hp_current == 60 and combat.turn_order[combat.current_turn_index]['character_id'] == actor.id
    token = turn_token(combat)
    payment = absorb_choice(actor, combat, pending)
    final = await client.post(url + '/reaction', headers=headers, json=payment)
    assert final.status_code == 200 and not final.json().get('pending_save'), final.text
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert turn_token(combat) == token and actor.hp_current == 50
    assert actor.spell_slots == {'1st': 2, '2nd': 0, '3rd': 0}
    assert all(not q for q in queues.values())
    roots = await exact_final_receipts(client, db_session, url, headers, session, actor, combat,
                                      [('/end-turn', command), ('/reaction', payment)])
    assert roots[0]['turn_start_hazard']['rolled_damage'] == 40
    assert roots[0]['turn_start_hazard']['damage_after_save'] == 20
    assert roots[0]['turn_start_hazard']['final_damage'] == 10


async def test_declining_hazard_absorb_keeps_slots_and_resumes_original_move(
    client, db_session, hazard_battle, monkeypatch,
):
    session, actor, combat, headers, command = hazard_battle
    await configure(db_session, actor, combat, indomitable=0)
    queues, _ = dice_plan(monkeypatch, d20=[1], damage=[10] * 4)
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/move', headers=headers, json=command)
    assert first.status_code == 200 and first.json().get('reaction_prompt', {}).get('trigger') == 'hazard_absorb', first.text
    assert first.json()['pending_movement']
    pending = await public_prompt(client, url, headers, actor, 'hazard_absorb')
    await db_session.refresh(actor)
    assert actor.hp_current == 60
    answer = absorb_choice(actor, combat, pending, kind='decline')
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json().get('pending_movement'), done.text
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.hp_current == 20 and actor.spell_slots == {'1st': 2, '2nd': 0, '3rd': 1}
    assert not combat.turn_states[actor.id].get('reaction_used')
    assert combat.entity_positions[actor.id] == {'x': 3, 'y': 1}
    assert all(not q for q in queues.values())
    await exact_final_receipts(client, db_session, url, headers, session, actor, combat,
                               [('/move', command), ('/reaction', answer)])


async def test_immune_zero_hazard_never_opens_absorb_or_concentration(
    client, db_session, hazard_battle, monkeypatch,
):
    session, actor, combat, headers, command = hazard_battle
    await configure(db_session, actor, combat, concentration='Bless')
    actor.derived = {**actor.derived, 'immunities': ['fire']}
    await db_session.commit()
    queues, _ = dice_plan(monkeypatch, d20=[20], damage=[10] * 4)
    url = f'/game/combat/{session.id}'
    response = await client.post(url + '/move', headers=headers, json=command)
    assert response.status_code == 200 and not response.json().get('pending_movement'), response.text
    assert not response.json().get('pending_save')
    private_free(response.json())
    await db_session.refresh(actor)
    assert actor.hp_current == 60 and actor.concentration == 'Bless'
    assert actor.spell_slots == {'1st': 2, '2nd': 0, '3rd': 1}
    assert response.json()['hazard_results'][0]['final_damage'] == 0
    assert all(not q for q in queues.values())
    await exact_final_receipts(client, db_session, url, headers, session, actor, combat, [('/move', command)])


@pytest.mark.parametrize('change', ['slot', 'position'])
async def test_stale_hazard_absorb_choice_does_not_pay_or_move_again(
    client, db_session, hazard_battle, monkeypatch, change,
):
    session, actor, combat, headers, command = hazard_battle
    await configure(db_session, actor, combat, indomitable=0)
    queues, _ = dice_plan(monkeypatch, d20=[20], damage=[10] * 4)
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/move', headers=headers, json=command)
    assert first.status_code == 200 and first.json().get('reaction_prompt', {}).get('trigger') == 'hazard_absorb', first.text
    assert first.json()['pending_movement']
    pending = await public_prompt(client, url, headers, actor, 'hazard_absorb')
    answer = absorb_choice(actor, combat, pending)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    if change == 'slot':
        actor.spell_slots = {**actor.spell_slots, '3rd': 0}
    else:
        combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 4, 'y': 2}}
    await db_session.commit()
    before = await saved_state(db_session, session, actor, combat)
    if change == 'position':
        stale = await public_prompt(client, url, headers, actor, 'hazard_absorb')
        assert stale['pending_reaction_id'] == pending['pending_reaction_id']
        assert stale['options'] == [] and stale['available_reactions'] == []
        assert stale.get('context') or stale.get('spell_casting_block_reason'), stale
        assert await saved_state(db_session, session, actor, combat) == before
    rejected = await client.post(url + '/reaction', headers=headers, json=answer)
    assert rejected.status_code in {400, 409}, rejected.text
    assert await saved_state(db_session, session, actor, combat) == before
    assert actor.hp_current == 60 and not combat.turn_states[actor.id].get('reaction_used')
    assert all(not q for q in queues.values())
