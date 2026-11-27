"""A delegated held Ice Storm preserves its mover and separate defender."""
from copy import deepcopy
import os

import pytest

from services.character_control_service import set_character_control
from services.combat_absorb_elements_service import eligible_absorb_rider
from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_ready_spell_hit_service import FRAME
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_ice_storm_152_acceptance import assert_public
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('mode, defender_damage', [('immediate', 14), ('counterspell', 20)])
async def test_delegated_ice_storm_uses_original_mixed_damage_and_distinct_real_targets(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, mode, defender_damage):
    if directory := os.environ.get('B222_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    session, caster, combat, headers, _, observer = shield_battle
    url, _, planner = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent,
        monkeypatch, 'dash', ready=False)
    combat.current_turn_index = 0
    scores = {'str': 10, 'dex': 10, 'con': 12, 'int': 18, 'wis': 10, 'cha': 10}
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 9
    caster.ability_scores, caster.derived = deepcopy(scores), calc_derived('Wizard', 9, scores)
    caster.known_spells = caster.prepared_spells = ['Ice Storm']
    caster.cantrips, caster.spell_slots = [], {'4th': 1}
    caster.equipment, caster.class_resources = {'gear': ['Dust', 'Water']}, {}
    observer.char_class, observer.subclass, observer.level = 'Wizard', None, 5
    observer.ability_scores, observer.derived = deepcopy(scores), calc_derived('Wizard', 5, scores)
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.spell_slots = {'3rd': int(mode == 'counterspell')}
    set_character_control(session, observer, user_id=session.user_id)
    enemies = deepcopy(session.game_state['enemies'])
    defender = enemies[1]
    defender.update(name='Cold ward', char_class='Wizard', level=5, ability_scores=deepcopy(scores),
        known_spells=['Absorb Elements'], prepared_spells=['Absorb Elements'], spell_slots={'1st': 1},
        equipment={}, class_resources={}, conditions=[], condition_durations={})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, observer.id: {'x': 18, 'y': 5},
        'backup': {'x': 11, 'y': 5}}
    combat.turn_order = [*combat.turn_order, {'character_id': 'backup', 'name': defender['name'], 'is_enemy': True}]
    combat.grid_data = {}
    await db_session.commit()

    async def native(label, route, payload):
        result = await request(client, f'ice-delegated-{mode}-{label}', url + route, headers, payload)
        assert_public(result)
        return result

    rng, rolls = recorded_dice
    rng(d20=[20, 1], damage=[4, 4, 3, 3, 3, 3])
    original_dice = [(20, 20), (20, 1), (8, 4), (8, 4), (6, 3), (6, 3), (6, 3), (6, 3)]
    declared = await combat_turn_intent(session.id, {'entity_id': caster.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'spell_name': 'Ice Storm', 'spell_level': 4,
        'aoe_center': '10_5'})
    held = await native('declare', '/ready-action', declared)
    assert held['turn_state']['action_used'] and not held['turn_state']['reaction_used'] and not rolls
    assert held['remaining_slots'] == {'4th': 0}
    for index in (1, 2):
        ended = await native(f'end-{index}', '/end-turn', await combat_turn_intent(session.id))
        assert ended['next_turn_index'] == index
    control = await request(client, f'ice-delegated-{mode}-controller',
        f'/game/sessions/{session.id}/characters/{caster.id}/controller', headers,
        {'kind': 'ai', 'policy': 'assist'})
    assert control['controller']['kind'] == 'ai'
    await db_session.refresh(combat)
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    opening = await native('real-ai-move', '/ai-turn', ai)
    for row in (session, combat, caster):
        await db_session.refresh(row)
    state = {enemy['id']: enemy for enemy in session.game_state['enemies']}
    assert state['backup']['spell_slots'] == {'1st': 0}
    assert caster.spell_slots == {'4th': 0} and caster.concentration is None
    assert combat.turn_states[caster.id]['reaction_used'] and rolls == original_dice
    assert planner.await_count == 1
    if mode == 'counterspell':
        assert opening['pending_counterspell'] and opening['pending_movement'] and opening['pending_defense']
        assert combat.entity_positions['target'] == {'x': 7, 'y': 5}
        assert state['backup']['hp_current'] == state['target']['hp_current'] == 100
        prompt = opening['reaction_prompt']
        assert prompt['caster_id'] == 'backup' and prompt['reactor_character_id'] == observer.id
        frame = combat.turn_states[caster.id][FRAME]
        assert frame['target_id'] == 'target' and frame['ready_action']['_ready_automatic_release'] is True
        assert '_ready_release_origin' not in frame['ready_action']
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == 'backup' and window.cast_state['movement_owner_id'] == 'target'
        original = frame['context']['pending']['area_sequence']
        assert original['shared_damage']['raw'] == 20 and original['targets'] == ['target', 'backup']
        assert not any(row.get('application') for row in original['checkpoints'].values())
        assert await native('exact-waiting-ai', '/ai-turn', ai) == opening
        child = counter_choice(observer, combat, prompt, 'counterspell', spell_slot_level=3)
        settled = await native('real-counter', '/reaction', child)
        assert not settled.get('pending_counterspell') and not settled.get('pending_movement')
        assert await native('exact-child', '/reaction', child) == settled
        terminal = await native('terminal-ai', '/ai-turn', ai)
    else:
        assert not opening.get('pending_counterspell') and not opening.get('pending_movement')
        terminal = opening

    ready, = terminal['ready_action_results']
    assert ready['actor_id'] == caster.id and ready['target_id'] == 'target'
    rows = {row['target_id']: row for row in ready['target_results']}
    assert list(rows) == ['target', 'backup']
    assert (rows['target']['save']['d20'], rows['backup']['save']['d20']) == (20, 1)
    assert (rows['target']['damage'], rows['backup']['damage']) == (10, defender_damage)
    assert [(row['damage_type'], row['damage']) for row in rows['backup']['damage_components']] == [
        ('bludgeoning', 8), ('cold', defender_damage - 8)]
    assert ('cold_resistance' in rows['backup']['conditions']) is (mode == 'immediate')
    reduced, = ready['dice_detail']['enemy_absorptions']
    assert reduced['reactor_id'] == 'backup' and reduced['damage_type'] == 'cold'
    assert reduced['original_damage'] == 20 and reduced['reduced_damage'] == defender_damage
    for row in (session, combat, caster, observer):
        await db_session.refresh(row)
    state = {enemy['id']: enemy for enemy in session.game_state['enemies']}
    assert state['target']['hp_current'] == 90 and state['backup']['hp_current'] == 100 - defender_damage
    assert state['backup']['spell_slots'] == {'1st': 0}
    assert combat.turn_order[combat.current_turn_index]['character_id'] == 'backup'
    assert 'cold_resistance' not in state['backup']['conditions']
    rider = eligible_absorb_rider(state['backup'], combat)
    if mode == 'immediate':
        assert rider['damage_type'] == 'cold' and rider['slot_level'] == 1
    else:
        assert rider is None
    assert observer.spell_slots == {'3rd': 0} and caster.spell_slots == {'4th': 0}
    assert combat.entity_positions['target'] == {'x': 6, 'y': 5}
    assert combat.entity_positions['backup'] == {'x': 11, 'y': 5}
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert not any(key.startswith('reaction:ready-trigger:') for key in read_gameplay_state(session).adjudication.combat_commands)
    key = f"ready:{declared['request_id']}"
    assert combat_receipt(session, key).actor_character_id == caster.id
    assert await native('exact-terminal-ai', '/ai-turn', ai) == terminal
    assert await native('exact-declaration', '/ready-action', declared) == held
    assert rolls == original_dice and planner.await_count == 1
