"""A paid legendary save event resumes actual concentration without any new damage."""
from collections import deque
from copy import deepcopy
from uuid import uuid4

import pytest
from models import Character
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_ai_boss_save_absorb_163 import public_only, saved_state

pytestmark = pytest.mark.integration


async def test_legendary_absorb_then_concentration_keeps_paid_boss_and_child_receipts(
        client, db_session, spell_battle, monkeypatch):
    kind, defense = 'legendary', 'absorb_elements'
    from services import dnd_dice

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
        enemy.update(char_class='Wizard', level=5, known_spells=['Counterspell'], spell_slots={'3rd': 1})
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
    queues, rolls = {20: deque([1, 20, 1, 20]), 6: deque([6, 6])}, []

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
    waiting = await client.post(url + '/legendary-action', headers=headers, json=original)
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
    assert ward.concentration == 'Bless' and (combat.round_number, combat.current_turn_index) == original_turn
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
    for endpoint, command in [('/legendary-action', original), ('/reaction', absorb)]:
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
    assert (combat.round_number, combat.current_turn_index) == original_turn
    assert session.game_state['enemies'][0]['legendary_action_uses_remaining'] == 1
    assert not any(queues.values()) and len(rolls) == 6
    assert [v for sides, v in rolls if sides == 20] == [1, 20, 1, 20]
    assert len([v for sides, v in rolls if sides == 6]) == 2
    terminal = await saved_state(db_session, session, ward, peer, combat)
    for endpoint, command in [('/legendary-action', original), ('/reaction', absorb), ('/reaction', con)]:
        one = await client.post(url + endpoint, headers=headers, json=command)
        two = await client.post(url + endpoint, headers=headers, json=command)
        assert one.status_code == two.status_code == 200, (one.text, two.text)
        assert one.json() == two.json()
        public_only(one.json())
        assert not one.json().get('pending_save') and not one.json().get('pending_concentration')
        assert not one.json().get('pending_defense') and not one.json().get('reaction_prompt')
    assert await saved_state(db_session, session, ward, peer, combat) == terminal
    assert len(rolls) == 6
