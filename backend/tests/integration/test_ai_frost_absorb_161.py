"""Native enemy Ray of Frost damage defense, saved fact and original clock."""
from collections import deque
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import GameLog
from services.combat_death_save_service import turn_token
from services.combat_turn_limits_service import calculate_entity_turn_limits
from services.dnd_rules import calc_derived
from services.ray_of_frost_service import sources
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401

pytestmark = pytest.mark.integration


def public_only(value):
    if isinstance(value, dict):
        assert not {
            'ai_spell_continuation', 'hit_resolution', 'cast_state', 'pending_snapshot',
            'single_attack', 'single_damage', 'single_cast_snapshot', 'parent_pending',
            'ray_frost_clock', 'condition_sources', 'pending_defense_cast',
            'ray_of_frost_damage_snapshot', 'ai_counter_complete',
        }.intersection(value), value
        for child in value.values():
            public_only(child)
    elif isinstance(value, list):
        for child in value:
            public_only(child)


async def saved_state(db, session, ward, combat):
    for row in (session, ward, combat):
        await db.refresh(row)
    logs = list((await db.scalars(select(GameLog.id).where(GameLog.session_id == session.id))).all())
    return deepcopy((session.game_state, session.combat_revision, combat.turn_states,
                     combat.entity_positions, combat.current_turn_index, combat.round_number,
                     ward.hp_current, ward.spell_slots, ward.class_resources,
                     ward.conditions, ward.condition_durations, sorted(logs)))


@pytest.mark.parametrize('defense,damage', [('decline', 6), ('absorb_elements', 3)])
async def test_enemy_frost_before_hp_third_slot_replay_and_original_caster_clock(
        client, db_session, spell_battle, monkeypatch, defense, damage):
    from services import ai_combat_agent, dnd_dice
    session, ward, combat, headers, _ = spell_battle
    ward.char_class, ward.subclass, ward.level = 'Wizard', None, 5
    ward.ability_scores = {**ward.ability_scores, 'int': 16}
    ward.derived = {**calc_derived('Wizard', 5, ward.ability_scores), 'hp_max': 100}
    ward.hp_current = 100
    ward.known_spells = ward.prepared_spells = ['Absorb Elements']
    ward.cantrips, ward.equipment, ward.class_resources = [], {}, {}
    ward.spell_slots = {'1st': 2, '3rd': 1}
    ward.conditions, ward.condition_durations, ward.concentration = [], {}, None
    enemy = {**session.game_state['enemies'][0], 'level': 5, 'char_class': 'Wizard',
        'known_spells': ['霜能射线'], 'spell_slots': {}, 'conditions': [],
        'condition_durations': {}, 'equipment': {},
        'derived': {'hp_max': 100, 'ac': 10, 'spell_attack_bonus': 6, 'spell_save_dc': 14}}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.current_turn_index = 1
    combat.entity_positions = {ward.id: {'x': 5, 'y': 5}, 'target': {'x': 8, 'y': 5}}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '霜能射线',
        'target_id': ward.id, 'reason': 'isolated native Frost defense', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    queues, rolls = {20: deque([15]), 8: deque([3, 3])}, []

    def original_die(low, high):
        assert low == 1 and queues.get(high), ('unexpected die', low, high, rolls)
        value = queues[high].popleft()
        rolls.append((high, value))
        return value

    monkeypatch.setattr(dnd_dice.random, 'randint', original_die)
    url = f'/game/combat/{session.id}'
    original = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    waiting = await client.post(url + '/ai-turn', headers=headers, json=original)
    assert waiting.status_code == 200, waiting.text
    await db_session.refresh(ward)
    assert ward.hp_current == 100 and waiting.json().get('pending_defense'), (
        'A confirmed cold hit must offer Absorb before changing HP', ward.hp_current, waiting.json())
    public_only(waiting.json())
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200, snapshot.text
    public_only(snapshot.json())
    prompt = snapshot.json()['turn_states'][ward.id]['pending_attack_reaction']
    assert prompt['resolution_stage'] == 'before_damage'
    assert sorted(option['spell_slot_level'] for option in prompt['options']
                  if option['type'] == 'absorb_elements') == [1, 3]
    await db_session.refresh(combat)
    assert combat.current_turn_index == 1
    assert ward.spell_slots == {'1st': 2, '3rd': 1}
    assert sorted(rolls) == [(8, 3), (8, 3), (20, 15)]
    before = await saved_state(db_session, session, ward, combat)
    repeat = await client.post(url + '/ai-turn', headers=headers, json=original)
    assert repeat.status_code == 200 and repeat.json() == waiting.json(), repeat.text
    assert await saved_state(db_session, session, ward, combat) == before
    request = {'character_id': ward.id, 'combat_id': combat.id,
        'reaction_type': defense, 'pending_reaction_id': prompt['pending_reaction_id'],
        'target_id': prompt['attacker_id']}
    if defense == 'absorb_elements':
        request['spell_slot_level'] = 3
    done = await client.post(url + '/reaction', headers=headers, json=request)
    assert done.status_code == 200, done.text
    public_only(done.json())
    assert not done.json().get('pending_defense') and not done.json().get('pending_save')
    await saved_state(db_session, session, ward, combat)
    assert ward.hp_current == 100 - damage
    assert ward.spell_slots == {'1st': 2, '3rd': int(defense == 'decline')}
    # Completing the enemy turn starts this defender's R2 turn, which restores
    # its reaction. The consumed third-level slot and saved rider remain proof
    # of this one payment; do not confuse start-of-turn reset with no payment.
    assert not combat.turn_states[ward.id]['reaction_used']
    assert ('absorb_elements' in ward.class_resources) == (defense == 'absorb_elements')
    if defense == 'absorb_elements':
        assert ward.class_resources['absorb_elements']['damage_dice'] == '3d6'
        assert ward.class_resources['absorb_elements']['damage_type'] == 'cold'
    assert len(sources(ward)) == 1 and sources(ward)[0]['caster_id'] == 'target'
    source_id = sources(ward)[0]['condition_instance_id']
    assert combat.current_turn_index == 0 and combat.round_number == 2
    assert (await calculate_entity_turn_limits(db_session, session, ward.id))[1] == 4
    terminal_before = await saved_state(db_session, session, ward, combat)
    for _ in range(2):
        child = await client.post(url + '/reaction', headers=headers, json=request)
        assert child.status_code == 200 and child.json() == done.json(), child.text
    parents = [await client.post(url + '/ai-turn', headers=headers, json=original) for _ in range(2)]
    assert all(reply.status_code == 200 for reply in parents), [reply.text for reply in parents]
    assert parents[0].json() == parents[1].json()
    assert parents[0].json()['damage'] == damage
    assert not parents[0].json().get('pending_defense')
    for reply in (*parents, child):
        public_only(reply.json())
        assert source_id not in reply.text
    assert await saved_state(db_session, session, ward, combat) == terminal_before
    ended = await client.post(url + '/end-turn', headers=headers, json={
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
    assert ended.status_code == 200, ended.text
    await saved_state(db_session, session, ward, combat)
    assert combat.current_turn_index == 1 and combat.round_number == 2
    assert not sources(ward)
    assert (await calculate_entity_turn_limits(db_session, session, ward.id))[1] == 6
    assert not any(queues.values()) and len(rolls) == 3 and decision.await_count == 1
