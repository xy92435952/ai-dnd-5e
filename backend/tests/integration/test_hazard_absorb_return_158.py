"""Real charge and returning actors retain elemental contact, payment and parents."""
from copy import deepcopy

import pytest

from services.combat_banishment_service import LEDGER_KEY
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_arcane_charge_indomitable import charge_battle  # noqa: F401
from tests.integration.test_banishment_return_moves import incoming_battle, setup as setup_move_return  # noqa: F401
from tests.integration.test_indomitable_hazards import hazard_battle, add_passenger, choice  # noqa: F401
from tests.integration.test_turn_start_indomitable_hazards import turn_hazard_battle  # noqa: F401
from tests.integration.test_banishment_return_commands import setup as setup_command_return
from tests.integration.test_banishment_return_hazards import stage as stage_turn_return
from tests.integration.test_hazard_absorb_native_156 import (
    dice_plan, private_free, public_prompt, saved_state, absorb_choice,
)

pytestmark = pytest.mark.integration


async def allow_absorb(db, actor, *, indomitable=0, concentration=None):
    actor.char_class, actor.subclass = 'Fighter', 'Eldritch Knight'
    actor.level = max(13, actor.level)
    actor.derived = calc_derived('Fighter', actor.level, actor.ability_scores, actor.subclass)
    actor.equipment = {}
    actor.known_spells, actor.prepared_spells = ['Absorb Elements'], []
    actor.spell_slots = {'1st': 2, '3rd': 1}
    actor.class_resources = {**(actor.class_resources or {}), 'indomitable_remaining': indomitable}
    actor.concentration = concentration
    await db.commit()


def safe(value):
    private_free(value)
    if isinstance(value, dict):
        assert not {'return_event_id', 'return_cast_id', 'hazard_absorption_choice',
                    '_banishment_return_command', 'movement_depth'}.intersection(value)
        for child in value.values():
            safe(child)
    elif isinstance(value, list):
        for child in value:
            safe(child)


async def snapshot(db, session, actor, combat):
    base = await saved_state(db, session, actor, combat)
    return base, deepcopy(combat.grid_data)


async def window(client, url, headers, actor):
    prompt = await public_prompt(client, url, headers, actor, 'hazard_absorb')
    safe(prompt)
    assert prompt['target_id'] == prompt['reactor_character_id'] == actor.id
    assert [row['spell_slot_level'] for row in prompt['options']
            if row['type'] == 'absorb_elements'] == [1, 3]
    assert prompt['resolution_stage'] == 'before_damage'
    return prompt


async def settled_replays(client, db, session, actor, combat, url, headers, commands):
    before = await snapshot(db, session, actor, combat)
    for endpoint, command in commands:
        one = await client.post(url + endpoint, headers=headers, json=command)
        two = await client.post(url + endpoint, headers=headers, json=command)
        assert one.status_code == two.status_code == 200, (one.text, two.text)
        assert one.json() == two.json()
        safe(one.json())
        assert not any(one.json().get(key) for key in (
            'pending_save', 'pending_movement', 'pending_defense', 'pending_concentration'))
        assert one.json().get('reaction_prompt') is None
    assert await snapshot(db, session, actor, combat) == before


async def test_arcane_charge_original_surge_and_destination_save_absorb_once(
    client, db_session, charge_battle, monkeypatch,
):
    session, actor, combat, headers, url, command = charge_battle
    await allow_absorb(db_session, actor, indomitable=2)
    before = deepcopy(combat.turn_states[actor.id])
    queues, calls = dice_plan(monkeypatch, d20=[1, 1], damage=[6])
    first = await client.post(url + '/class-feature', headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    safe(first.json())
    dex = await public_prompt(client, url, headers, actor, 'failed_saving_throw')
    assert dex['save_result']['ability'] == 'dex'
    reroll = choice(actor, combat, dex, 'indomitable')
    chosen = await client.post(url + '/reaction', headers=headers, json=reroll)
    assert chosen.status_code == 200, chosen.text
    prompt = await window(client, url, headers, actor)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.hp_current == 60 and actor.class_resources['indomitable_remaining'] == 1
    assert actor.class_resources['action_surge_remaining'] == 0
    assert combat.entity_positions[actor.id] == {'x': 8, 'y': 5}
    assert combat.turn_states[actor.id]['arcane_charge_used']
    assert combat.turn_states[actor.id]['movement_used'] == before['movement_used'] == 3
    assert 'grappled' not in actor.conditions
    absorb = absorb_choice(actor, combat, prompt)
    done = await client.post(url + '/reaction', headers=headers, json=absorb)
    assert done.status_code == 200, done.text
    safe(done.json())
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.hp_current == 57 and actor.spell_slots == {'1st': 2, '3rd': 0}
    assert actor.class_resources['action_surge_remaining'] == 0
    state = combat.turn_states[actor.id]
    assert state['reaction_used'] and state['arcane_charge_used']
    for key in ('movement_used', 'bonus_action_used', 'additional_actions_remaining', 'attacks_made'):
        assert state[key] == before[key]
    assert not any(queues.values()) and len(calls) == 3
    await settled_replays(client, db_session, session, actor, combat, url, headers,
        [('/class-feature', command), ('/reaction', reroll), ('/reaction', absorb)])
    assert len(calls) == 3


async def test_end_concentration_other_actor_returns_absorbs_then_concentrates_with_forgery_rejected(
    client, db_session, turn_hazard_battle, monkeypatch,
):
    session, caster, ward, combat, headers, url = turn_hazard_battle
    await allow_absorb(db_session, ward, concentration='Bless')
    url, headers, endpoint, command = await setup_command_return(
        db_session, turn_hazard_battle, 'concentration')
    original_token = turn_token(combat)
    queues, calls = dice_plan(monkeypatch, d20=[1, 20], damage=[6])
    first = await client.post(url + endpoint, headers=headers, json=command)
    assert first.status_code == 200, first.text
    safe(first.json())
    prompt = await window(client, url, headers, ward)
    await db_session.refresh(ward)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.concentration is None and ward.hp_current == 60
    assert combat.turn_order[combat.current_turn_index]['character_id'] == caster.id != ward.id
    assert combat.entity_positions[ward.id] == {'x': 1, 'y': 2}
    record = combat.grid_data[LEDGER_KEY]['casts']['command-return']['targets'][ward.id]['return_event']
    original_event = deepcopy(record)
    assert record['hazard_wait'] == prompt['pending_reaction_id']
    assert record['id'] not in first.text
    absorb = absorb_choice(ward, combat, prompt)
    before = await snapshot(db_session, session, ward, combat)
    forged = await client.post(url + '/reaction', headers=headers,
        json={**absorb, 'target_id': caster.id})
    assert forged.status_code == 409, forged.text
    assert await snapshot(db_session, session, ward, combat) == before
    done = await client.post(url + '/reaction', headers=headers, json=absorb)
    assert done.status_code == 200, done.text
    safe(done.json())
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == 57 and ward.concentration == 'Bless'
    assert ward.spell_slots == {'1st': 2, '3rd': 0} and combat.turn_states[ward.id]['reaction_used']
    assert turn_token(combat) == original_token
    event = combat.grid_data[LEDGER_KEY]['casts']['command-return']['targets'][ward.id]['return_event']
    assert event['id'] == original_event['id'] and event['status'] == 'complete'
    assert 'hazard_wait' not in event
    assert event['hazard_result']['rolled_damage'] == 6 and event['hazard_result']['final_damage'] == 3
    assert not any(queues.values()) and len(calls) == 3
    await settled_replays(client, db_session, session, ward, combat, url, headers,
        [(endpoint, command), ('/reaction', absorb)])
    assert len(calls) == 3


async def test_turn_start_return_noncurrent_actor_absorbs_and_finishes_original_advance(
    client, db_session, turn_hazard_battle, monkeypatch,
):
    session, caster, ward, combat, headers, url = turn_hazard_battle
    await allow_absorb(db_session, ward)
    url, headers, command = await stage_turn_return(db_session, turn_hazard_battle, current=False)
    queues, calls = dice_plan(monkeypatch, d20=[1], damage=[6])
    first = await client.post(url + '/end-turn', headers=headers, json=command)
    assert first.status_code == 200, first.text
    safe(first.json())
    prompt = await window(client, url, headers, ward)
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    token = turn_token(combat)
    assert ward.hp_current == 60 and combat.entity_positions[ward.id] == {'x': 1, 'y': 2}
    assert combat.turn_order[combat.current_turn_index]['character_id'] == 'enemy'
    event = combat.grid_data[LEDGER_KEY]['casts']['return-hazard']['targets'][ward.id]['return_event']
    original_event_id = event['id']
    assert original_event_id not in first.text
    assert event['hazard_wait'] == prompt['pending_reaction_id']
    absorb = absorb_choice(ward, combat, prompt)
    done = await client.post(url + '/reaction', headers=headers, json=absorb)
    assert done.status_code == 200, done.text
    safe(done.json())
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == 57 and ward.spell_slots == {'1st': 2, '3rd': 0}
    assert combat.turn_states[ward.id]['reaction_used'] and turn_token(combat) == token
    event = combat.grid_data[LEDGER_KEY]['casts']['return-hazard']['targets'][ward.id]['return_event']
    assert event['id'] == original_event_id and event['status'] == 'complete'
    assert event['hazard_result']['rolled_damage'] == 6 and event['hazard_result']['final_damage'] == 3
    assert not any(queues.values()) and len(calls) == 2
    await settled_replays(client, db_session, session, ward, combat, url, headers,
        [('/end-turn', command), ('/reaction', absorb)])
    assert len(calls) == 2


async def test_move_after_return_absorb_keeps_original_receipt_shape(client, db_session, incoming_battle, monkeypatch):
    session, mover, combat, headers, _ = incoming_battle
    url, command, ward = await setup_move_return(db_session, incoming_battle)
    await allow_absorb(db_session, ward)
    queues, calls = dice_plan(monkeypatch, d20=[15, 1, 1], damage=[6, 5])
    first = await client.post(url + '/move', headers=headers, json=command)
    assert first.status_code == 200, first.text
    waiting = first.json()
    assert waiting['pending_movement'] and waiting['pending_damage'] and waiting['pending_defense']
    prompt = await window(client, url, headers, ward)
    assert (await client.post(url + '/move', headers=headers, json=command)).json() == waiting
    absorb = absorb_choice(ward, combat, prompt)
    injury = await client.post(url + '/reaction', headers=headers, json=absorb)
    assert injury.status_code == 200, injury.text
    assert not injury.json()['pending_damage'] and not injury.json()['pending_defense']
    moved = injury.json()['movement_result']
    assert (moved['x'], moved['y'], moved['movement_used']) == (8, 5, 2)
    assert (await client.post(url + '/move', headers=headers, json=command)).json() == moved
    await db_session.refresh(mover)
    await db_session.refresh(ward)
    assert (mover.hp_current, ward.hp_current) == (24, 58)
    assert ward.spell_slots == {'1st': 2, '3rd': 0}
    await settled_replays(client, db_session, session, ward, combat, url, headers,
        [('/move', command), ('/reaction', absorb)])
    assert not any(queues.values()) and len(calls) == 5
