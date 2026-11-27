"""Exercise a human's original move through an already-paid NPC Ready Thunderwave."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_area_cast_service import capture_area_cast
from services.combat_death_save_service import turn_token
from services.combat_fall_move_service import is_falling_under_protection
from services.combat_ready_action_service import build_ready_spell_payload
from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
from services.combat_turn_state_service import get_turn_state
from services.spell_service import spell_service
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_thunderwave_feather_fall_174 import (
    assert_public_response, persisted, replay_exact, rows_by_id, thunder_ledge, upload_env,
)
from tests.integration.test_thunderwave_sequential_falls_245 import (
    FIRST_EDGE, SECOND_EDGE, SECOND_ORIGIN, second_authored_drop,
)


pytestmark = [pytest.mark.integration, pytest.mark.parametrize('thunder_ledge', ['no_caster'], indirect=True)]
MOVE_ENTRY = {'x': 2, 'y': 3, 'z': 20}
MOVE_END = {'x': 2, 'y': 2, 'z': 20}
FALL_ORIGIN = {'x': 4, 'y': 5, 'z': 20}
WAVE_DICE = [(20, 2), (8, 5), (8, 7)]
FALL_DICE = [(6, 3), (6, 4)]


async def _request(client, battle, path, headers, payload=None, *, status=200):
    if payload is None:
        response = await client.get(battle.url + path, headers=headers)
    else:
        response = await client.post(battle.url + path, headers=headers, json=payload)
    assert response.status_code == status, response.text
    result = response.json()
    if status == 200:
        assert_public_response(result)
    return result


def _enemy(battle, name):
    return next(row for row in battle.session.game_state['enemies'] if row['id'] == battle.enemies[name])


def _give_feather_fall(enemy, slots):
    enemy.update(char_class='Wizard', level=5, known_spells=['Feather Fall'], prepared_spells=['Feather Fall'],
        spell_slots=slots.copy(), equipment={'gear': ['Small Feather']})


async def _stage_ready_wave(db, battle, slots, *, observer=False, second_foe=False):
    caster_id, target_id = battle.enemies['sentry'], battle.enemies['later-guard']
    world = deepcopy(battle.session.game_state)
    enemies = {row['id']: row for row in world['enemies']}
    caster = enemies[caster_id]
    wave = '雷鸣波'
    derived = {**(caster.get('derived') or {}), 'spell_save_dc': 15}
    caster.update(known_spells=[wave], level=5, spell_slots={'1st': 1}, derived=derived,
        concentration=build_ready_spell_concentration_name(wave))
    _give_feather_fall(enemies[target_id], slots)
    battle.session.game_state = world
    ready = build_ready_spell_payload(actor_id=caster_id, actor_name=caster['name'], target_id=battle.hero.id,
        target_name=battle.hero.name, spell_name=wave, spell_level=1, trigger_match='any_movement',
        slot_already_consumed=True, slot_key='1st', slots_remaining=1)
    ready.update(area_spell_policy=1, aoe_direction='1_0', area_include_origin=False,
        area_face_offset_ft=0, area_cast_snapshot=capture_area_cast(caster, spell_service.get(wave), 1, derived))
    battle.combat.turn_states = {
        **battle.combat.turn_states, caster_id: {'action_used': True, 'ready_action': ready},
    }
    positions = {**battle.combat.entity_positions, battle.hero.id: {'x': 2, 'y': 4, 'z': 20},
        battle.victim.id: {'x': 2, 'y': 6, 'z': 20}, battle.rescuer.id: {'x': 2, 'y': 5, 'z': 20},
        caster_id: {'x': 3, 'y': 5, 'z': 20}, target_id: FALL_ORIGIN.copy()}
    saves = [2]
    if observer:
        battle.rescuer.level = 5
        battle.rescuer.known_spells = battle.rescuer.prepared_spells = ['Counterspell']
        battle.rescuer.spell_slots = {'3rd': 1}
        positions[battle.rescuer.id] = {'x': 16, 'y': 5, 'z': 20}
    if second_foe:
        second_id = battle.enemies['below-guard']
        _give_feather_fall(enemies[second_id], {'1st': 1})
        positions[second_id] = SECOND_ORIGIN.copy()
        saves.append(3)
        battle.queues[6].extend([1, 2])
        assert battle.combat.grid_data['_authored_fall_cells']['6_4']['fall_from_z_ft'] == 20
    battle.combat.entity_positions = positions
    battle.queues[20].clear()
    battle.queues[20].extend(saves)
    await db.commit()
    return len(battle.rolls)


async def _trigger_move(client, battle):
    move = {'entity_id': battle.hero.id, 'combat_id': battle.combat.id, 'to_x': MOVE_END['x'],
        'to_y': MOVE_END['y'], 'expected_turn_token': turn_token(battle.combat), 'request_id': str(uuid4())}
    return move, await _request(client, battle, '/move', battle.host, move)


def _wave_results(battle, response, *, waiting, second_foe=False):
    assert response['pending_movement'] is waiting
    assert bool(response.get('pending_counterspell')) is waiting
    assert response['movement_used'] == (1 if waiting else 2)
    assert response['entity_positions'][battle.hero.id] == (MOVE_ENTRY if waiting else MOVE_END)
    wave, = response['ready_action_results']
    assert wave['actor_id'] == battle.enemies['sentry']
    assert bool(wave.get('awaiting_damage')) is waiting
    rows = rows_by_id(wave)
    expected = [(battle.enemies['later-guard'], 2)]
    if second_foe:
        expected.append((battle.enemies['below-guard'], 3))
    assert list(rows) == [identity for identity, _ in expected]
    for identity, d20 in expected:
        row = rows[identity]
        assert (row['save']['ability'], row['save']['d20'], row['save']['success'], row['damage']) == (
            'con', d20, False, 12)
    return rows


def _pull_apart_resources(battle):
    caster_id = battle.enemies['sentry']
    caster = _enemy(battle, 'sentry')
    turn = get_turn_state(battle.combat, caster_id)
    assert caster['spell_slots'] == {'1st': 1} and caster.get('concentration') is None
    assert turn['action_used'] and turn['reaction_used'] and not turn.get('ready_action')
    assert battle.hero.spell_slots == {'1st': 3}


def _assert_fallen(battle, slots, *, hp, height, reacted, protected, name='later-guard', edge=FIRST_EDGE):
    enemy_id = battle.enemies[name]
    enemy = _enemy(battle, name)
    assert (enemy['hp_current'], enemy['spell_slots']) == (hp, slots)
    assert battle.combat.entity_positions[enemy_id] == {**edge, 'z': height}
    assert bool(get_turn_state(battle.combat, enemy_id).get('reaction_used')) is reacted
    assert is_falling_under_protection(battle.session, battle.combat, enemy_id) is protected
    assert ('prone' in (enemy.get('conditions') or [])) == (height == 0)


def _assert_push(row, *, edge=FIRST_EDGE, lands=False):
    push = row['forced_movement']
    assert push['path'] == [edge] and push['distance_ft'] == 5 and push['requested_distance_ft'] == 10
    assert push['to'] == {**edge, 'z': 0 if lands else 20}
    if lands:
        fall, = push['hazards']
        assert fall['trigger'] == 'fall_damage' and fall['rolled_damage'] == fall['final_damage'] == 7


async def _observer_prompt(client, battle, *, name='later-guard'):
    host_view = await _request(client, battle, '', battle.host)
    assert not host_view['turn_states'][battle.rescuer.id].get('pending_spell_reaction')
    guest_view = await _request(client, battle, '', battle.guest)
    prompt = guest_view['turn_states'][battle.rescuer.id]['pending_spell_reaction']
    assert prompt['trigger'] == 'spell_cast' and prompt['spell_name'] == '羽落术'
    assert prompt['caster_id'] == battle.enemies[name]
    assert any(item['type'] == 'counterspell' and item['target_id'] == prompt['caster_id']
        for item in prompt['options'])
    return prompt


@pytest.mark.parametrize('first,second', [(0, 0), (1, 1), (0, 1)],
    ids=['exhausted-control', 'lowest-first-level', 'second-level-fallback'])
async def test_npc_ready_wave_fall_pays_only_the_falling_creatures_lowest_slot(
        client, db_session, thunder_ledge, first, second):
    battle = thunder_ledge
    slots = {'1st': first, '2nd': second}
    before = await _stage_ready_wave(db_session, battle, slots)
    move, opened = await _trigger_move(client, battle)
    settled = await persisted(db_session, battle)
    paid = bool(first or second)
    if paid:
        slots['1st' if first else '2nd'] -= 1
    _pull_apart_resources(battle)
    _assert_fallen(battle, slots, hp=88 if paid else 81, height=20 if paid else 0,
        reacted=paid, protected=paid)
    rows = _wave_results(battle, opened, waiting=False)
    _assert_push(rows[battle.enemies['later-guard']], lands=not paid)
    assert await replay_exact(client, battle, 'npc-ready-wave-move', '/move', battle.host, move) == opened
    assert await persisted(db_session, battle) == settled
    assert battle.rolls[before:] == WAVE_DICE + ([] if paid else FALL_DICE)
    assert list(battle.queues[6]) == ([3, 4] if paid else [])


@pytest.mark.parametrize('kind', ['decline', 'counterspell'])
async def test_npc_ready_wave_fall_observer_resumes_the_paid_movement(
        client, db_session, thunder_ledge, kind):
    battle = thunder_ledge
    slots = {'1st': 0, '2nd': 1}
    before = await _stage_ready_wave(db_session, battle, {'1st': 1, '2nd': 1}, observer=True)
    move, opening = await _trigger_move(client, battle)
    waiting = await persisted(db_session, battle)
    rows = _wave_results(battle, opening, waiting=True)
    _assert_push(rows[battle.enemies['later-guard']])
    _pull_apart_resources(battle)
    _assert_fallen(battle, slots, hp=88, height=20, reacted=True, protected=False)
    assert battle.rescuer.spell_slots == {'3rd': 1} and battle.rolls[before:] == WAVE_DICE
    prompt = await _observer_prompt(client, battle)
    counters = kind == 'counterspell'
    answer = choice(battle.rescuer, battle.combat, prompt, kind, **({'spell_slot_level': 3} if counters else {}))
    await _request(client, battle, '/reaction', battle.host, answer, status=403)
    await _request(client, battle, '/reaction', battle.guest, {**answer, 'target_id': battle.enemies['sentry']}, status=409)
    assert await replay_exact(client, battle, 'npc-ready-wave-original-wait', '/move', battle.host, move) == opening
    assert await persisted(db_session, battle) == waiting

    decision = await _request(client, battle, '/reaction', battle.guest, answer)
    assert not decision.get('pending_movement') and not decision.get('pending_counterspell')
    settled = await persisted(db_session, battle)
    terminal = await replay_exact(client, battle, 'npc-ready-wave-settled-move', '/move', battle.host, move)
    rows = _wave_results(battle, terminal, waiting=False)
    _assert_push(rows[battle.enemies['later-guard']], lands=counters)
    _pull_apart_resources(battle)
    _assert_fallen(battle, slots, hp=81 if counters else 88, height=0 if counters else 20,
        reacted=True, protected=not counters)
    assert battle.rescuer.spell_slots == {'3rd': int(not counters)}
    assert bool(get_turn_state(battle.combat, battle.rescuer.id).get('reaction_used')) is counters
    assert await replay_exact(client, battle, 'npc-ready-wave-observer-replay', '/reaction', battle.guest, answer) == decision
    assert await persisted(db_session, battle) == settled
    assert battle.rolls[before:] == WAVE_DICE + (FALL_DICE if counters else [])


async def test_npc_ready_wave_two_paid_falls_keep_one_human_move_paused(
        client, db_session, thunder_ledge):
    battle = thunder_ledge
    first, second = battle.enemies['later-guard'], battle.enemies['below-guard']
    before = await _stage_ready_wave(db_session, battle, {'1st': 1}, observer=True, second_foe=True)
    move, opening = await _trigger_move(client, battle)
    await persisted(db_session, battle)
    rows = _wave_results(battle, opening, waiting=True, second_foe=True)
    _assert_push(rows[first])
    assert battle.combat.entity_positions[second] == SECOND_ORIGIN
    assert [_enemy(battle, name)['hp_current'] for name in ('later-guard', 'below-guard')] == [88, 88]
    assert [_enemy(battle, name)['spell_slots']['1st'] for name in ('later-guard', 'below-guard')] == [0, 1]
    first_prompt = await _observer_prompt(client, battle)
    decline = choice(battle.rescuer, battle.combat, first_prompt, 'decline')
    resumed = await _request(client, battle, '/reaction', battle.guest, decline)
    assert resumed['pending_movement'] and resumed['pending_counterspell']
    await persisted(db_session, battle)
    waiting = await replay_exact(client, battle, 'npc-ready-wave-second-wait', '/move', battle.host, move)
    rows = _wave_results(battle, waiting, waiting=True, second_foe=True)
    _assert_push(rows[second], edge=SECOND_EDGE)
    assert is_falling_under_protection(battle.session, battle.combat, first)
    assert not is_falling_under_protection(battle.session, battle.combat, second)
    second_prompt = await _observer_prompt(client, battle, name='below-guard')
    assert second_prompt['pending_reaction_id'] != first_prompt['pending_reaction_id']
    assert await replay_exact(client, battle, 'first-decline-while-second-waits',
        '/reaction', battle.guest, decline) == resumed

    counter = choice(battle.rescuer, battle.combat, second_prompt, 'counterspell', spell_slot_level=3)
    decision = await _request(client, battle, '/reaction', battle.guest, counter)
    settled = await persisted(db_session, battle)
    assert not decision.get('pending_movement') and not decision.get('pending_counterspell')
    earlier = await replay_exact(client, battle, 'first-decline-after-both', '/reaction', battle.guest, decline)
    assert not earlier.get('pending_movement') and not earlier.get('pending_counterspell')
    assert await replay_exact(client, battle, 'second-enemy-counter', '/reaction', battle.guest, counter) == decision
    terminal = await replay_exact(client, battle, 'one-move-after-two-falls', '/move', battle.host, move)
    rows = _wave_results(battle, terminal, waiting=False, second_foe=True)
    _assert_push(rows[first])
    _assert_push(rows[second], edge=SECOND_EDGE, lands=True)
    _assert_fallen(battle, {'1st': 0}, hp=88, height=20, reacted=True, protected=True)
    _assert_fallen(battle, {'1st': 0}, hp=81, height=0, reacted=True, protected=False,
        name='below-guard', edge=SECOND_EDGE)
    _pull_apart_resources(battle)
    assert battle.rescuer.spell_slots == {'3rd': 0}
    assert battle.rolls[before:] == [(20, 2), (20, 3), (8, 5), (8, 7), *FALL_DICE]
    assert list(battle.queues[6]) == [1, 2]
    assert await persisted(db_session, battle) == settled
