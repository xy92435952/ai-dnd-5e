"""Exercise the original Ready and Precision commands through the NPC's Shield."""
from copy import deepcopy
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

from services.character_control_service import set_character_control
from services.combat_movement_precision_service import FRAME
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as spell_choice
from tests.integration.test_ready_trigger_choice import choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


async def prepare(client, db_session, shield_battle, combat_turn_intent, monkeypatch, mode):
    session, attacker, combat, headers, _, ally = shield_battle
    url, ai, decision = await setup_enemy_move(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, 'dash', ready=False)
    combat.current_turn_index = 0
    attacker.subclass = 'Battle Master'
    attacker.derived = calc_derived('Fighter', 10, attacker.ability_scores, attacker.subclass)
    attacker.class_resources = {'maneuvers_known': ['precision', 'trip'], 'superiority_dice_remaining': 3}
    attacker.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    ally.char_class, ally.level = 'Wizard', 7
    ally.derived = calc_derived('Wizard', 7, ally.ability_scores)
    ally.known_spells = ally.prepared_spells = ['Counterspell']
    ally.spell_slots = {'3rd': 1}
    set_character_control(session, ally, user_id=session.user_id)
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    enemy.update(char_class='Wizard', level=5, equipment={}, class_resources={},
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1})
    enemy['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, ally.id: {'x': 6, 'y': 6}}
    await db_session.commit()

    async def play(path, body, label):
        response = await client.post(url + path, headers=headers, json=body)
        result = response.json()
        if target := os.environ.get('B189_HTTP_DIR'):
            directory = Path(target)
            directory.mkdir(parents=True, exist_ok=True)
            (directory / f'{mode}-{label}.json').write_text(json.dumps({
                'status': response.status_code, 'request': body, 'body': result}, ensure_ascii=False, indent=2),
                encoding='utf-8')
        assert response.status_code == 200, response.text
        assert FRAME not in str(result)
        return result

    declared = await play('/ready-action', {'entity_id': attacker.id, 'action_type': 'attack',
        'target_id': enemy['id'], 'trigger': 'target_moves', 'combat_id': combat.id,
        'expected_turn_token': f'1:0:{attacker.id}', 'request_id': str(uuid4())}, 'declare')
    assert declared['turn_state']['action_used'] and not declared['turn_state']['reaction_used']
    for index in range(2):
        ended = await play('/end-turn', await combat_turn_intent(session.id), f'end-turn-{index + 1}')
        assert ended['next_turn_index'] == index + 1
    return play, {**ai, 'combat_id': combat.id}, decision


@pytest.mark.parametrize('counter', [True, False], ids=['counter', 'decline'])
async def test_ready_precision_hit_uses_paid_enemy_shield(client, db_session, shield_battle,
        combat_turn_intent, recorded_dice, monkeypatch, counter):
    session, attacker, combat, _, _, ally = shield_battle
    play, ai, decision = await prepare(client, db_session, shield_battle, combat_turn_intent,
        monkeypatch, 'counter' if counter else 'decline')
    queue, rolls = recorded_dice
    queue(d20=[6], damage=[4, 3])
    opened = await play('/ai-turn', ai, 'open-move')
    release = choice(attacker, combat, opened['reaction_prompt'])
    missed = await play('/reaction', release, 'release')
    assert missed['reaction_prompt']['trigger'] == 'weapon_attack_roll'
    assert missed['reaction_prompt']['attack_result']['attack_total'] == 13
    assert rolls == [(20, 6)]
    precision = choice(attacker, combat, missed['reaction_prompt'], 'precision_attack')
    waiting = await play('/reaction', precision, 'precision')
    assert waiting.get('pending_counterspell') and waiting.get('pending_movement'), waiting
    assert waiting['reaction_prompt']['trigger'] == 'spell_cast'
    assert await play('/reaction', precision, 'precision-waiting-retry') == waiting
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(attacker)
    assert combat.entity_positions['target'] == opened['entity_positions']['target']
    live = session.game_state['enemies'][0]
    assert live['hp_current'] == 100 and live['spell_slots'] == {'1st': 0}
    assert attacker.class_resources['superiority_dice_remaining'] == 2
    assert rolls == [(20, 6), (10, 4), (8, 3)]

    child = spell_choice(ally, combat, waiting['reaction_prompt'], 'counterspell' if counter else 'decline',
        **({'spell_slot_level': 3} if counter else {}))
    resolved = await play('/reaction', child, 'counter-decision')
    assert resolved['reaction_effect']['counterspelled'] is counter
    assert not resolved['pending_movement'] and not resolved['pending_counterspell']
    terminal = await play('/ai-turn', ai, 'completed-move')
    ready, = terminal['ready_action_results']
    attack = ready['attack_result']
    assert attack['d20'] == 6 and attack['precision_attack']['roll'] == 4 and attack['attack_total'] == 17
    assert attack['hit'] is counter and attack['target_ac'] == (15 if counter else 20)
    assert ready['damage'] == (6 if counter else 0)
    assert ready['reaction_effect']['type'] == 'shield' and ready['reaction_effect']['counterspelled'] is counter
    if counter:
        assert ready['damage_roll']['rolls'] == [3]
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(attacker)
    await db_session.refresh(ally)
    live = session.game_state['enemies'][0]
    assert live['hp_current'] == (94 if counter else 100) and live['spell_slots'] == {'1st': 0}
    assert ('shield_spell' in live['conditions']) is (not counter)
    assert combat.entity_positions['target'] == {'x': 6, 'y': 5}
    assert combat.turn_states['target']['movement_used'] == 2
    assert attacker.class_resources['superiority_dice_remaining'] == 2
    assert ally.spell_slots == {'3rd': 0 if counter else 1}
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert await play('/ai-turn', ai, 'completed-move-retry') == terminal
    for label, command in [('release', release), ('precision', precision), ('counter', child)]:
        receipt = await play('/reaction', command, f'{label}-terminal-retry')
        assert not receipt['pending_movement'] and not receipt['pending_counterspell']
        assert await play('/reaction', command, f'{label}-terminal-retry-again') == receipt
    assert rolls == [(20, 6), (10, 4), (8, 3)] and decision.await_count == 1


async def test_countered_enemy_shield_restores_ready_hit_maneuver(client, db_session, shield_battle,
        combat_turn_intent, recorded_dice, monkeypatch):
    session, attacker, combat, _, _, ally = shield_battle
    play, ai, decision = await prepare(client, db_session, shield_battle, combat_turn_intent, monkeypatch, 'trip')
    queue, rolls = recorded_dice
    queue(d20=[10, 20], damage=[3, 2])
    opened = await play('/ai-turn', ai, 'open-move')
    release = choice(attacker, combat, opened['reaction_prompt'])
    waiting = await play('/reaction', release, 'release')
    assert waiting.get('pending_counterspell') and waiting.get('pending_movement'), waiting
    assert waiting['reaction_prompt']['trigger'] == 'spell_cast'
    child = spell_choice(ally, combat, waiting['reaction_prompt'], 'counterspell', spell_slot_level=3)
    countered = await play('/reaction', child, 'counter-decision')
    assert countered['pending_movement'] and not countered['pending_counterspell']
    assert countered['reaction_effect']['counterspelled']
    prompt = countered['reaction_prompt']
    assert prompt['trigger'] == 'weapon_attack_roll' and prompt['maneuver_stage'] == 'hit'
    assert {entry['type'] for entry in prompt['options']} == {'trip_attack'}
    assert prompt['attack_result']['d20'] == 10 and prompt['attack_result']['hit']
    await db_session.refresh(attacker)
    await db_session.refresh(session)
    assert attacker.class_resources['superiority_dice_remaining'] == 3
    assert session.game_state['enemies'][0]['hp_current'] == 100 and rolls == [(20, 10), (8, 3)]

    trip = choice(attacker, combat, prompt, 'trip_attack')
    complete = await play('/reaction', trip, 'trip-choice')
    assert not complete['pending_movement'] and not complete.get('pending_counterspell')
    terminal = await play('/ai-turn', ai, 'completed-move')
    ready, = terminal['ready_action_results']
    assert ready['attack_result']['d20'] == 10 and ready['attack_result']['attack_total'] == 17
    assert ready['damage'] == 8 and ready['damage_roll']['rolls'] == [3]
    assert ready['maneuver']['name'] == 'trip' and ready['maneuver_damage']['rolls'] == [2]
    assert ready['reaction_effect']['type'] == 'shield' and ready['reaction_effect']['counterspelled']
    await db_session.refresh(attacker)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert attacker.class_resources['superiority_dice_remaining'] == 2
    assert session.game_state['enemies'][0]['hp_current'] == 92
    assert combat.entity_positions['target'] == {'x': 6, 'y': 5}
    assert await play('/ai-turn', ai, 'completed-move-retry') == terminal
    for label, command in [('release', release), ('counter', child), ('trip', trip)]:
        receipt = await play('/reaction', command, f'{label}-terminal-retry')
        assert not receipt['pending_movement'] and not receipt.get('pending_counterspell')
        assert await play('/reaction', command, f'{label}-terminal-retry-again') == receipt
    assert rolls == [(20, 10), (8, 3), (20, 20), (10, 2)] and decision.await_count == 1
