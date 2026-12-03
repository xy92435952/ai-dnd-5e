"""Real boss save windows retain one paid action while Absorb resolves."""
from collections import deque
from copy import deepcopy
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
            'pending_boss_damage', 'pending_boss_save_damage', 'boss_save_absorb', 'boss_save_frame',
            'pending_recharge_damage', 'recharge_absorb', 'cast_state',
            'pending_snapshot', 'pending_defense_cast', 'condition_sources',
            'ai_counter_complete', 'legendary_continuation',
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


@pytest.mark.parametrize('kind,defense,ward_damage', [
    ('legendary', 'absorb_elements', 6), ('lair', 'decline', 12),
    ('legendary', 'counter_counter', 6)])
async def test_boss_shared_save_damage_waits_before_hp_and_replays_original_window(
        client, db_session, spell_battle, monkeypatch, kind, defense, ward_damage):
    from services import dnd_dice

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
        is_player=False, name='Second boss-save target', char_class='Fighter', race='Human', level=1,
        hp_current=100, ability_scores=deepcopy(ward.ability_scores),
        derived={'hp_max': 100, 'ac': 10, 'saving_throws': {'dex': 0}},
        known_spells=[], prepared_spells=[], spell_slots={}, equipment={},
        conditions=[], condition_durations={}, class_resources={})
    db_session.add(peer)
    set_character_control(session, peer, user_id=ward.user_id)
    ability = {'id': 'fire-pulse-163', 'name': 'Authored Fire Pulse', 'cost': 2,
        'damage_dice': '2d6', 'damage_type': 'fire', 'save': 'dex', 'save_dc': 12,
        'half_on_save': True, 'target_ids': [ward.id, peer.id],
        'target_names': [ward.name, peer.name]}
    enemy = {**session.game_state['enemies'][0], f'{kind}_actions': [ability],
        'legendary_action_uses': 3, 'legendary_action_uses_remaining': 3,
        'known_spells': [], 'spell_slots': {}, 'conditions': [], 'class_resources': {}, 'identified': True}
    if defense == 'counter_counter':
        enemy.update(char_class='Wizard', level=5, known_spells=['Counterspell'],
            prepared_spells=['Counterspell'], spell_slots={'3rd': 1})
        peer.char_class, peer.level = 'Wizard', 5
        peer.derived = {**calc_derived('Wizard', 5, peer.ability_scores), 'hp_max': 100}
        peer.known_spells = peer.prepared_spells = ['Counterspell']
        peer.spell_slots = {'3rd': 1}
    session.game_state = {**session.game_state, 'enemies': [enemy], 'companion_ids': [peer.id]}
    actors = {
        'ward': {'character_id': ward.id, 'name': ward.name, 'initiative': 10, 'is_player': True},
        'peer': {'character_id': peer.id, 'name': peer.name, 'initiative': 8, 'is_player': False},
        'boss': {'character_id': 'target', 'name': enemy['name'], 'initiative': 12, 'is_enemy': True},
    }
    combat.turn_order = [actors[key] for key in (('ward', 'peer', 'boss') if kind == 'legendary' else ('boss', 'peer', 'ward'))]
    combat.current_turn_index = 0 if kind == 'legendary' else 2
    combat.entity_positions = {'target': {'x': 8, 'y': 5}, ward.id: {'x': 6, 'y': 5}, peer.id: {'x': 5, 'y': 5}}
    await db_session.commit()
    queues, rolls = {20: deque([1, 20]), 6: deque([6, 6])}, []

    def original_die(low, high):
        assert low == 1 and queues.get(high), ('unexpected die', low, high, rolls)
        value = queues[high].popleft()
        rolls.append((high, value))
        return value

    monkeypatch.setattr(dnd_dice.random, 'randint', original_die)
    url = f'/game/combat/{session.id}'
    end_request = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    ended = await client.post(url + '/end-turn', headers=headers, json=end_request)
    assert ended.status_code == 200, ended.text
    window = ended.json()[f'{kind}_action_prompt']
    assert window and window['actions'][0]['target_ids'] == [ward.id, peer.id], ended.text
    assert not rolls, 'Opening the real boss action window must not roll its damage or saves'
    await db_session.refresh(combat)
    original_turn = (combat.round_number, combat.current_turn_index)
    original = {'combat_id': combat.id, 'window_id': window['window_id'],
        'actor_id' if kind == 'legendary' else 'source_id': 'target',
        'action_id': ability['id'], 'target_ids': [ward.id, peer.id]}
    waiting = await client.post(url + f'/{kind}-action', headers=headers, json=original)
    assert waiting.status_code == 200, waiting.text
    await db_session.refresh(ward)
    assert ward.hp_current == 100 and waiting.json().get('pending_defense'), (
        'Saved boss elemental damage must pause before eligible target HP changes', ward.hp_current, waiting.json())
    public_only(waiting.json())
    public = await client.get(url, headers=headers)
    assert public.status_code == 200, public.text
    public_only(public.json())
    prompt = public.json()['turn_states'][ward.id]['pending_attack_reaction']
    assert prompt['resolution_stage'] == 'before_damage'
    assert sorted(option['spell_slot_level'] for option in prompt['options']
                  if option['type'] == 'absorb_elements') == [1, 3]
    await saved_state(db_session, session, ward, peer, combat)
    assert peer.hp_current == 100
    assert sorted(rolls) == [(6, 6), (6, 6), (20, 1), (20, 20)]
    assert [value for sides, value in rolls if sides == 20] == [1, 20]
    if kind == 'legendary':
        assert session.game_state['enemies'][0]['legendary_action_uses_remaining'] == 1
    else:
        assert session.game_state['lair_action_used_round'] == original_turn[0]
    assert (combat.round_number, combat.current_turn_index) == original_turn
    assert ward.spell_slots == {'1st': 2, '3rd': 1}
    before = await saved_state(db_session, session, ward, peer, combat)
    replay = await client.post(url + f'/{kind}-action', headers=headers, json=original)
    assert replay.status_code == 200 and replay.json() == waiting.json(), replay.text
    assert await saved_state(db_session, session, ward, peer, combat) == before
    request = {'character_id': ward.id, 'combat_id': combat.id,
        'reaction_type': 'decline' if defense == 'decline' else 'absorb_elements',
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': prompt['attacker_id']}
    if defense != 'decline':
        request['spell_slot_level'] = 3
    done = await client.post(url + '/reaction', headers=headers, json=request)
    assert done.status_code == 200, done.text
    counter = None
    earlier_counter_choices = []
    if defense == 'counter_counter':
        assert done.json().get('pending_counterspell'), done.text
        public_only(done.json())
        await saved_state(db_session, session, ward, peer, combat)
        assert ward.hp_current == peer.hp_current == 100
        assert ward.spell_slots == {'1st': 2, '3rd': 0}
        assert session.game_state['enemies'][0]['legendary_action_uses_remaining'] == 1
        old_defense = await client.post(url + '/reaction', headers=headers, json=request)
        assert old_defense.status_code == 200 and old_defense.json() == done.json(), old_defense.text
        old_parent = await client.post(url + f'/{kind}-action', headers=headers, json=original)
        assert old_parent.status_code == 200 and old_parent.json().get('pending_counterspell'), old_parent.text
        refreshed = await client.get(url, headers=headers)
        assert refreshed.status_code == 200, refreshed.text
        public_only(refreshed.json())
        counter_prompt = refreshed.json()['turn_states'][peer.id]['pending_spell_reaction']
        if counter_prompt['caster_id'] == ward.id:
            # This is the peer's actual turn, so its initial opportunity to
            # counter Absorb precedes the enemy's automatic counterspell.
            decline = {'character_id': peer.id, 'combat_id': combat.id,
                'reaction_type': 'decline', 'target_id': ward.id,
                'pending_reaction_id': counter_prompt['pending_reaction_id']}
            advanced = await client.post(url + '/reaction', headers=headers, json=decline)
            assert advanced.status_code == 200 and advanced.json().get('pending_counterspell'), advanced.text
            public_only(advanced.json())
            earlier_counter_choices.append(decline)
            refreshed = await client.get(url, headers=headers)
            assert refreshed.status_code == 200, refreshed.text
            public_only(refreshed.json())
            counter_prompt = refreshed.json()['turn_states'][peer.id]['pending_spell_reaction']
        await saved_state(db_session, session, ward, peer, combat)
        assert session.game_state['enemies'][0]['spell_slots'] == {'3rd': 0}
        assert ward.hp_current == peer.hp_current == 100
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
    expected_turn = (original_turn[0], original_turn[1] + 1) if kind == 'legendary' else original_turn
    if counter:
        assert peer.spell_slots == {'3rd': 0}
        if kind == 'legendary':
            assert not combat.turn_states[peer.id]['reaction_used']
        else:
            assert combat.turn_states[peer.id]['reaction_used']
    assert (combat.round_number, combat.current_turn_index) == expected_turn
    terminal = await saved_state(db_session, session, ward, peer, combat)
    children = []
    for command in [request, *earlier_counter_choices, *([counter] if counter else [])]:
        pair = [await client.post(url + '/reaction', headers=headers, json=command) for _ in range(2)]
        assert all(child.status_code == 200 for child in pair), [child.text for child in pair]
        assert pair[0].json() == pair[1].json()
        if command == (counter or request):
            assert pair[0].json() == done.json()
        assert not pair[0].json().get('pending_defense') and not pair[0].json().get('pending_counterspell')
        children.extend(pair)
    parents = [await client.post(url + f'/{kind}-action', headers=headers, json=original) for _ in range(2)]
    assert all(reply.status_code == 200 for reply in parents), [reply.text for reply in parents]
    assert parents[0].json() == parents[1].json()
    assert not parents[0].json().get('pending_defense')
    for reply in [*children, *parents]:
        public_only(reply.json())
    assert await saved_state(db_session, session, ward, peer, combat) == terminal
    assert not any(queues.values()) and sorted(rolls) == [(6, 6), (6, 6), (20, 1), (20, 20)]
