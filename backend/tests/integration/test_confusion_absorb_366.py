"""Actual turn and reaction commands for damage already rolled by Confusion."""
import pytest

from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_banishment_return_order import confusion, logs
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_weapon_shield_counterspell_186 import ordered_counters, recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode', ['decline', 'cast', 'shield-decline', 'shield-blocks', 'countered', 'counter-counter'])
async def test_confusion_absorb_character(client, db_session, fighter_battle, combat_turn_intent, recorded_dice, mode):
    session, ward, combat, headers = fighter_battle
    ward.char_class, ward.subclass, ward.level = 'Wizard', None, 5
    ward.derived = {**ward.derived, 'ac': 15, 'hp_max': 50}
    ward.hp_current = 50
    ward.conditions, ward.class_resources, ward.concentration = [], {}, 'Bless'
    shield = mode in {'shield-decline', 'shield-blocks'}
    ward.known_spells = ward.prepared_spells = ['Absorb Elements', *(['Shield'] if shield else [])]
    ward.spell_slots = {'1st': int(shield), '3rd': 1}
    actor = {**session.game_state['enemies'][0], 'conditions': ['confused'], 'actions': [
        {'name': 'Ember', 'type': 'melee', 'attack_bonus': 5, 'damage': '1d6+19',
         'damage_type': 'fire', 'reach': 5}],
        'condition_durations': confusion(8, target_id=ward.id)}
    session.game_state = {**session.game_state, 'enemies': [actor]}
    await db_session.commit()
    peer = None
    if mode == 'counter-counter':
        peer = await ordered_counters(db_session, session, combat, ward)
    if mode == 'countered':
        watcher = {'id': 'move-counter', 'name': 'Counter mage', 'hp_current': 100, 'conditions': [],
            'char_class': 'Wizard', 'level': 7, 'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'],
            'derived': {'hp_max': 100, 'ac': 10, 'speed': 30, 'spell_save_dc': 14},
            'spell_slots': {'3rd': 1}, 'class_resources': {}, 'equipment': {}}
        session.game_state = {**session.game_state, 'enemies': [actor, watcher]}
        combat.turn_order = [*combat.turn_order, {'character_id': watcher['id'], 'name': watcher['name'], 'is_enemy': True}]
        combat.entity_positions = {**combat.entity_positions, watcher['id']: {'x': 5, 'y': 8}}
        await db_session.commit()

    queue, rolls = recorded_dice
    queue(d20=[12, 20], damage=[6])
    url = f'/game/combat/{session.id}'

    async def post(path, body, status=200):
        response = await client.post(url + path, headers=headers, json=body)
        assert response.status_code == status, response.text
        return response.json()

    command = await combat_turn_intent(session.id)
    opened = await post('/end-turn', command)
    wait = opened.get('reaction_prompt')
    shield_choice = None
    if shield:
        assert wait['resolution_stage'] == 'before_hit_confirmation' and rolls == [(20, 12)]
        shield_choice = {'character_id': ward.id, 'combat_id': combat.id, 'target_id': actor['id'],
            'pending_reaction_id': wait['pending_reaction_id'],
            'reaction_type': 'shield' if mode == 'shield-blocks' else 'decline'}
        opened = await post('/reaction', shield_choice)
        wait = opened.get('reaction_prompt')
    if mode == 'shield-blocks':
        await db_session.refresh(ward)
        assert wait is None and rolls == [(20, 12)] and ward.hp_current == 50
        assert ward.spell_slots == {'1st': 0, '3rd': 1}
        return

    await db_session.refresh(ward)
    assert wait and wait['resolution_stage'] == 'before_damage' and ward.hp_current == 50
    assert opened['pending_damage'] and rolls == [(20, 12), (6, 6)]
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200
    restored = snapshot.json()['turn_states'][ward.id]['pending_attack_reaction']
    assert restored['pending_reaction_id'] == wait['pending_reaction_id']
    assert {item['type'] for item in restored['options']} == {'absorb_elements'}
    assert 'rolled_damage' not in snapshot.text and 'damage_profile' not in snapshot.text
    selected = {'character_id': ward.id, 'combat_id': combat.id, 'target_id': actor['id'],
        'pending_reaction_id': wait['pending_reaction_id'], 'reaction_type': 'decline' if mode == 'decline' else 'absorb_elements'}
    if mode != 'decline':
        selected.update(spell_slot_level=3, absorb_elements_damage_type='fire')
        await post('/reaction', {**selected, 'absorb_elements_damage_type': 'cold'}, status=409)
        await db_session.refresh(ward)
        assert ward.spell_slots['3rd'] == 1 and ward.hp_current == 50
    result = await post('/reaction', selected)
    answer = None
    if peer:
        assert result['pending_counterspell'] and result['reaction_prompt']['spell_name'] == '反制法术'
        await db_session.refresh(ward)
        assert ward.hp_current == 50 and ward.spell_slots['3rd'] == 0 and rolls == [(20, 12), (6, 6)]
        answer = counter_choice(peer, combat, result['reaction_prompt'], spell_slot_level=4)
        await db_session.refresh(session)
        key = f"reaction:{wait['pending_reaction_id']}"
        fingerprint = combat_receipt(session, key).fingerprint
        state = read_gameplay_state(session)
        state.adjudication.combat_commands[key].fingerprint = 'stale'
        write_gameplay_state(session, state)
        await db_session.commit()
        await post('/reaction', answer, status=409)
        await db_session.refresh(peer)
        await db_session.refresh(ward)
        assert peer.spell_slots == {'4th': 1} and ward.hp_current == 50 and rolls == [(20, 12), (6, 6)]
        state = read_gameplay_state(session)
        state.adjudication.combat_commands[key].fingerprint = fingerprint
        write_gameplay_state(session, state)
        await db_session.commit()
        await post('/reaction', answer)

    terminal = await post('/end-turn', command)
    damage = 25 if mode in {'decline', 'countered'} else 12
    attack = terminal['confusion_turn']['attack']
    assert attack['damage'] == damage and attack['damage_roll']['total'] == 25
    assert attack['concentration_check']['dc'] == (12 if damage == 25 else 10)
    await db_session.refresh(ward)
    assert ward.hp_current == 50 - damage and ward.spell_slots['3rd'] == int(mode == 'decline')
    assert ('fire_resistance' in ward.conditions) is (damage == 12)
    replay = await post('/reaction', selected)
    assert replay['confusion_turn']['attack'] == attack and not replay.get('reaction_prompt')
    if shield_choice:
        assert (await post('/reaction', shield_choice))['confusion_turn']['attack'] == attack
    if answer:
        assert (await post('/reaction', answer))['confusion_turn']['attack'] == attack
    assert await post('/end-turn', command) == terminal
    assert rolls == [(20, 12), (6, 6), (20, 20)]


@pytest.mark.parametrize('entry', ['end-turn', 'legacy-ai'])
@pytest.mark.parametrize('counter', [False, True])
async def test_confusion_absorb_npc(client, db_session, fighter_battle, combat_turn_intent, recorded_dice, entry, counter):
    session, hero, combat, headers = fighter_battle
    if counter:
        hero.char_class, hero.subclass, hero.level = 'Wizard', None, 5
        hero.known_spells = hero.prepared_spells = ['Counterspell']
        hero.spell_slots, hero.class_resources = {'3rd': 1}, {}
    attacker = {**session.game_state['enemies'][0], 'conditions': ['confused'], 'actions': [
        {'name': 'Ember', 'type': 'melee', 'attack_bonus': 5, 'damage': '1d6',
         'damage_type': 'fire', 'reach': 5}],
        'condition_durations': confusion(8, target_id='other-guard', end_save_d20=16)}
    npc = {'id': 'other-guard', 'name': 'Other guard', 'hp_current': 40, 'conditions': [],
        'char_class': 'Wizard', 'level': 3, 'known_spells': ['Absorb Elements'],
        'prepared_spells': ['Absorb Elements'], 'derived': {'hp_max': 40, 'ac': 15, 'speed': 30},
        'spell_slots': {'1st': 1}, 'class_resources': {}, 'equipment': {}}
    session.game_state = {**session.game_state, 'enemies': [attacker, npc]}
    combat.turn_order = [*combat.turn_order, {'character_id': npc['id'], 'name': npc['name'], 'is_enemy': True}]
    combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 4, 'y': 5}, npc['id']: {'x': 7, 'y': 5}}
    if entry == 'legacy-ai':
        combat.turn_order = [combat.turn_order[1], combat.turn_order[0], combat.turn_order[2]]
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[12], damage=[5])
    url = f'/game/combat/{session.id}'
    path = '/ai-turn' if entry == 'legacy-ai' else '/end-turn'
    body = ({'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
        if entry == 'legacy-ai' else await combat_turn_intent(session.id))

    async def post(endpoint, data):
        response = await client.post(url + endpoint, headers=headers, json=data)
        assert response.status_code == 200, response.text
        return response.json()

    result = await post(path, body)
    selection = None
    if counter:
        wait = result.get('reaction_prompt')
        assert wait and result['pending_counterspell'] and wait['spell_name'] == '吸收元素'
        await db_session.refresh(session)
        saved = next(row for row in session.game_state['enemies'] if row['id'] == npc['id'])
        assert saved['hp_current'] == 40 and saved['spell_slots'] == {'1st': 0}
        assert rolls == [(20, 12), (6, 5)] and await post(path, body) == result
        selection = counter_choice(hero, combat, wait, spell_slot_level=3)
        countered = await post('/reaction', selection)
        assert countered['reaction_effect']['counterspelled']
    await db_session.refresh(session)
    await db_session.refresh(combat)
    saved = next(row for row in session.game_state['enemies'] if row['id'] == npc['id'])
    damage = 5 if counter else 2
    assert saved['hp_current'] == 40 - damage and saved['spell_slots'] == {'1st': 0}
    assert get_turn_state(combat, npc['id'])['reaction_used']
    (attack,) = [row.dice_result['confusion_attack'] for row in await logs(db_session, session)
        if (row.dice_result or {}).get('confusion_attack')]
    assert attack['damage'] == damage and attack['damage_roll']['total'] == 5
    if selection:
        assert await post('/reaction', selection) == countered
        assert (await post(path, body))['confusion_turn']['attack'] == attack
    assert rolls == [(20, 12), (6, 5)]
