"""A prior Counterspell on Thunderwave remains part of the paid Ready Shield chain."""
from copy import deepcopy
from uuid import uuid4

from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_thunderwave_enemy_ready_shield_counter_receipts_193 import (
    DICE, FIRST, LAST, burning_battle, push_battle, recorded_dice, spell_battle, wave_facts,
)  # noqa: F401


async def test_pushed_enemy_shield_binds_the_prior_native_counterspell_choice(
        client, db_session, push_battle, combat_turn_intent, recorded_dice):
    session, caster, combat, headers, wave, sentinel = push_battle
    url = f'/game/combat/{session.id}'
    attacker = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    stats = {'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10}
    for actor in (caster, sentinel):
        actor.char_class, actor.level = 'Wizard', 5
        actor.known_spells = actor.prepared_spells = ['Thunderwave', 'Counterspell']
        actor.spell_slots, actor.class_resources = {'1st': 2, '3rd': 1}, {}
    sentinel.derived = {**calc_derived('Wizard', 5, stats), 'hp_max': 100}
    sentinel.equipment = {}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(char_class='Wizard', level=5, size='Medium', ability_scores=stats,
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1}, equipment={})
    enemies[0]['derived']['ac'] = 15
    backup = {'id': 'wave-counter', 'name': 'Distant wizard', 'char_class': 'Wizard',
        'level': 5, 'hp_current': 42, 'ability_scores': stats, 'derived': {'ac': 12, 'hp_max': 42},
        'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'], 'spell_slots': {'3rd': 1},
        'equipment': {}, 'conditions': [], 'class_resources': {}}
    session.game_state = {**session.game_state, 'enemies': [*enemies, backup]}
    combat.grid_data = {}
    combat.entity_positions = {caster.id: {'x': 2, 'y': 5}, sentinel.id: {'x': 3, 'y': 6},
        'target': {'x': 3, 'y': 5}, attacker.id: {'x': 5, 'y': 4}, backup['id']: {'x': 1, 'y': 3}}
    combat.turn_order = [*combat.turn_order, {'character_id': backup['id'], 'is_enemy': True},
        {'character_id': attacker.id, 'name': attacker.name, 'is_player': True}]
    combat.current_turn_index = len(combat.turn_order) - 1
    await db_session.commit()

    intent = await combat_turn_intent(session.id, {'entity_id': attacker.id, 'target_id': 'target',
        'action_type': 'attack', 'trigger': 'target_moves', 'trigger_match': 'enters_reach'})
    await request(client, 'stack-native-ready', url + '/ready-action', headers, intent)
    await request(client, 'stack-native-end', url + '/end-turn', headers, await combat_turn_intent(session.id))
    await request(client, 'stack-ai-handoff', f'/game/sessions/{session.id}/characters/{attacker.id}/controller',
        headers, {'kind': 'ai', 'policy': 'assist'})
    await db_session.refresh(combat)
    rng, rolls = recorded_dice
    rng(d20=[20, 1, 10], damage=[5, 7, 3])
    roll_body = {**wave, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4()),
        'area_face_offset_ft': 5}
    prepared = await request(client, 'stack-native-prepare', url + '/spell-roll', headers, roll_body)
    confirm_body = {'pending_spell_id': prepared['pending_spell_id']}
    initial = await request(client, 'stack-original-confirm', url + '/spell-confirm', headers, confirm_body)
    assert initial['action'] == 'reaction_prompt' and not rolls
    initial_board = await request(client, 'stack-initial-board', url, headers)
    friendly_prompt = initial_board['turn_states'][sentinel.id]['pending_spell_reaction']
    assert friendly_prompt['caster_id'] == caster.id
    let_wave = counter_choice(sentinel, combat, friendly_prompt, 'decline')
    await request(client, 'stack-friendly-decline', url + '/reaction', headers, let_wave)
    interrupted = await request(client, 'stack-intercepted-wave-board', url, headers)
    wave_counter = interrupted['turn_states'][caster.id]['pending_spell_reaction']
    assert not rolls
    assert wave_counter['caster_id'] == backup['id'] and wave_counter['reactor_character_id'] == caster.id
    first = counter_choice(caster, combat, wave_counter, spell_slot_level=3)
    await request(client, 'stack-counter-of-wave-counter', url + '/reaction', headers, first)
    allow_board = await request(client, 'stack-friendly-counter-offer', url, headers)
    own_counter_prompt = allow_board['turn_states'][sentinel.id]['pending_spell_reaction']
    assert own_counter_prompt['caster_id'] == caster.id and not rolls
    let_counter = counter_choice(sentinel, combat, own_counter_prompt, 'decline')
    saved_wave = await request(client, 'stack-allow-friendly-counter', url + '/reaction', headers, let_counter)
    assert saved_wave['pending_counterspell'] and saved_wave['pending_movement']
    wave_facts(saved_wave, sentinel)
    board = await request(client, 'stack-paid-shield-board', url, headers)
    next_prompt = board['turn_states'][sentinel.id]['pending_spell_reaction']
    assert next_prompt['caster_id'] == 'target'
    assert board['entities']['target']['hp_current'] == 88 and board['entity_positions']['target'] == FIRST

    await db_session.refresh(session)
    key = f"reaction:{first['pending_reaction_id']}"
    fingerprint = combat_receipt(session, key).fingerprint
    record = read_gameplay_state(session)
    record.adjudication.combat_commands[key].fingerprint = 'wrong-original-counter'
    write_gameplay_state(session, record)
    await db_session.commit()
    second = counter_choice(sentinel, combat, next_prompt, spell_slot_level=3)
    await request(client, 'stack-forged-prior-counter', url + '/reaction', headers, second, status=409)
    await db_session.refresh(session)
    record = read_gameplay_state(session)
    record.adjudication.combat_commands[key].fingerprint = fingerprint
    write_gameplay_state(session, record)
    await db_session.commit()

    result = await request(client, 'stack-final-counter', url + '/reaction', headers, second)
    wave_facts(result, sentinel)
    assert result['reaction_effect']['counterspelled'] and not result['pending_movement']
    terminal = await request(client, 'stack-original-confirm-again', url + '/spell-confirm', headers, confirm_body)
    assert wave_facts(terminal, sentinel)['forced_movement']['distance_ft'] == 10
    final = await request(client, 'stack-terminal-board', url, headers)
    assert final['entities']['target']['hp_current'] == 83 and final['entity_positions']['target'] == LAST
    assert final['entities'][backup['id']]['hp_current'] == 42 and rolls == DICE
    await db_session.refresh(caster)
    await db_session.refresh(sentinel)
    assert caster.spell_slots == {'1st': 1, '3rd': 0}
    assert sentinel.spell_slots == {'1st': 2, '3rd': 0}
    replay = await request(client, 'stack-prior-counter-replay', url + '/reaction', headers, first)
    assert replay == await request(client, 'stack-prior-counter-replay-again', url + '/reaction', headers, first)
    assert not replay['pending_movement'] and rolls == DICE
