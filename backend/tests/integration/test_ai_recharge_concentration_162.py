"""Actual shared Recharge damage finishes all HP before one saved CON choice."""
from collections import deque
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from models import Character
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_ai_recharge_absorb_162 import public_only, saved_state

pytestmark = pytest.mark.integration


async def test_recharge_absorb_then_concentration_preserves_shared_damage_and_all_receipts(
        client, db_session, spell_battle, monkeypatch):
    from services import ai_combat_agent, dnd_dice
    session, ward, combat, headers, _ = spell_battle
    ward.char_class, ward.subclass, ward.level = 'Fighter', 'Eldritch Knight', 13
    ward.ability_scores = {**ward.ability_scores, 'int': 16, 'dex': 10}
    ward.derived = {**calc_derived('Fighter', 13, ward.ability_scores, 'Eldritch Knight'), 'hp_max': 100}
    ward.hp_current = 100
    ward.known_spells = ward.prepared_spells = ['Absorb Elements']
    ward.cantrips, ward.equipment, ward.class_resources = [], {}, {'indomitable_remaining': 1}
    ward.spell_slots = {'1st': 2, '3rd': 1}
    ward.conditions, ward.condition_durations, ward.concentration = [], {}, 'Bless'
    peer = Character(id=str(uuid4()), session_id=session.id, user_id=ward.user_id,
        is_player=False, name='Second breath target', char_class='Fighter', race='Human', level=1,
        hp_current=100, ability_scores=deepcopy(ward.ability_scores),
        derived={'hp_max': 100, 'ac': 10, 'saving_throws': {'dex': 0}},
        known_spells=[], prepared_spells=[], spell_slots={}, equipment={},
        conditions=[], condition_durations={}, class_resources={})
    db_session.add(peer)
    set_character_control(session, peer, user_id=ward.user_id)
    ability = {'id': 'fire-breath-162', 'name': 'Authored Fire Breath', 'recharge': '5-6',
        'available': True, 'damage_dice': '2d6', 'damage_type': 'fire',
        'save': 'dex', 'save_dc': 12, 'half_on_save': True,
        'area': '15 ft cone', 'reach_or_range': '15 ft', 'aoe': True, 'max_targets': 2}
    enemy = {**session.game_state['enemies'][0], 'recharge_abilities': [ability],
        'known_spells': [], 'spell_slots': {}, 'conditions': [], 'class_resources': {}}
    session.game_state = {**session.game_state, 'enemies': [enemy], 'companion_ids': [peer.id]}
    combat.current_turn_index = 0
    combat.turn_order = [
        {'character_id': 'target', 'name': enemy['name'], 'is_enemy': True},
        {'character_id': ward.id, 'name': ward.name, 'is_player': True},
        {'character_id': peer.id, 'name': peer.name, 'is_player': False}]
    combat.entity_positions = {'target': {'x': 8, 'y': 5}, ward.id: {'x': 6, 'y': 5}, peer.id: {'x': 5, 'y': 5}}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'special', 'action_name': ability['name'],
        'target_id': ward.id, 'reason': 'isolated charged breath', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    queues, rolls = {20: deque([1, 20, 1, 20]), 6: deque([6, 6])}, []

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
    assert waiting.json().get('pending_defense'), waiting.text
    public_only(waiting.json())
    prompt = waiting.json()['reaction_prompt']
    await saved_state(db_session, session, ward, peer, combat)
    assert ward.hp_current == peer.hp_current == 100
    assert [v for sides, v in rolls if sides == 20] == [1, 20]
    absorb = {'character_id': ward.id, 'combat_id': combat.id,
        'reaction_type': 'absorb_elements', 'spell_slot_level': 3,
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': prompt['attacker_id']}
    con_wait = await client.post(url + '/reaction', headers=headers, json=absorb)
    assert con_wait.status_code == 200, con_wait.text
    assert con_wait.json().get('pending_concentration'), con_wait.text
    assert con_wait.json().get('pending_save'), con_wait.text
    public_only(con_wait.json())
    await saved_state(db_session, session, ward, peer, combat)
    assert ward.hp_current == peer.hp_current == 94
    assert ward.concentration == 'Bless' and combat.current_turn_index == 0
    assert ward.spell_slots == {'1st': 2, '3rd': 0}
    assert ward.class_resources['indomitable_remaining'] == 1
    assert [v for sides, v in rolls if sides == 20] == [1, 20, 1]
    public = await client.get(url, headers=headers)
    assert public.status_code == 200, public.text
    public_only(public.json())
    con_prompt = public.json()['turn_states'][ward.id]['pending_indomitable']
    con = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'indomitable',
           'pending_reaction_id': con_prompt['pending_reaction_id']}
    during = await saved_state(db_session, session, ward, peer, combat)
    for endpoint, command in [('/ai-turn', original), ('/reaction', absorb)]:
        replay = await client.post(url + endpoint, headers=headers, json=command)
        assert replay.status_code == 200, replay.text
        assert replay.json().get('pending_concentration'), replay.text
        public_only(replay.json())
    assert await saved_state(db_session, session, ward, peer, combat) == during
    done = await client.post(url + '/reaction', headers=headers, json=con)
    assert done.status_code == 200, done.text
    public_only(done.json())
    assert not done.json().get('pending_save') and not done.json().get('pending_concentration')
    await saved_state(db_session, session, ward, peer, combat)
    assert ward.hp_current == peer.hp_current == 94
    assert ward.concentration == 'Bless'
    assert ward.class_resources['indomitable_remaining'] == 0
    assert ward.spell_slots == {'1st': 2, '3rd': 0}
    assert combat.current_turn_index == 1 and combat.round_number == 1
    assert not any(queues.values()) and len(rolls) == 6
    assert [v for sides, v in rolls if sides == 20] == [1, 20, 1, 20]
    assert len([v for sides, v in rolls if sides == 6]) == 2
    terminal = await saved_state(db_session, session, ward, peer, combat)
    for endpoint, command in [('/ai-turn', original), ('/reaction', absorb), ('/reaction', con)]:
        one = await client.post(url + endpoint, headers=headers, json=command)
        two = await client.post(url + endpoint, headers=headers, json=command)
        assert one.status_code == two.status_code == 200, (one.text, two.text)
        assert one.json() == two.json()
        public_only(one.json())
        assert not one.json().get('pending_save') and not one.json().get('pending_concentration')
        assert not one.json().get('pending_defense') and not one.json().get('reaction_prompt')
    assert await saved_state(db_session, session, ward, peer, combat) == terminal
    assert len(rolls) == 6 and decision.await_count == 1
