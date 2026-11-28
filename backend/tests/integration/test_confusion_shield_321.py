"""A forced Confusion attack still offers a real Shield reaction on every hit."""
import pytest

from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from tests.integration.test_banishment_return_order import confusion, hazard_battle, turn_hazard_battle  # noqa: F401
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode', ['block', 'critical', 'high-blind', 'no-slot'])
async def test_confusion_hit_still_triggers_shield(client, db_session, fighter_battle,
        combat_turn_intent, recorded_dice, mode):
    session, ward, combat, headers = fighter_battle
    ward.char_class, ward.subclass = 'Wizard', None
    ward.derived = {**ward.derived, 'ac': 15, 'hp_max': 40}
    ward.hp_current = 40
    ward.known_spells = ward.prepared_spells = ['Shield']
    ward.spell_slots = {'1st': 0 if mode == 'no-slot' else 1}
    ward.conditions = ['blinded'] if mode == 'high-blind' else []
    ward.class_resources = {}
    original, = session.game_state['enemies']
    enemy = {**original, 'conditions': ['confused'], 'actions': [
        {'name': 'Club', 'type': 'melee', 'attack_bonus': 5, 'damage': '1d6',
            'damage_type': 'bludgeoning', 'reach': 5}],
        'condition_durations': confusion(8, target_id=ward.id)}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()

    queue, dice = recorded_dice
    d20 = [20] if mode == 'critical' else [4, 18] if mode == 'high-blind' else [12]
    queue(d20=d20, damage=[4, 3])
    url = f'/game/combat/{session.id}'
    cmd = await combat_turn_intent(session.id)

    async def post(path, body):
        response = await client.post(url + path, headers=headers, json=body)
        assert response.status_code == 200, response.text
        return response.json()

    opened = await post('/end-turn', cmd)
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    pending = opened.get('reaction_prompt')
    if mode == 'no-slot':
        assert pending is None and ward.hp_current == 36
        assert opened['confusion_turn']['attack']['damage'] == 4
        assert dice == [(20, 12), (6, 4)] and await post('/end-turn', cmd) == opened
        return
    assert pending and ward.hp_current == 40, {
        'reaction_prompt': pending, 'hp': ward.hp_current, 'attack': opened.get('confusion_turn'), 'dice': dice}
    assert pending['resolution_stage'] == 'before_hit_confirmation' and pending['reactor_character_id'] == ward.id
    assert any(row['type'] == 'shield' for row in pending['options'])
    assert not get_turn_state(combat, ward.id).get('reaction_used')
    token = turn_token(combat)
    assert await post('/end-turn', cmd) == opened

    answer = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'shield',
        'pending_reaction_id': pending['pending_reaction_id'], 'target_id': enemy['id']}
    paid = await post('/reaction', answer)
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.spell_slots == {'1st': 0} and 'shield_spell' in ward.conditions
    assert ward.hp_current == (40 if mode == 'block' else 33 if mode == 'critical' else 36)
    assert get_turn_state(combat, ward.id)['reaction_used']
    final = await post('/end-turn', cmd)
    attack = final['confusion_turn']['attack']
    assert attack['hit'] is (mode != 'block')
    assert attack['attack']['attack_total'] == (25 if mode == 'critical' else 23 if mode == 'high-blind' else 17)
    assert turn_token(combat) == token and not final.get('reaction_prompt')
    assert await post('/end-turn', cmd) == final
    assert await post('/reaction', answer) == paid
    assert dice == ([(20, value) for value in d20]
        + ([] if mode == 'block' else [(6, 4), (6, 3)] if mode == 'critical' else [(6, 4)]))



@pytest.mark.parametrize('choice, d20, final_damage', [
    ('no-slot', 12, 12),
    ('decline', 12, 12),
    ('shield', 12, 0),
    ('shield', 16, 12),
])
async def test_confusion_hit_uses_active_elemental_resistance(client, db_session, fighter_battle,
        combat_turn_intent, recorded_dice, choice, d20, final_damage):
    from services.combat_absorb_elements_service import apply_absorb_elements_state

    session, ward, combat, headers = fighter_battle
    ward.char_class, ward.subclass = 'Wizard', None
    ward.derived = {**ward.derived, 'ac': 15, 'hp_max': 50}
    ward.hp_current = 50
    ward.known_spells = ward.prepared_spells = ['Shield', 'Absorb Elements']
    ward.spell_slots = {'1st': int(choice != 'no-slot')}
    ward.conditions, ward.class_resources = [], {}
    ward.concentration = 'Bless'
    apply_absorb_elements_state(ward, 'fire', 1, combat=combat)
    enemy = {**session.game_state['enemies'][0], 'conditions': ['confused'], 'actions': [
        {'name': 'Ember', 'type': 'melee', 'attack_bonus': 5, 'damage': '1d6+19',
         'damage_type': 'fire', 'reach': 5}],
        'condition_durations': confusion(8, target_id=ward.id)}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[d20, 20], damage=[6])
    url = f'/game/combat/{session.id}'
    command = await combat_turn_intent(session.id)

    async def post(path, body):
        response = await client.post(url + path, headers=headers, json=body)
        assert response.status_code == 200, response.text
        return response.json()

    opened = await post('/end-turn', command)
    pending = opened.get('reaction_prompt')
    selection = result = None
    if choice == 'no-slot':
        assert pending is None
    else:
        await db_session.refresh(ward)
        assert pending and ward.hp_current == 50 and rolls == [(20, d20)]
        selection = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': choice,
            'pending_reaction_id': pending['pending_reaction_id'], 'target_id': enemy['id']}
        result = await post('/reaction', selection)
    terminal = await post('/end-turn', command)
    attack = terminal['confusion_turn']['attack']
    await db_session.refresh(ward)
    assert ward.hp_current == 50 - final_damage and attack['damage'] == final_damage
    assert ward.spell_slots == {'1st': int(choice == 'decline')}
    assert 'fire_resistance' in ward.conditions
    if final_damage:
        assert attack['damage_roll']['total'] == 25
        assert attack['concentration_check']['dc'] == 10 and not attack['concentration_check']['broke']
    else:
        assert not attack['hit'] and attack['damage_roll'] is None and attack['concentration_check'] is None
    expected_rolls = [(20, d20), (6, 6), (20, 20)] if final_damage else [(20, d20)]
    assert await post('/end-turn', command) == terminal
    if selection:
        assert await post('/reaction', selection) == result
    assert rolls == expected_rolls


@pytest.mark.parametrize('mode', ['automatic-counter', 'counter-counter', 'behind-wall'])
async def test_confusion_shield_resumes_after_its_own_counterspell(client, db_session, fighter_battle,
        combat_turn_intent, recorded_dice, mode):
    from services.combat_command_service import combat_receipt
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    from tests.integration.test_long_casting_counterspell import choice as counter_choice
    from tests.integration.test_weapon_shield_counterspell_186 import ordered_counters

    session, ward, combat, headers = fighter_battle
    ward.char_class, ward.subclass = 'Wizard', None
    ward.derived = {**ward.derived, 'ac': 15, 'hp_max': 40}
    ward.hp_current = 40
    ward.known_spells = ward.prepared_spells = ['Shield']
    ward.spell_slots, ward.class_resources = {'1st': 1}, {}
    enemy = {**session.game_state['enemies'][0], 'conditions': ['confused'], 'actions': [
        {'name': 'Club', 'type': 'melee', 'attack_bonus': 5, 'damage': '1d6',
            'damage_type': 'bludgeoning', 'reach': 5}],
        'condition_durations': confusion(8, target_id=ward.id)}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()
    if mode == 'counter-counter':
        peer = await ordered_counters(db_session, session, combat, ward)
    else:
        peer = None
        watcher = {'id': 'move-counter', 'name': 'Counter mage', 'hp_current': 100, 'conditions': [],
            'char_class': 'Wizard', 'level': 7, 'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'],
            'derived': {'hp_max': 100, 'ac': 10, 'speed': 30, 'spell_save_dc': 14},
            'spell_slots': {'3rd': 1}, 'class_resources': {}, 'equipment': {}}
        session.game_state = {**session.game_state, 'enemies': [enemy, watcher]}
        combat.turn_order = [*combat.turn_order, {'character_id': watcher['id'], 'name': watcher['name'], 'is_enemy': True}]
        combat.entity_positions = {**combat.entity_positions, watcher['id']: {'x': 5, 'y': 8}}
        if mode == 'behind-wall':
            combat.grid_data = {**combat.grid_data, '5_7': 'wall'}
        await db_session.commit()
    base = f'/game/combat/{session.id}'
    queue, rolls = recorded_dice
    queue(d20=[12], damage=[4])

    async def post(path, data, status=200):
        response = await client.post(base + path, headers=headers, json=data)
        assert response.status_code == status, response.text
        return response.json()

    command = await combat_turn_intent(session.id)
    opening = await post('/end-turn', command)
    trigger = opening['reaction_prompt']
    selected = {'character_id': ward.id, 'combat_id': combat.id, 'pending_reaction_id': trigger['pending_reaction_id'],
        'target_id': enemy['id'], 'reaction_type': 'shield', 'spell_slot_level': 1}
    paid = await post('/reaction', selected)
    reply = None
    if peer:
        assert paid['pending_counterspell'] and paid['reaction_prompt']['caster_id'] == 'move-counter', paid
        assert await post('/reaction', selected) == paid
        parent = await post('/end-turn', command)
        assert parent['pending_counterspell'] and parent['reaction_prompt'] == paid['reaction_prompt']
        await db_session.refresh(ward)
        assert ward.hp_current == 40 and ward.spell_slots == {'1st': 0} and 'shield_spell' not in ward.conditions
        assert rolls == [(20, 12)]
        reply = counter_choice(peer, combat, paid['reaction_prompt'], spell_slot_level=4)
        # The Counterspell cannot acquire a new slot or settle the attack if the parent fingerprint changes.
        await db_session.refresh(session)
        game = read_gameplay_state(session)
        key = f"reaction:{trigger['pending_reaction_id']}"
        original = combat_receipt(session, key).fingerprint
        game.adjudication.combat_commands[key].fingerprint = 'forged'
        write_gameplay_state(session, game)
        await db_session.commit()
        await post('/reaction', reply, status=409)
        await db_session.refresh(peer)
        assert peer.spell_slots == {'4th': 1} and rolls == [(20, 12)]
        game = read_gameplay_state(session)
        game.adjudication.combat_commands[key].fingerprint = original
        write_gameplay_state(session, game)
        await db_session.commit()
        await db_session.refresh(combat)
        positions = combat.entity_positions
        combat.entity_positions = {**positions, enemy['id']: {'x': 8, 'y': 7}}
        await db_session.commit()
        await post('/reaction', reply, status=409)
        await db_session.refresh(peer)
        assert peer.spell_slots == {'4th': 1} and rolls == [(20, 12)]
        combat.entity_positions = positions
        await db_session.commit()
        paid = await post('/reaction', reply)
        await db_session.refresh(peer)
        assert peer.spell_slots == {'4th': 0}
    assert not paid.get('pending_counterspell')
    await db_session.refresh(ward)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    enemy_counter = next(enemy for enemy in session.game_state['enemies'] if enemy['id'] == 'move-counter')
    blocked = mode != 'automatic-counter'
    assert ('shield_spell' in ward.conditions) is blocked
    assert ward.hp_current == (40 if blocked else 36)
    assert ward.spell_slots == {'1st': 0} and get_turn_state(combat, ward.id)['reaction_used']
    assert enemy_counter['spell_slots']['3rd'] == {'automatic-counter': 0, 'counter-counter': 1, 'behind-wall': 1}[mode]
    assert paid['reaction_effect']['hit_blocked'] is blocked
    assert paid['reaction_effect']['counterspelled'] is (not blocked)
    parent = await post('/end-turn', command)
    assert parent['confusion_turn']['attack']['hit'] is (not blocked)
    assert parent['confusion_turn']['attack']['attack']['target_ac'] == (20 if blocked else 15)
    assert await post('/end-turn', command) == parent
    assert (await post('/reaction', selected))['confusion_turn'] == parent['confusion_turn']
    if reply:
        assert await post('/reaction', reply) == paid
    assert rolls == ([(20, 12)] if blocked else [(20, 12), (6, 4)])




async def test_original_ai_turn_receipt_observes_next_confused_attack(client, db_session, fighter_battle, recorded_dice):
    session, ward, combat, headers = fighter_battle
    ward.char_class, ward.subclass = 'Wizard', None
    ward.derived = {**ward.derived, 'ac': 15, 'hp_max': 40}
    ward.hp_current = 40
    ward.known_spells = ward.prepared_spells = ['Shield']
    ward.spell_slots, ward.class_resources = {'1st': 1}, {}
    enemy = {**session.game_state['enemies'][0], 'conditions': ['confused'], 'actions': [
        {'name': 'Club', 'type': 'melee', 'attack_bonus': 5, 'damage': '1d6',
            'damage_type': 'bludgeoning', 'reach': 5}],
        'condition_durations': confusion(8, target_id=ward.id)}
    starter = {'id': 'ai-first', 'name': 'Stunned enemy', 'conditions': ['stunned'],
        'hp_current': 25, 'derived': {'hp_max': 25, 'ac': 10}}
    session.game_state = {**session.game_state, 'enemies': [enemy, starter]}
    combat.turn_order = [{'character_id': starter['id'], 'name': starter['name'], 'is_enemy': True},
        combat.turn_order[1], combat.turn_order[0]]
    combat.entity_positions = {**combat.entity_positions, starter['id']: {'x': 9, 'y': 5}}
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[12])
    base = f'/game/combat/{session.id}'
    command = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}

    async def post(path, data):
        response = await client.post(base + path, headers=headers, json=data)
        assert response.status_code == 200, response.text
        return response.json()

    waiting = await post('/ai-turn', command)
    prompt = waiting['reaction_prompt']
    assert prompt['reactor_character_id'] == ward.id and rolls == [(20, 12)]
    assert (await post('/ai-turn', command))['reaction_prompt'] == prompt
    selected = {'character_id': ward.id, 'combat_id': combat.id, 'pending_reaction_id': prompt['pending_reaction_id'],
        'target_id': enemy['id'], 'reaction_type': 'shield', 'spell_slot_level': 1}
    done = await post('/reaction', selected)
    terminal = await post('/ai-turn', command)
    assert terminal['actor_name'] == starter['name']
    assert terminal['confusion_turn']['attack'] == done['confusion_turn']['attack']
    assert not terminal.get('reaction_prompt') and done['reaction_effect']['hit_blocked']
    assert await post('/reaction', selected) == done and rolls == [(20, 12)]


async def test_confusion_shield_then_actual_concentration_loss_drains_return_hazard(
        client, db_session, turn_hazard_battle, recorded_dice):
    from services.combat_banishment_service import begin_banishment
    from tests.integration.test_banishment_return_hazards import choice, refresh, turn_request
    from tests.integration.test_banishment_return_order import logs

    session, hero, ward, combat, headers, url = turn_hazard_battle
    hero.concentration = 'Banishment'
    hero.char_class, hero.subclass = 'Wizard', None
    hero.known_spells = hero.prepared_spells = ['Shield']
    hero.spell_slots = {'1st': 1}
    hero.derived = {**hero.derived, 'ac': 10}
    hero.class_resources = {**hero.class_resources, 'indomitable_remaining': 0}
    ward.class_resources = {**ward.class_resources, 'native_plane': 'astral'}
    await begin_banishment(db_session, session=session, combat=combat, caster_id=hero.id,
        target_ids=[ward.id], spell_level=4, cast_id='confusion-shield-return')
    enemy = {**session.game_state['enemies'][0], 'conditions': ['confused'], 'actions': [
        {'name': 'Club', 'type': 'melee', 'attack_bonus': 5, 'damage': '1d6',
            'damage_type': 'bludgeoning', 'reach': 5}],
        'condition_durations': confusion(8, target_id=hero.id)}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.entity_positions = {**combat.entity_positions, 'enemy': {'x': 2, 'y': 1}}
    combat.turn_order = [combat.turn_order[0], combat.turn_order[2], combat.turn_order[1]]
    command = turn_request(combat)
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[13, 1, 1], damage=[4, 5])

    async def post(path, data):
        response = await client.post(url + path, headers=headers, json=data)
        assert response.status_code == 200, response.text
        return response.json()

    first = await post('/end-turn', command)
    trigger = first['reaction_prompt']
    assert trigger['resolution_stage'] == 'before_hit_confirmation' and rolls == [(20, 13)]
    selected = {'character_id': hero.id, 'combat_id': combat.id, 'pending_reaction_id': trigger['pending_reaction_id'],
        'target_id': enemy['id'], 'reaction_type': 'shield', 'spell_slot_level': 1}
    paid = await post('/reaction', selected)
    await refresh(db_session, turn_hazard_battle)
    assert paid['pending_save'] and hero.hp_current == 56 and ward.hp_current == 60 and hero.concentration is None, (
        paid['confusion_turn'], paid.get('turn_start_hazard'), paid['reaction_effect'],
        hero.hp_current, ward.hp_current, hero.concentration, rolls)
    assert hero.spell_slots == {'1st': 0} and 'shield_spell' in hero.conditions
    assert paid['reaction_effect']['hit_blocked'] is False
    assert paid['confusion_turn']['attack']['damage'] == 4
    assert (await post('/end-turn', command))['reaction_prompt'] == paid['reaction_prompt']
    assert (await post('/reaction', selected))['reaction_prompt'] == paid['reaction_prompt']
    answer = choice(ward, combat, paid['reaction_prompt'], 'decline')
    done = await post('/reaction', answer)
    await refresh(db_session, turn_hazard_battle)
    assert not done['pending_save'] and hero.hp_current == 56 and ward.hp_current == 55
    assert done['confusion_turn']['attack'] == paid['confusion_turn']['attack']
    terminal = await post('/end-turn', command)
    assert not terminal['pending_save'] and terminal['confusion_turn']['attack'] == paid['confusion_turn']['attack']
    assert not (await post('/reaction', selected))['pending_save']
    assert await post('/reaction', answer) == done
    assert sum(bool((log.dice_result or {}).get('confusion_attack')) for log in await logs(db_session, session)) == 1
    assert rolls.count((20, 13)) == 1 and rolls.count((6, 4)) == 1
