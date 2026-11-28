from copy import deepcopy

import pytest

from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from tests.absorb_elements_helpers import prime_absorb_rider
from tests.integration.test_active_damage_reactions import (
    active_battle, damage_battle, hit_battle, incoming_battle, protection_battle, roll_damage,
)  # noqa: F401
from tests.integration.test_active_protection import choice
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import add_counter_guest
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('selected', ['cold', 'fire', None], ids=['second-element', 'first-element', 'legacy-default'])
async def test_mixed_weapon_absorb_selects_one_actual_damage_type(
        client, db_session, damage_battle, combat_server_dice, selected):
    session, _, combat, headers, ward, attacker, body = damage_battle
    ward.char_class, ward.subclass, ward.level = 'Ranger', None, 5
    ward.known_spells, ward.prepared_spells = ['Absorb Elements'], []
    ward.class_resources, ward.spell_slots = {}, {'1st': 1, '2nd': 1}
    ward.derived = {**ward.derived, 'resistances': []}
    attacker.equipment = {'weapons': [{'name': 'Ember blade', 'equipped': True, 'damage': '1d8',
                                     'damage_type': 'fire', 'magical': True}]}
    body['weapon_name'] = 'Ember blade'
    prime_absorb_rider(attacker, combat, 'cold')
    await db_session.commit()
    combat_server_dice(d20=[12], damage=[6, 4])
    waiting, damage_request = await roll_damage(client, damage_battle)
    assert waiting['pending_damage']
    assert {part['damage_type'] for part in waiting['damage_components']} == {'fire', 'cold'}
    url = f'/game/combat/{session.id}'
    snapshot = await client.get(url, headers=headers)
    prompt = snapshot.json()['turn_states'][ward.id]['pending_attack_reaction']
    assert prompt['pending_reaction_id'] == waiting['reaction_prompt']['pending_reaction_id']
    expected = {(element, level) for element in ('fire', 'cold') for level in (1, 2)}
    available = [opt for opt in prompt['available_reactions'] if opt['type'] == 'absorb_elements']
    assert {(opt['damage_type'], opt['spell_slot_level']) for opt in available} == expected, available
    assert {(opt['absorb_elements_damage_type'], opt['spell_slot_level']) for opt in prompt['options']
            if opt['type'] == 'absorb_elements'} == expected
    command = {**choice(ward, combat, prompt, 'absorb_elements'), 'spell_slot_level': 2}
    invalid = await client.post(url + '/reaction', headers=headers,
        json={**command, 'absorb_elements_damage_type': 'acid'})
    assert invalid.status_code == 409, invalid.text
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    assert ward.hp_current == 30 and ward.spell_slots == {'1st': 1, '2nd': 1}
    assert not get_turn_state(combat, ward.id).get('reaction_used')
    if selected:
        command['absorb_elements_damage_type'] = selected
    resolved = await client.post(url + '/reaction', headers=headers, json=command)
    assert resolved.status_code == 200, resolved.text
    element = selected or 'fire'
    assert resolved.json()['reaction_effect']['damage_type'] == element
    root = (await client.post(url + '/damage-roll', headers=headers, json=damage_request)).json()
    assert root['damage_rolls'] == waiting['damage_rolls']
    for component in root['damage_resolution_components']:
        amount = component['damage_before_resistance']
        assert component['damage_after_resistance'] == (amount // 2 if component['damage_type'] == element else amount)
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.spell_slots == {'1st': 1, '2nd': 0} and ward.hp_current == 30 - root['total_damage']
    assert get_turn_state(combat, ward.id)['reaction_used']
    assert ward.class_resources['absorb_elements']['damage_type'] == element
    assert ward.class_resources['absorb_elements']['damage_dice'] == '2d6'
    assert [status for status in ward.conditions if status.endswith('_resistance')] == [element+'_resistance']
    end = deepcopy((ward.spell_slots, ward.hp_current, ward.class_resources, combat.turn_states))
    assert (await client.post(url + '/reaction', headers=headers, json=command)).json() == resolved.json()
    changed = await client.post(url + '/reaction', headers=headers,
        json={**command, 'absorb_elements_damage_type': 'fire' if element == 'cold' else 'cold'})
    assert changed.status_code == 409, changed.text
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert (ward.spell_slots, ward.hp_current, ward.class_resources, combat.turn_states) == end


@pytest.mark.parametrize('immune_at_open', [True, False])
async def test_mixed_absorb_does_not_offer_captured_or_current_zero_damage(
        client, db_session, damage_battle, combat_server_dice, immune_at_open):
    session, _, combat, headers, ward, attacker, body = damage_battle
    ward.char_class, ward.subclass, ward.level = 'Ranger', None, 5
    ward.known_spells, ward.prepared_spells = ['吸收元素'], []
    ward.class_resources, ward.spell_slots = {}, {'1st': 1}
    ward.derived = {**ward.derived, 'immunities': ['cold'] if immune_at_open else []}
    attacker.equipment = {'weapons': [{'name': 'Ember blade', 'equipped': True, 'damage': '1d8',
                                     'damage_type': 'fire', 'magical': True}]}
    body['weapon_name'] = 'Ember blade'
    prime_absorb_rider(attacker, combat, 'cold')
    await db_session.commit()
    combat_server_dice(d20=[12], damage=[6, 4])
    waiting, damage_request = await roll_damage(client, damage_battle)
    prompt = waiting['reaction_prompt']
    initial_types = {'fire'} if immune_at_open else {'fire', 'cold'}
    assert {item['damage_type'] for item in prompt['available_reactions'] if item['type'] == 'absorb_elements'} == initial_types

    ward.derived = {**ward.derived, 'immunities': [] if immune_at_open else ['cold']}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    board = await client.get(url, headers=headers)
    refreshed = board.json()['turn_states'][ward.id]['pending_attack_reaction']
    assert '_absorb_elements_damage_types' not in board.text
    assert refreshed['pending_reaction_id'] == prompt['pending_reaction_id']
    assert {item['damage_type'] for item in refreshed['available_reactions'] if item['type'] == 'absorb_elements'} == {'fire'}
    invalid = await client.post(url + '/reaction', headers=headers, json={
        **choice(ward, combat, refreshed, 'absorb_elements'), 'absorb_elements_damage_type': 'cold'})
    assert invalid.status_code == 409, invalid.text
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == 30 and ward.spell_slots == {'1st': 1}
    assert not get_turn_state(combat, ward.id).get('reaction_used')
    done = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, refreshed, 'decline'))
    assert done.status_code == 200, done.text
    parent = (await client.post(url + '/damage-roll', headers=headers, json=damage_request)).json()
    assert parent['damage_rolls'] == waiting['damage_rolls']
    await db_session.refresh(ward)
    assert ward.spell_slots == {'1st': 1}


async def test_npc_weapon_with_absorb_rider_keeps_defense_counterspell(
        client, db_session, incoming_battle, recorded_dice):
    session, hero, combat, headers, planner = incoming_battle
    hero.char_class, hero.subclass, hero.level = 'Rogue', 'Arcane Trickster', 7
    hero.known_spells, hero.prepared_spells, hero.concentration = ['Absorb Elements'], [], None
    hero.spell_slots = {'1st': 2, '2nd': 1}
    enemy, = deepcopy(session.game_state['enemies'])
    enemy.update(char_class='Wizard', level=5, known_spells=['Counterspell'], prepared_spells=['Counterspell'],
        spell_slots={'3rd': 1}, multiattack=1, equipment={}, class_resources={})
    enemy['derived'] = {**enemy['derived'], 'damage_dice': '1d12', 'damage_bonus': 0, 'damage_type': 'fire'}
    prime_absorb_rider(enemy, combat, 'cold')
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()

    queue, rolls = recorded_dice
    queue(d20=[12], damage=[6, 4])
    url = f'/game/combat/{session.id}'
    original = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    waiting = await client.post(url + '/ai-turn', headers=headers, json=original)
    assert waiting.status_code == 200, waiting.text
    prompt = waiting.json()['reaction_prompt']
    assert {row['damage_type'] for row in prompt['available_reactions'] if row['type'] == 'absorb_elements'} == {'fire', 'cold'}
    command = {**choice(hero, combat, prompt, 'absorb_elements'),
        'spell_slot_level': 2, 'absorb_elements_damage_type': 'cold'}
    result = await client.post(url + '/reaction', headers=headers, json=command)
    assert result.status_code == 200, result.text
    effect = result.json()['reaction_effect']
    assert effect['counterspelled'] and effect['incoming_attack']['damage'] == 10
    resumed = await client.post(url + '/ai-turn', headers=headers, json=original)
    assert resumed.status_code == 200 and resumed.json()['damage'] == 10, resumed.text
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.hp_current == 20 and hero.spell_slots == {'1st': 2, '2nd': 0}
    assert 'cold_resistance' not in hero.conditions and 'absorb_elements' not in hero.class_resources
    enemy, = session.game_state['enemies']
    assert enemy['spell_slots'] == {'3rd': 0} and 'absorb_elements' not in enemy['class_resources']
    assert (await client.post(url + '/reaction', headers=headers, json=command)).json() == result.json()
    assert (await client.post(url + '/ai-turn', headers=headers, json=original)).json() == resumed.json()
    assert rolls == [(20, 12), (12, 6), (6, 4)] and planner.await_count == 1


@pytest.mark.parametrize('counter_mode', ['automatic', 'decline', 'counter-counter'])
async def test_active_friendly_attack_allows_nearby_hostile_countering_absorb(
        client, db_session, damage_battle, combat_server_dice, counter_mode):
    session, host, combat, headers, ward, attacker, body = damage_battle
    ward.char_class, ward.subclass, ward.level = 'Ranger', None, 5
    ward.known_spells, ward.prepared_spells = ['Absorb Elements'], []
    ward.class_resources, ward.spell_slots = {}, {'1st': 1, '2nd': 1}
    ward.derived = {**ward.derived, 'resistances': []}
    attacker.equipment = {'weapons': [{'name': 'Ember blade', 'equipped': True, 'damage': '1d8',
                                     'damage_type': 'fire', 'magical': True}]}
    body['weapon_name'] = 'Ember blade'
    prime_absorb_rider(attacker, combat, 'cold')
    enemy, = deepcopy(session.game_state['enemies'])
    enemy.update(char_class='Wizard', level=5, known_spells=['Counterspell'],
        prepared_spells=['Counterspell'], spell_slots={'3rd': 1}, equipment={}, class_resources={})
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.entity_positions = {**combat.entity_positions, str(enemy['id']): {'x': 9, 'y': 5}}
    peer = guest = None
    if counter_mode != 'automatic':
        peer, guest = await add_counter_guest(db_session, session, combat, host, position=10)
    await db_session.commit()
    combat_server_dice(d20=[12], damage=[6, 4])
    initial, parent = await roll_damage(client, damage_battle)
    assert initial['pending_damage']
    assert {part['damage_type'] for part in initial['damage_components']} == {'fire', 'cold'}
    url = f'/game/combat/{session.id}'
    prompt = initial['reaction_prompt']
    command = {**choice(ward, combat, prompt, 'absorb_elements'),
        'absorb_elements_damage_type': 'cold', 'spell_slot_level': 2}
    answer = await client.post(url+'/reaction', headers=headers, json=command)
    assert answer.status_code == 200, answer.text
    if peer:
        assert answer.json()['pending_counterspell'] and answer.json()['reaction_prompt'] is None
        board = (await client.get(url, headers=guest)).json()
        counter_prompt = board['turn_states'][peer.id]['pending_spell_reaction']
        assert counter_prompt['caster_id'] == enemy['id']
        blocked = await client.post(url+'/reaction', headers=headers,
            json=counter_choice(peer, combat, counter_prompt, 'decline'))
        assert blocked.status_code == 403
        await db_session.refresh(ward)
        assert ward.hp_current == 30 and ward.spell_slots == {'1st': 1, '2nd': 0}
        waiting = (await client.post(url+'/damage-roll', headers=headers, json=parent)).json()
        assert waiting['pending_counterspell'] and waiting['reaction_prompt'] is None
        assert waiting['damage_rolls'] == initial['damage_rolls']
        child = counter_choice(peer, combat, counter_prompt, 'counterspell' if counter_mode == 'counter-counter' else 'decline')
        if counter_mode == 'counter-counter':
            child['spell_slot_level'] = 3
        settled = await client.post(url+'/reaction', headers=guest, json=child)
        assert settled.status_code == 200, settled.text
        replay = await client.post(url+'/reaction', headers=guest, json=child)
        assert replay.status_code == 200 and replay.json() == settled.json(), replay.text
    paid = await client.post(url+'/reaction', headers=headers, json=command)
    assert paid.status_code == 200, paid.text
    effect = paid.json()['reaction_effect']
    stopped = counter_mode != 'counter-counter'
    assert effect.get('counterspelled') is stopped, effect
    await db_session.refresh(ward)
    await db_session.refresh(session)
    assert ward.conditions == ([] if stopped else ['cold_resistance'])
    assert ward.spell_slots == {'1st': 1, '2nd': 0}
    assert session.game_state['enemies'][0]['spell_slots'] == {'3rd': 0}
    resolved = (await client.post(url+'/damage-roll', headers=headers, json=parent)).json()
    assert resolved['total_damage'] == (13 if stopped else 11)
    assert resolved['damage_rolls'] == initial['damage_rolls']
