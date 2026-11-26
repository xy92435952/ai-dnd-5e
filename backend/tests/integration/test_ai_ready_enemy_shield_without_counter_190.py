"""Native autonomous Ready release with no human Counterspell choice."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import (
    capture, recorded_dice, request, saved, shield_battle, spell_battle,  # noqa: F401
)

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode', ['weapon', 'declared-precision', 'attacker-stunned', 'automatic-counter'])
async def test_autonomous_ready_keeps_original_dice_and_npc_shield_cost(client, db_session, shield_battle,
        combat_turn_intent, recorded_dice, monkeypatch, mode):
    session, attacker, combat, headers, _, ally = shield_battle
    url, ai, decision = await setup_enemy_move(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, 'dash', ready=False)
    combat.current_turn_index = 0
    attacker.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    attacker.subclass = 'Battle Master'
    attacker.derived = calc_derived('Fighter', 10, attacker.ability_scores, attacker.subclass)
    attacker.class_resources = {'maneuvers_known': ['precision', 'trip'], 'superiority_dice_remaining': 3}
    automatic_counter = mode == 'automatic-counter'
    ally.known_spells = ally.prepared_spells = ['Counterspell'] if automatic_counter else []
    ally.spell_slots = {'3rd': 1} if automatic_counter else {}
    set_character_control(session, ally, user_id=session.user_id)
    if automatic_counter:
        ally.char_class, ally.level = 'Wizard', 7
        ally.derived = calc_derived('Wizard', 7, ally.ability_scores)
        combat.entity_positions = {**combat.entity_positions, ally.id: {'x': 6, 'y': 6}}
    enemies = deepcopy(session.game_state['enemies'])
    target = enemies[0]
    target.update(char_class='Wizard', level=5, equipment={}, class_resources={},
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1})
    target['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()

    precision = mode == 'declared-precision'
    declaration = {'entity_id': attacker.id, 'action_type': 'attack', 'target_id': target['id'],
        'trigger': 'target_moves', 'combat_id': combat.id, 'expected_turn_token': f'1:0:{attacker.id}',
        'request_id': str(uuid4()), **({'attack_maneuver': 'precision'} if precision else {})}
    declared = await request(client, f'{mode}-declare', url + '/ready-action', headers, declaration)
    assert declared['turn_state']['action_used'] and not declared['turn_state']['reaction_used']
    assert attacker.class_resources['superiority_dice_remaining'] == 3
    for index in range(2):
        ended = await request(client, f'{mode}-end-turn-{index + 1}', url + '/end-turn', headers,
            await combat_turn_intent(session.id))
        assert ended['next_turn_index'] == index + 1
    await db_session.refresh(session)
    await db_session.refresh(combat)
    set_character_control(session, attacker, user_id=None)
    if automatic_counter:
        set_character_control(session, ally, user_id=None)
    if mode == 'attacker-stunned':
        attacker.conditions = ['stunned']
    await db_session.commit()

    queue, rolls = recorded_dice
    queue(d20=[6 if precision else 10], damage=[4, 3] if precision else [3])
    ai = {**ai, 'combat_id': combat.id}
    moved = await request(client, f'{mode}-ai-move', url + '/ai-turn', headers, ai)
    after = await saved(db_session, session, combat, attacker, ally)
    enemy = after['enemy']
    enemy_turn = after['turns']['target']
    capture(f'{mode}-result-summary', {'dice': rolls, 'hp': enemy['hp_current'],
        'slots': enemy['spell_slots'], 'conditions': enemy['conditions'],
        'reaction': enemy_turn['reaction_used'], 'movement': enemy_turn['movement_used']})
    assert decision.await_count == 1 and not moved.get('pending_counterspell') and not moved.get('pending_movement')
    assert not moved.get('reaction_prompt') and not read_gameplay_state(session).adjudication.instant_counter_windows
    assert enemy_turn['action_used'] and enemy_turn['movement_used'] == 2 and enemy_turn['movement_max'] == 12
    assert combat.entity_positions['target'] == {'x': 6, 'y': 5}
    assert enemy_turn['reaction_used'] is (mode != 'attacker-stunned')
    assert attacker.class_resources['superiority_dice_remaining'] == (2 if precision else 3)
    if mode == 'attacker-stunned':
        assert not moved.get('ready_action_results') and not rolls
        assert enemy['hp_current'] == 100 and enemy['spell_slots'] == {'1st': 1}
        assert 'shield_spell' not in enemy['conditions']
        return

    ready, = moved['ready_action_results']
    attack = ready['attack_result']
    assert attack['d20'] == (6 if precision else 10) and attack['attack_total'] == 17
    assert rolls == ([(10, 4), (20, 6), (8, 3)] if precision else [(20, 10), (8, 3)])
    if precision:
        assert attack['precision_attack']['original_total'] == 13 and attack['precision_attack']['roll'] == 4
    effect = ready['reaction_effect']
    assert effect['source'] == 'enemy_ready_weapon' and effect['hit_blocked'] is (not automatic_counter)
    assert effect['counterspelled'] is automatic_counter
    assert ready['turn_state']['reaction_used'] and enemy['spell_slots'] == {'1st': 0}
    if automatic_counter:
        assert attack['hit'] and attack['target_ac'] == 15 and ready['damage'] == 6
        assert ready['damage_roll']['rolls'] == [3] and enemy['hp_current'] == 94
        assert 'shield_spell' not in enemy['conditions']
        assert ally.spell_slots == {'3rd': 0} and after['turns'][ally.id]['reaction_used']
    else:
        assert not attack['hit'] and attack['target_ac'] == 20 and ready['damage'] == 0
        assert enemy['hp_current'] == 100 and 'shield_spell' in enemy['conditions']
        assert enemy['condition_durations']['shield_spell'] == {
            'rounds': 1, 'expires_on': 'turn_start', 'applied_turn_token': ai['expected_turn_token'], 'spell_level': 1}
    for retry in range(2):
        assert await request(client, f'{mode}-ai-replay-{retry + 1}', url + '/ai-turn', headers, ai) == moved
        assert await saved(db_session, session, combat, attacker, ally) == after
