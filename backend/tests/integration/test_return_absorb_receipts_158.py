"""A saved return injury crosses two saves and Ready without stale parent waits."""
from collections import deque
from copy import deepcopy

import pytest
from sqlalchemy import select

from models import GameLog
from services.combat_banishment_service import LEDGER_KEY
from services.combat_banishment_return_hazard_service import begin_return_hazards
from services.dnd_rules import calc_derived
from tests.integration.test_banishment_return_commands import setup
from tests.integration.test_turn_start_indomitable_hazards import (
    turn_hazard_battle, hazard_battle, add_passenger, choice,  # noqa: F401
)

pytestmark = pytest.mark.integration


def public_only(value):
    if isinstance(value, dict):
        assert not {'hazard_absorb', 'continuation', 'return_event_id', 'hazard_receipts',
                    'completed_hazard', '_banishment_return_command'}.intersection(value)
        for item in value.values():
            public_only(item)
    elif isinstance(value, list):
        for item in value:
            public_only(item)


async def mechanics(db, session, combat, hero, ward):
    for obj in (session, combat, hero, ward):
        await db.refresh(obj)
    logs = list((await db.scalars(select(GameLog.id).where(GameLog.session_id == session.id)
                                 .order_by(GameLog.id))).all())
    return deepcopy((combat.turn_states, combat.grid_data, combat.entity_positions,
        hero.hp_current, hero.concentration, ward.hp_current, ward.spell_slots,
        ward.class_resources, ward.concentration, ward.conditions, ward.condition_durations, logs))


async def test_return_dex_absorb_concentration_and_ready_refresh_all_earlier_receipts(
        client, db_session, turn_hazard_battle, monkeypatch):
    session, hero, ward, combat, _, _ = turn_hazard_battle
    ward.subclass = 'Eldritch Knight'
    ward.derived = calc_derived('Fighter', 13, ward.ability_scores, 'Eldritch Knight')
    ward.known_spells, ward.prepared_spells, ward.equipment = ['Absorb Elements'], [], {}
    ward.spell_slots, ward.concentration = {'1st': 2, '3rd': 1}, 'Bless'
    combat.grid_data = {key: {**cell, 'damage_dice': '4d10'} for key, cell in combat.grid_data.items()}
    url, headers, endpoint, parent = await setup(db_session, turn_hazard_battle, 'concentration', 'chain')
    queues = {'d20': deque([1, 1, 20]), 'damage': deque([10, 10, 10, 10])}
    calls = []
    def roll(low, high):
        kind = 'd20' if high == 20 else 'damage'
        assert queues[kind], f'Unexpected die {high} after {calls}'
        value = queues[kind].popleft()
        assert low <= value <= high
        calls.append((high, value))
        return value
    monkeypatch.setattr('services.dnd_dice.random.randint', roll)
    first = await client.post(url + endpoint, headers=headers, json=parent)
    assert first.status_code == 200, first.text
    assert first.json()['reaction_prompt']['trigger'] == 'failed_saving_throw'
    dex = choice(ward, combat, first.json()['reaction_prompt'], 'decline')
    waiting = await client.post(url + '/reaction', headers=headers, json=dex)
    assert waiting.status_code == 200, waiting.text
    prompt = waiting.json()['reaction_prompt']
    assert prompt['trigger'] == 'hazard_absorb'
    assert waiting.json()['pending_damage'] and not waiting.json()['pending_save']
    before = await mechanics(db_session, session, combat, hero, ward)
    assert ward.hp_current == 60 and ward.concentration == 'Bless' and hero.concentration is None
    for path, request in [(endpoint, parent), ('/reaction', dex)]:
        replay = await client.post(url + path, headers=headers, json=request)
        assert replay.status_code == 200, replay.text
        value = replay.json()
        assert value['reaction_prompt']['pending_reaction_id'] == prompt['pending_reaction_id']
        assert value['pending_damage'] and value['pending_defense'] and not value['pending_save']
    # Exercise the real saved event re-fetch independently of receipt caching.
    pending = combat.turn_states[ward.id]['pending_attack_reaction']['hazard_absorb']['continuation']
    saved_again = await begin_return_hazards(db_session, session=session, combat=combat,
        owner_id=hero.id, after=pending['after'])
    assert saved_again['pending_reaction_id'] == prompt['pending_reaction_id']
    public_only(saved_again)
    assert await mechanics(db_session, session, combat, hero, ward) == before
    get = await client.get(url, headers=headers)
    assert get.status_code == 200, get.text
    public_only(get.json())
    original_event = combat.grid_data[LEDGER_KEY]['casts']['command-return']['targets'][ward.id]['return_event']['id']
    assert original_event not in get.text
    absorb = choice(ward, combat, prompt, 'absorb_elements', target_id=ward.id, spell_slot_level=3)
    injury = await client.post(url + '/reaction', headers=headers, json=absorb)
    assert injury.status_code == 200, injury.text
    assert injury.json()['pending_save'] and not injury.json()['pending_damage']
    assert injury.json()['reaction_prompt']['trigger'] == 'failed_saving_throw'
    await db_session.refresh(ward)
    assert ward.hp_current == 40 and ward.concentration == 'Bless'
    assert ward.spell_slots == {'1st': 2, '3rd': 0}
    con = choice(ward, combat, injury.json()['reaction_prompt'], 'indomitable')
    followup = await client.post(url + '/reaction', headers=headers, json=con)
    assert followup.status_code == 200, followup.text
    ready_prompt = followup.json()['reaction_prompt']
    assert ready_prompt['trigger'] == 'readied_attack' and ready_prompt['reactor_character_id'] == hero.id
    assert not followup.json()['pending_damage'] and not followup.json()['pending_save']
    assert '等待专注' not in followup.json()['narration']
    ready = choice(hero, combat, ready_prompt, 'decline')
    done = await client.post(url + '/reaction', headers=headers, json=ready)
    assert done.status_code == 200 and done.json()['reaction_prompt'] is None, done.text
    public_only(done.json())
    terminal = await mechanics(db_session, session, combat, hero, ward)
    assert ward.hp_current == 40 and ward.concentration == 'Bless'
    assert ward.class_resources['indomitable_remaining'] == 1
    assert combat.turn_states[ward.id]['reaction_used']
    assert not combat.turn_states[hero.id].get('reaction_used')
    event = combat.grid_data[LEDGER_KEY]['casts']['command-return']['targets'][ward.id]['return_event']
    assert event['id'] == original_event and event['status'] == 'complete' and 'hazard_wait' not in event
    assert event['hazard_result']['rolled_damage'] == 40 and event['hazard_result']['final_damage'] == 20
    for path, request in [(endpoint, parent), *[('/reaction', r) for r in (dex, absorb, con, ready)]]:
        replay = await client.post(url + path, headers=headers, json=request)
        assert replay.status_code == 200, replay.text
        value = replay.json()
        assert value['reaction_prompt'] is None and not value.get('pending_damage')
        assert not value.get('pending_defense') and not value.get('pending_save')
        public_only(value)
        assert original_event not in replay.text
        hazard = value['banishment_return']['hazards'][0]
        assert hazard['hp_after'] == 40 and hazard['absorb_elements']['slot_level'] == 3
        assert hazard['absorb_elements']['damage_dice'] == '3d6'
        assert (await client.post(url + path, headers=headers, json=request)).json() == value
    assert await mechanics(db_session, session, combat, hero, ward) == terminal
    logs = list((await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all())
    hazards = [log for log in logs if (log.dice_result or {}).get('hazard', {}).get('trigger') == 'banishment_return']
    assert len(hazards) == 1 and hazards[0].dice_result['hazard']['absorb_elements']['slot_used'] == '3rd'
    assert len(calls) == 7 and not queues['d20'] and not queues['damage']
