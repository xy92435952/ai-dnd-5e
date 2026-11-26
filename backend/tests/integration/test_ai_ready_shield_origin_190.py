"""Original AI route and Shield receipts for a Ready action released under AI control."""
from uuid import uuid4

import pytest

from api.combat.schemas import MoveRequest
from services.character_control_service import set_character_control
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_evasive_service import move_command_payload
from services.combat_movement_frame_service import movement_frame
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import (
    configure_ready, recorded_dice, request, saved, shield_battle, spell_battle,  # noqa: F401
)


@pytest.mark.parametrize('mode', ['counter', 'decline', 'automatic'])
async def test_ai_movement_recovers_same_enemy_ready_shield(client, db_session, shield_battle,
        combat_turn_intent, recorded_dice, monkeypatch, mode):
    session, attacker, combat, headers, _, ally = shield_battle
    url, ai, _, decision = await configure_ready(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, mode)
    set_character_control(session, attacker, user_id=None)
    await db_session.commit()

    set_dice, rolls = recorded_dice
    set_dice(d20=[10], damage=[3])
    first = await request(client, f'{mode}-first-ai', url + '/ai-turn', headers, ai)
    first_state = await saved(db_session, session, combat, attacker, ally)
    original_attack, = first['ready_action_results']
    assert rolls == [(20, 10), (8, 3)] and decision.await_count == 1
    assert original_attack['attack_result']['attack_total'] == 17
    if mode == 'automatic':
        assert not first.get('pending_movement') and first['reaction_prompt'] is None
        assert first['next_turn_index'] == 0
        final = first
    else:
        assert first['pending_movement'] and first['pending_counterspell'], first
        assert first['pending_save'] and first['pending_defense']
        assert first['next_turn_index'] == 2 and first['current_entity_id'] in {'target', None}
        assert first_state['enemy']['spell_slots'] == {'1st': 0}
        assert first_state['enemy']['hp_current'] == 100
        assert first_state['turns']['target']['reaction_used']
        assert first_state['turns'][attacker.id]['reaction_used']
        assert not first_state['turns'][ally.id]['reaction_used'] and first_state['ally_slots'] == {'3rd': 1}
        assert 'shield_spell' not in first_state['enemy']['conditions']
        assert first_state['positions']['target'] == {'x': 6, 'y': 5}
        assert first_state['turns']['target']['movement_used'] == 2
        frame = movement_frame(combat, 'target', 0)
        original_move = MoveRequest(**frame['request'])
        saved_request_id = first_state['turns']['target']['ai_attack_continuation']['movement']['request_id']
        assert original_move.request_id == saved_request_id and original_move.entity_id == 'target'
        assert original_move.combat_id == ai['combat_id'] and original_move.expected_turn_token == ai['expected_turn_token']
        assert original_move.request_id not in str(first)
        original_key = f'move:{original_move.request_id}'
        receipt = combat_receipt(session, original_key)
        assert receipt.actor_character_id == 'target' and receipt.combat_id == combat.id
        assert receipt.fingerprint == combat_command_fingerprint(move_command_payload(original_move))
        assert receipt.response['pending_movement'] and receipt.response['pending_counterspell']
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert [origin['key'] for origin in window.cast_state['movement_receipts']] == [original_key]

        prompt = first['reaction_prompt']
        assert prompt['pending_reaction_id'] == window.reaction_id and prompt['instant_spell_id'] == window.pending_spell_id
        exact_wait = await request(client, f'{mode}-replay-waiting-ai', url + '/ai-turn', headers, ai)
        assert exact_wait == first
        assert await request(client, f'{mode}-repeat-waiting-ai', url + '/ai-turn', headers, ai) == exact_wait
        await request(client, f'{mode}-stale-ai-turn', url + '/ai-turn', headers,
            {**ai, 'expected_turn_token': '91:2:target'}, status=409)
        await request(client, f'{mode}-wrong-ai-combat', url + '/ai-turn', headers,
            {**ai, 'combat_id': str(uuid4())}, status=409)
        assert await saved(db_session, session, combat, attacker, ally) == first_state

        child = counter_choice(ally, combat, prompt, 'counterspell' if mode == 'counter' else 'decline',
            **({'spell_slot_level': 3} if mode == 'counter' else {}))
        if mode == 'counter':
            issued = read_gameplay_state(session)
            issued.adjudication.combat_commands[original_key].fingerprint = '0' * 64
            write_gameplay_state(session, issued)
            await db_session.commit()
            corrupted = await saved(db_session, session, combat, attacker, ally)
            for route, command in [('ai-turn', ai), ('reaction', child)]:
                await request(client, f'{mode}-stale-move-{route}', f'{url}/{route}', headers,
                    command, status=409)
            assert await saved(db_session, session, combat, attacker, ally) == corrupted
            issued = read_gameplay_state(session)
            issued.adjudication.combat_commands[original_key].fingerprint = receipt.fingerprint
            write_gameplay_state(session, issued)
            await db_session.commit()
        child_result = await request(client, f'{mode}-child', url + '/reaction', headers, child)
        assert child_result['reaction_effect']['counterspelled'] is (mode == 'counter')
        assert not child_result.get('pending_counterspell') and not child_result.get('pending_movement')
        after_child = await saved(db_session, session, combat, attacker, ally)
        assert await request(client, f'{mode}-replay-child', url + '/reaction', headers, child) == child_result
        assert await saved(db_session, session, combat, attacker, ally) == after_child
        closed = combat_receipt(session, original_key)
        assert closed.fingerprint == receipt.fingerprint and not closed.response['pending_movement']
        assert closed.response['ready_action_results'][0]['attack_result']['d20'] == 10
        final = await request(client, f'{mode}-final-original-ai', url + '/ai-turn', headers, ai)
        assert final['next_turn_index'] == 0 and final['reaction_prompt'] is None

    hit = mode == 'counter'
    ready, = final['ready_action_results']
    assert ready['attack_result']['d20'] == 10 and ready['attack_result']['attack_total'] == 17
    assert ready['attack_result']['hit'] is hit and ready['attack_result']['target_ac'] == (15 if hit else 20)
    assert ready['damage'] == (6 if hit else 0)
    assert ready['reaction_effect']['source'] == 'enemy_ready_weapon'
    terminal = await saved(db_session, session, combat, attacker, ally)
    assert terminal['enemy']['hp_current'] == (94 if hit else 100)
    assert terminal['enemy']['spell_slots'] == {'1st': 0}
    assert ('shield_spell' in terminal['enemy']['conditions']) is not hit
    assert terminal['turns']['target']['movement_used'] == 2
    assert terminal['positions']['target'] == {'x': 6, 'y': 5}
    assert terminal['ally_slots'] == ({} if mode == 'automatic' else {'3rd': int(not hit)})
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert rolls == [(20, 10), (8, 3)] and decision.await_count == 1
    for retry in range(2):
        assert await request(client, f'{mode}-replay-final-ai-{retry}', url + '/ai-turn', headers, ai) == final
    assert await saved(db_session, session, combat, attacker, ally) == terminal

async def test_post_attack_reposition_replays_original_ai_damage_and_shield_wait(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch):
    from copy import deepcopy
    from api.combat import ai_turn_attack

    session, attacker, combat, headers, _, ally = shield_battle
    url, ai, _, decision = await configure_ready(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, 'counter')
    set_character_control(session, attacker, user_id=None)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(tactical_role='skirmisher', actions=[{'name': 'Bow', 'type': 'ranged_attack',
        'attack_bonus': 0, 'damage_dice': '1d4', 'damage_type': 'piercing'}])
    session.game_state = {**session.game_state, 'enemies': enemies}
    origin = {'x': 8, 'y': 5}
    combat.entity_positions = {**combat.entity_positions, attacker.id: {'x': 10, 'y': 5}}
    before_hp = ally.hp_current
    await db_session.commit()
    decision.return_value = {'action_type': 'attack', 'target_id': ally.id, 'seed': 'known reposition',
        'reason': 'fixed', '_planned': True, '_destination': origin}
    monkeypatch.setattr(ai_turn_attack, 'choose_skirmisher_reposition',
        lambda **_kwargs: {'from': origin, 'x': 9, 'y': 5, 'steps': 1})
    set_dice, rolls = recorded_dice
    set_dice(d20=[14, 10], damage=[3, 3])

    first = await request(client, 'skirmisher-first-ai', url + '/ai-turn', headers, ai)
    assert first['pending_counterspell'] and first['pending_movement'], first
    assert first['attack_result']['d20'] == 14 and first['damage'] == 3
    assert first['target_id'] == ally.id and first['target_new_hp'] == before_hp - 3
    paid = await saved(db_session, session, combat, attacker, ally)
    assert rolls == [(20, 14), (4, 3), (20, 10), (8, 3)] and decision.await_count == 1
    waiting = await request(client, 'skirmisher-waiting-ai', url + '/ai-turn', headers, ai)
    assert waiting == first
    assert await saved(db_session, session, combat, attacker, ally) == paid
    child = counter_choice(ally, combat, first['reaction_prompt'], 'decline')
    done = await request(client, 'skirmisher-decline-shield', url + '/reaction', headers, child)
    assert not done.get('pending_movement') and not done.get('pending_counterspell')
    final = await request(client, 'skirmisher-resume-original-ai', url + '/ai-turn', headers, ai)
    assert final['damage'] == 3 and final['attack_result']['d20'] == 14
    assert final['ready_action_results'][0]['attack_result']['d20'] == 10
    assert final['ready_action_results'][0]['damage'] == 0 and final['skirmisher_reposition']['steps'] == 1
    assert await request(client, 'skirmisher-terminal-ai-replay', url + '/ai-turn', headers, ai) == final
    await db_session.refresh(ally)
    assert ally.hp_current == before_hp - 3
    assert rolls == [(20, 14), (4, 3), (20, 10), (8, 3)] and decision.await_count == 1
