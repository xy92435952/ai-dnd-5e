"""A genuine charged AI breath pauses before an eligible target loses HP."""
from collections import deque
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import Character, GameLog
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401

pytestmark = pytest.mark.integration


def public_only(value):
    if isinstance(value, dict):
        assert not {
            'ai_spell_continuation', 'hit_resolution', 'cast_state', 'pending_snapshot',
            'ai_recharge_continuation', 'recharge_sequence', 'recharge_snapshot',
            'recharge_damage_snapshot', 'recharge_cast_state', 'parent_pending',
            'recharge_absorb', 'pending_recharge_damage',
            'ai_counter_complete', 'pending_defense_cast', 'condition_sources',
        }.intersection(value), value
        for child in value.values():
            public_only(child)
    elif isinstance(value, list):
        for child in value:
            public_only(child)


async def saved_state(db, session, ward, peer, combat):
    for row in (session, ward, peer, combat):
        await db.refresh(row)
    logs = list((await db.scalars(select(GameLog.id).where(GameLog.session_id == session.id))).all())
    return deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        combat.entity_positions, combat.current_turn_index, combat.round_number,
        ward.hp_current, ward.spell_slots, ward.class_resources,
        peer.hp_current, peer.spell_slots, peer.class_resources, sorted(logs)))


@pytest.mark.parametrize('defense,ward_damage', [
    ('decline', 12), ('absorb_elements', 6), ('counter_counter', 6)])
async def test_charged_fire_breath_shared_roll_absorb_before_hp_and_exact_receipts(
        client, db_session, spell_battle, monkeypatch, defense, ward_damage):
    from services import ai_combat_agent, dnd_dice
    session, ward, combat, headers, _ = spell_battle
    ward.char_class, ward.subclass, ward.level = 'Wizard', None, 5
    ward.ability_scores = {**ward.ability_scores, 'int': 16, 'dex': 10}
    ward.derived = {**calc_derived('Wizard', 5, ward.ability_scores), 'hp_max': 100}
    ward.hp_current = 100
    ward.known_spells = ward.prepared_spells = ['Absorb Elements']
    ward.cantrips, ward.equipment, ward.class_resources = [], {}, {}
    ward.spell_slots = {'1st': 2, '3rd': 1}
    ward.conditions, ward.condition_durations, ward.concentration = [], {}, None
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
    if defense == 'counter_counter':
        enemy.update(char_class='Wizard', level=5, known_spells=['Counterspell'],
            prepared_spells=['Counterspell'], spell_slots={'3rd': 1})
        peer.char_class, peer.level = 'Wizard', 5
        peer.derived = {**calc_derived('Wizard', 5, peer.ability_scores), 'hp_max': 100}
        peer.known_spells = peer.prepared_spells = ['Counterspell']
        peer.spell_slots = {'3rd': 1}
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
    queues, rolls = {20: deque([1, 20]), 6: deque([6, 6])}, []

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
        'Original fire breath must pause before eligible ward HP changes', ward.hp_current, waiting.json())
    public_only(waiting.json())
    public = await client.get(url, headers=headers)
    assert public.status_code == 200, public.text
    public_only(public.json())
    prompt = public.json()['turn_states'][ward.id]['pending_attack_reaction']
    assert prompt['resolution_stage'] == 'before_damage'
    assert sorted(option['spell_slot_level'] for option in prompt['options']
                  if option['type'] == 'absorb_elements') == [1, 3]
    await saved_state(db_session, session, ward, peer, combat)
    assert peer.hp_current == 100, 'All original defenses precede any target HP application'
    assert sorted(rolls) == [(6, 6), (6, 6), (20, 1), (20, 20)]
    assert [value for sides, value in rolls if sides == 20] == [1, 20]
    assert combat.current_turn_index == 0
    assert combat.turn_states['target']['action_used']
    assert not session.game_state['enemies'][0]['recharge_abilities'][0]['available']
    assert ward.spell_slots == {'1st': 2, '3rd': 1}
    before = await saved_state(db_session, session, ward, peer, combat)
    replay = await client.post(url + '/ai-turn', headers=headers, json=original)
    assert replay.status_code == 200 and replay.json() == waiting.json(), replay.text
    assert await saved_state(db_session, session, ward, peer, combat) == before
    request = {'character_id': ward.id, 'combat_id': combat.id,
        'reaction_type': 'decline' if defense == 'decline' else 'absorb_elements',
        'pending_reaction_id': prompt['pending_reaction_id'],
        'target_id': prompt['attacker_id']}
    if defense != 'decline':
        request['spell_slot_level'] = 3
    done = await client.post(url + '/reaction', headers=headers, json=request)
    assert done.status_code == 200, done.text
    counter = None
    if defense == 'counter_counter':
        assert done.json().get('pending_counterspell'), done.text
        public_only(done.json())
        await saved_state(db_session, session, ward, peer, combat)
        assert ward.hp_current == peer.hp_current == 100
        assert ward.spell_slots == {'1st': 2, '3rd': 0}
        assert session.game_state['enemies'][0]['spell_slots'] == {'3rd': 0}
        assert not session.game_state['enemies'][0]['recharge_abilities'][0]['available']
        original_defense = await client.post(url + '/reaction', headers=headers, json=request)
        assert original_defense.status_code == 200 and original_defense.json() == done.json()
        root_waiting = await client.post(url + '/ai-turn', headers=headers, json=original)
        assert root_waiting.status_code == 200 and root_waiting.json().get('pending_counterspell')
        refresh = await client.get(url, headers=headers)
        assert refresh.status_code == 200, refresh.text
        public_only(refresh.json())
        counter_prompt = refresh.json()['turn_states'][peer.id]['pending_spell_reaction']
        assert counter_prompt['caster_id'] == 'target'
        counter = {'character_id': peer.id, 'combat_id': combat.id,
            'reaction_type': 'counterspell', 'target_id': 'target', 'spell_slot_level': 3,
            'pending_reaction_id': counter_prompt['pending_reaction_id']}
        done = await client.post(url + '/reaction', headers=headers, json=counter)
        assert done.status_code == 200 and not done.json().get('pending_counterspell'), done.text
    public_only(done.json())
    assert not done.json().get('pending_defense') and not done.json().get('pending_save')
    await saved_state(db_session, session, ward, peer, combat)
    assert ward.hp_current == 100 - ward_damage and peer.hp_current == 94
    assert ward.spell_slots == {'1st': 2, '3rd': int(defense == 'decline')}
    assert ('absorb_elements' in ward.class_resources) == (defense != 'decline')
    if defense != 'decline':
        assert ward.class_resources['absorb_elements']['damage_dice'] == '3d6'
        assert ward.class_resources['absorb_elements']['damage_type'] == 'fire'
    if counter:
        assert peer.spell_slots == {'3rd': 0} and combat.turn_states[peer.id]['reaction_used']
    assert not session.game_state['enemies'][0]['recharge_abilities'][0]['available']
    assert combat.current_turn_index == 1 and combat.round_number == 1
    terminal = await saved_state(db_session, session, ward, peer, combat)
    for command in [request, *([counter] if counter else [])]:
        children = [await client.post(url + '/reaction', headers=headers, json=command) for _ in range(2)]
        assert all(child.status_code == 200 for child in children), [child.text for child in children]
        assert children[0].json() == children[1].json()
        if command == (counter or request):
            assert children[0].json() == done.json()
        for child in children:
            public_only(child.json())
            assert not child.json().get('pending_defense') and not child.json().get('pending_counterspell')
    parents = [await client.post(url + '/ai-turn', headers=headers, json=original) for _ in range(2)]
    assert all(reply.status_code == 200 for reply in parents), [reply.text for reply in parents]
    assert parents[0].json() == parents[1].json()
    assert not parents[0].json().get('pending_defense')
    for reply in parents:
        public_only(reply.json())
    assert await saved_state(db_session, session, ward, peer, combat) == terminal
    assert not any(queues.values()) and sorted(rolls) == [(6, 6), (6, 6), (20, 1), (20, 20)]
    assert [value for sides, value in rolls if sides == 20] == [1, 20]
    assert decision.await_count == 1
