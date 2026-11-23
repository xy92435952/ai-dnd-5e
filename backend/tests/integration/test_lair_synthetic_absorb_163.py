"""A saved environmental lair source is not a fabricated attacking creature."""
from collections import deque
from copy import deepcopy

import pytest
from sqlalchemy import select

from models import GameLog
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def test_environmental_lair_absorb_keeps_original_source_round_and_receipt(
        client, db_session, spell_battle, monkeypatch):
    from services import dnd_dice

    session, ward, combat, headers, _ = spell_battle
    ward.char_class, ward.subclass, ward.level = 'Wizard', None, 5
    ward.ability_scores = {**ward.ability_scores, 'dex': 10, 'int': 16}
    ward.derived = {**calc_derived('Wizard', 5, ward.ability_scores), 'hp_max': 100}
    ward.hp_current = 100
    ward.known_spells = ward.prepared_spells = ['Absorb Elements']
    ward.cantrips, ward.equipment, ward.class_resources = [], {}, {}
    ward.conditions, ward.condition_durations, ward.concentration = [], {}, None
    ward.spell_slots = {'1st': 2, '3rd': 1}
    source_id = 'authored-storm-cavern'
    action = {'id': 'cavern-pulse', 'name': 'Cavern lightning', 'damage_dice': '2d6',
        'damage_type': 'lightning', 'save': 'dex', 'save_dc': 12, 'half_on_save': True,
        'target_ids': [ward.id], 'target_names': [ward.name]}
    enemy = {**session.game_state['enemies'][0], 'known_spells': [], 'spell_slots': {},
        'conditions': [], 'class_resources': {}, 'identified': True}
    session.game_state = {**session.game_state, 'enemies': [enemy],
        'lair_id': source_id, 'lair_name': 'Storm cavern', 'lair_actions': [action]}
    combat.turn_order = [
        {'character_id': 'target', 'name': enemy['name'], 'initiative': 12, 'is_enemy': True},
        {'character_id': ward.id, 'name': ward.name, 'initiative': 10, 'is_player': True}]
    combat.current_turn_index = 1
    combat.entity_positions = {'target': {'x': 8, 'y': 5}, ward.id: {'x': 6, 'y': 5}}
    await db_session.commit()
    queues, rolls = {20: deque([1]), 6: deque([6, 6])}, []

    def original_die(low, high):
        assert low == 1 and queues.get(high), ('unexpected die', low, high, rolls)
        value = queues[high].popleft()
        rolls.append((high, value))
        return value

    monkeypatch.setattr(dnd_dice.random, 'randint', original_die)
    url = f'/game/combat/{session.id}'
    ended = await client.post(url + '/end-turn', headers=headers,
        json={'combat_id': combat.id, 'expected_turn_token': turn_token(combat),
            'request_id': 'b-synthetic-lair-end'})
    assert ended.status_code == 200, ended.text
    window = ended.json()['lair_action_prompt']
    assert window['source_id'] == source_id and not rolls
    await db_session.refresh(combat)
    original_turn = (combat.round_number, combat.current_turn_index)
    command = {'combat_id': combat.id, 'window_id': window['window_id'],
        'source_id': source_id, 'action_id': action['id'], 'target_ids': [ward.id]}
    waiting = await client.post(url + '/lair-action', headers=headers, json=command)
    assert waiting.status_code == 200, waiting.text
    await db_session.refresh(ward)
    assert ward.hp_current == 100 and waiting.json().get('pending_defense'), waiting.text
    public = (await client.get(url, headers=headers)).json()
    pending = public['turn_states'][ward.id]['pending_attack_reaction']
    assert pending['attacker_id'] == source_id and pending['is_attack'] is False
    assert {option['type'] for option in pending['options']} == {'absorb_elements'}
    assert sorted(rolls) == [(6, 6), (6, 6), (20, 1)]
    logs = list((await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all())
    assert not [row for row in logs if (row.dice_result or {}).get('type') == 'lair_action']
    replay = await client.post(url + '/lair-action', headers=headers, json=command)
    assert replay.status_code == 200 and replay.json() == waiting.json(), replay.text
    request = {'combat_id': combat.id, 'character_id': ward.id, 'reaction_type': 'absorb_elements',
        'spell_slot_level': 3, 'target_id': source_id, 'pending_reaction_id': pending['pending_reaction_id']}
    done = await client.post(url + '/reaction', headers=headers, json=request)
    assert done.status_code == 200, done.text
    assert not done.json().get('pending_defense') and not done.json().get('pending_save')
    for row in (session, ward, combat):
        await db_session.refresh(row)
    assert ward.hp_current == 94 and ward.spell_slots == {'1st': 2, '3rd': 0}
    assert ward.class_resources['absorb_elements']['damage_dice'] == '3d6'
    assert session.game_state['lair_action_used_round'] == original_turn[0]
    assert (combat.round_number, combat.current_turn_index) == original_turn
    assert source_id not in combat.entity_positions
    assert source_id not in [row['character_id'] for row in combat.turn_order]
    assert source_id not in [row['id'] for row in session.game_state['enemies']]
    assert not session.game_state.get('active_lair_action_prompt')
    logs = list((await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all())
    action_logs = [row for row in logs if (row.dice_result or {}).get('type') == 'lair_action']
    assert len(action_logs) == 1
    assert action_logs[0].dice_result['source_id'] == source_id
    before = deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        ward.hp_current, ward.spell_slots, ward.class_resources, sorted(row.id for row in logs)))
    repeated = await client.post(url + '/reaction', headers=headers, json=request)
    assert repeated.status_code == 200 and repeated.json() == done.json(), repeated.text
    terminal = await client.post(url + '/lair-action', headers=headers, json=command)
    assert terminal.status_code == 200 and terminal.json()['source_id'] == source_id, terminal.text
    assert not terminal.json().get('pending_defense')
    for row in (session, ward, combat):
        await db_session.refresh(row)
    logs = list((await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all())
    assert (session.game_state, session.combat_revision, combat.turn_states,
        ward.hp_current, ward.spell_slots, ward.class_resources, sorted(row.id for row in logs)) == before
    assert not any(queues.values()) and sorted(rolls) == [(6, 6), (6, 6), (20, 1)]
