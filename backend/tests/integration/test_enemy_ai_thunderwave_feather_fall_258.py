"""Prove the original AI turn survives displaced enemies' Feather Fall."""
from copy import deepcopy

import pytest

from services.combat_fall_move_service import is_falling_under_protection
from services.combat_turn_state_service import get_turn_state
from tests.integration.test_enemy_thunderwave_feather_fall_256 import (
    FALL_DICE, FALL_ENTRY, WAVE_DICE, _enemy, _original_wave, _prepare, _state,
)
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_thunderwave_feather_fall_174 import (
    assert_public_response, persisted, replay_exact, rows_by_id, thunder_ledge, upload_env,
)
from tests.integration.test_thunderwave_sequential_falls_245 import (
    SECOND_EDGE, SECOND_ORIGIN, delegated_cast, second_authored_drop,
)


pytestmark = [pytest.mark.integration, pytest.mark.parametrize('thunder_ledge', ['no_caster'], indirect=True)]


async def _observer_prompt(client, battle, enemy_id):
    for headers in (battle.host, battle.guest):
        result = await client.get(battle.url, headers=headers)
        assert result.status_code == 200, result.text
        board = result.json()
        assert_public_response(board)
        prompt = board['turn_states'][battle.rescuer.id].get('pending_spell_reaction')
        if headers == battle.host:
            assert not prompt
    assert prompt['trigger'] == 'spell_cast' and prompt['spell_name'] == '羽落术'
    assert prompt['caster_id'] == enemy_id
    assert any(option['type'] == 'counterspell' and option['target_id'] == enemy_id
        for option in prompt['options'])
    return prompt


def _terminal_push(battle, result, *, falls):
    assert not result.get('pending_movement') and not result.get('pending_counterspell')
    push = _original_wave(battle, result)['forced_movement']
    assert push['path'] == [FALL_ENTRY] and push['distance_ft'] == 5 and push['requested_distance_ft'] == 10
    assert push['to'] == {**FALL_ENTRY, 'z': 0 if falls else 20}
    fall, = push['hazards']
    if falls:
        assert fall['rolled_damage'] == 7 and fall['final_damage'] == 7
    else:
        assert fall['protected'] and fall['final_damage'] == 0


@pytest.mark.parametrize('first,second', [(0, 0), (1, 1), (0, 1)],
    ids=['empty-control', 'lowest-first-level', 'second-level-fallback'])
async def test_ai_thunderwave_enemy_fall_keeps_one_paid_turn(
        client, db_session, thunder_ledge, monkeypatch, first, second):
    battle = thunder_ledge
    slots = {'1st': first, '2nd': second}
    before = await _prepare(db_session, battle, slots)
    path, command, opening, planner = await delegated_cast(client, db_session, battle, monkeypatch)
    settled = await persisted(db_session, battle)
    paid = bool(first or second)
    if paid:
        slots['1st' if first else '2nd'] -= 1
    _state(battle, hp=88 if paid else 81, height=20 if paid else 0, slots=slots,
        reaction_spent=paid, protected=paid)
    _terminal_push(battle, opening, falls=not paid)
    if paid:
        assert await replay_exact(client, battle, 'ai-wave-immediate-terminal', path, battle.host, command) == opening
    else:
        retry = await client.post(battle.url + path, headers=battle.host, json=command)
        if retry.status_code == 200:
            assert retry.json() == opening
        else:
            assert retry.status_code == 409 and 'AI turn token is stale' in retry.json()['detail']
    assert await persisted(db_session, battle) == settled
    planner.assert_awaited_once()
    assert battle.rolls[before:] == WAVE_DICE + ([] if paid else FALL_DICE)
    assert list(battle.queues[6]) == ([3, 4] if paid else [])


@pytest.mark.parametrize('kind', ['decline', 'counterspell'])
async def test_ai_thunderwave_enemy_fall_observer_resumes_the_paid_cast(
        client, db_session, thunder_ledge, monkeypatch, kind):
    battle = thunder_ledge
    before = await _prepare(db_session, battle, {'1st': 1, '2nd': 1}, observer=True)
    path, command, opening, planner = await delegated_cast(client, db_session, battle, monkeypatch)
    waiting = await persisted(db_session, battle)
    assert opening['pending_movement'] and opening.get('pending_counterspell'), opening
    assert not opening.get('reaction_prompt'), opening
    push = _original_wave(battle, opening)['forced_movement']
    assert push['path'] == [FALL_ENTRY] and push['to'] == FALL_ENTRY and push['distance_ft'] == 5
    _state(battle, hp=88, height=20, slots={'1st': 0, '2nd': 1}, reaction_spent=True, protected=False)
    assert battle.rolls[before:] == WAVE_DICE and battle.rescuer.spell_slots == {'3rd': 1}
    prompt = await _observer_prompt(client, battle, battle.enemies['later-guard'])
    counters = kind == 'counterspell'
    answer = choice(battle.rescuer, battle.combat, prompt, kind, **({'spell_slot_level': 3} if counters else {}))

    forbidden = await client.post(battle.url + '/reaction', headers=battle.host, json=answer)
    assert forbidden.status_code == 403, forbidden.text
    wrong_target = await client.post(battle.url + '/reaction', headers=battle.guest,
        json={**answer, 'target_id': battle.enemies['sentry']})
    assert wrong_target.status_code == 409, wrong_target.text
    denied_turn = await client.post(battle.url + path, headers=battle.guest, json=command)
    assert denied_turn.status_code == 403, denied_turn.text
    assert await replay_exact(client, battle, 'ai-wave-first-wait', path, battle.host, command) == opening
    assert await persisted(db_session, battle) == waiting

    reply = await client.post(battle.url + '/reaction', headers=battle.guest, json=answer)
    assert reply.status_code == 200, reply.text
    decision = reply.json()
    assert_public_response(decision)
    assert not decision.get('pending_movement') and not decision.get('pending_counterspell')
    settled = await persisted(db_session, battle)
    _state(battle, hp=81 if counters else 88, height=0 if counters else 20, slots={'1st': 0, '2nd': 1},
        reaction_spent=True, protected=not counters)
    assert battle.rescuer.spell_slots == {'3rd': int(not counters)}
    assert bool(get_turn_state(battle.combat, battle.rescuer.id).get('reaction_used')) is counters
    terminal = await replay_exact(client, battle, 'ai-wave-observer-terminal', path, battle.host, command)
    _terminal_push(battle, terminal, falls=counters)
    assert decision['target_results'] == terminal['target_results']
    assert await replay_exact(client, battle, 'ai-wave-observer-replay', '/reaction', battle.guest, answer) == decision
    assert await persisted(db_session, battle) == settled
    planner.assert_awaited_once()
    assert battle.rolls[before:] == WAVE_DICE + (FALL_DICE if counters else [])


async def test_ai_thunderwave_keeps_the_same_turn_across_two_displaced_enemy_fall_windows(
        client, db_session, thunder_ledge, monkeypatch):
    battle = thunder_ledge
    before = await _prepare(db_session, battle, {'1st': 1}, observer=True)
    first, second = battle.enemies['sentry'], battle.enemies['later-guard']
    world = deepcopy(battle.session.game_state)
    enemy = next(row for row in world['enemies'] if row['id'] == first)
    enemy.update(char_class='Wizard', level=5, known_spells=['Feather Fall'], prepared_spells=['Feather Fall'],
        spell_slots={'1st': 1}, equipment={'gear': ['Small Feather']})
    battle.session.game_state = world
    battle.combat.entity_positions = {**battle.combat.entity_positions, first: SECOND_ORIGIN.copy()}
    assert battle.combat.grid_data['_authored_fall_cells']['6_4']['fall_from_z_ft'] == 20
    battle.queues[20].clear()
    battle.queues[20].extend([3, 2])
    battle.queues[6].extend([1, 2])
    await db_session.commit()

    path, command, opening, planner = await delegated_cast(client, db_session, battle, monkeypatch)
    assert opening['pending_movement'] and opening['pending_counterspell']
    await persisted(db_session, battle)
    assert [(row['target_id'], row['save']['d20'], row['damage']) for row in opening['target_results']] == [
        (first, 3, 12), (second, 2, 12)]
    assert battle.combat.entity_positions[first] == SECOND_EDGE
    assert battle.combat.entity_positions[second] == {'x': 4, 'y': 5, 'z': 20}
    assert [_enemy(battle, name)['hp_current'] for name in ('sentry', 'later-guard')] == [88, 88]
    assert [_enemy(battle, name)['spell_slots']['1st'] for name in ('sentry', 'later-guard')] == [0, 1]
    assert battle.rolls[before:] == [(20, 3), (20, 2), (8, 5), (8, 7)]

    first_prompt = await _observer_prompt(client, battle, first)
    decline = choice(battle.rescuer, battle.combat, first_prompt, 'decline')
    reply = await client.post(battle.url + '/reaction', headers=battle.guest, json=decline)
    assert reply.status_code == 200, reply.text
    next_wait = reply.json()
    assert next_wait['pending_movement'] and next_wait['pending_counterspell']
    waiting = await persisted(db_session, battle)
    assert battle.rescuer.spell_slots == {'3rd': 1}
    assert is_falling_under_protection(battle.session, battle.combat, first)
    assert battle.combat.entity_positions[second] == FALL_ENTRY
    assert [_enemy(battle, name)['spell_slots']['1st'] for name in ('sentry', 'later-guard')] == [0, 0]
    second_prompt = await _observer_prompt(client, battle, second)
    assert second_prompt['pending_reaction_id'] != first_prompt['pending_reaction_id']
    replay = await replay_exact(client, battle, 'ai-wave-second-wait', path, battle.host, command)
    assert replay['pending_movement'] and replay['pending_counterspell']
    assert replay['target_results'] == next_wait['target_results']
    assert await replay_exact(client, battle, 'ai-wave-first-decline', '/reaction', battle.guest, decline) == next_wait
    assert await persisted(db_session, battle) == waiting

    counter = choice(battle.rescuer, battle.combat, second_prompt, 'counterspell', spell_slot_level=3)
    final = await client.post(battle.url + '/reaction', headers=battle.guest, json=counter)
    assert final.status_code == 200, final.text
    decision = final.json()
    assert await replay_exact(client, battle, 'ai-wave-second-counter', '/reaction', battle.guest, counter) == decision
    settled = await persisted(db_session, battle)
    terminal = await replay_exact(client, battle, 'ai-wave-two-falls-terminal', path, battle.host, command)
    assert not terminal.get('pending_movement') and not terminal.get('pending_counterspell')
    assert terminal['target_results'] == decision['target_results']
    rows = rows_by_id(terminal)
    assert rows[first]['forced_movement']['path'] == [SECOND_EDGE]
    assert rows[second]['forced_movement']['path'] == [FALL_ENTRY]
    assert battle.combat.entity_positions[first] == SECOND_EDGE
    assert battle.combat.entity_positions[second] == {**FALL_ENTRY, 'z': 0}
    assert [_enemy(battle, name)['hp_current'] for name in ('sentry', 'later-guard')] == [88, 81]
    assert battle.hero.spell_slots == {'1st': 2} and battle.rescuer.spell_slots == {'3rd': 0}
    assert battle.rolls[before:] == [(20, 3), (20, 2), (8, 5), (8, 7), *FALL_DICE]
    assert list(battle.queues[6]) == [1, 2]
    planner.assert_awaited_once()
    assert await persisted(db_session, battle) == settled
