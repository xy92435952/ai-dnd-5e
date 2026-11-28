"""Native combat commands settle mapped Feather Fall at its one-minute boundary."""
from copy import deepcopy
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import GameLog, Module
from services import ai_combat_agent, combat_feather_fall_expiration_service
from services.combat_command_service import combat_command_fingerprint
from services.combat_death_save_service import turn_token
from services.feather_fall_combat_motion_service import public_combat_feather_fall_rows
from services.feather_fall_motion_service import KEY as MOTION
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import advance_combat_clock, world_tick
from tests.integration.test_boss_feather_fall_179 import (
    enemy, get, native_boss, post, reaction, state, upload_env,  # noqa: F401 - fixtures
)
from tests.integration.test_combat_feather_fall_expiration_181 import check_public, public_expiry_rows
from tests.integration.test_enemy_ally_boss_feather_fall_280 import ALLY, open_action, prepare


pytestmark = [
    pytest.mark.integration,
    pytest.mark.parametrize('native_boss', ['legendary-cast'], indirect=True),
]
LEDGE = (14, 3)
BOSS_DICE = [(6, 6), (6, 6)]


async def set_authored_height(db, battle, height):
    module = await db.get(Module, battle.session.module_id)
    package = deepcopy(module.parsed_content)
    authored, = [cell for cell in package['scenes'][0]['battlefield']['cells']
        if (cell['x'], cell['y']) == LEDGE]
    assert authored['fall_from_z_ft'] == 20 and authored['landing_z_ft'] == 0
    authored['fall_from_z_ft'] = height
    module.parsed_content = package

    grid = deepcopy(battle.combat.grid_data)
    grid['_authored_fall_cells'][f'{LEDGE[0]}_{LEDGE[1]}']['fall_from_z_ft'] = height
    battle.combat.grid_data = grid
    battle.combat.entity_positions = {identity: {**point, 'z': height}
        for identity, point in battle.combat.entity_positions.items()}
    await db.commit()


def descent(battle, target):
    entry, = [row for row in public_combat_feather_fall_rows(battle.session, battle.combat)
        if row['character_id'] == target]
    return entry


def set_rule(monkeypatch, distance_rule):
    monkeypatch.setattr(combat_feather_fall_expiration_service, 'MAPPED_EXPIRATION_DISTANCE_RULE',
        distance_rule, raising=False)


async def stage_clock_before_deadline(db, battle, target, height, *, last_actor):
    """Use the actual clock and descent helper to prepare nine elapsed rounds."""
    start_tick, start_round = world_tick(battle.session), battle.combat.round_number
    dice = list(battle.rolls)
    # The paid authored action already supplied the drop. Nothing attacks again
    # in this fixture, and no new boss option may mask the deadline receipt.
    enemies = deepcopy(battle.session.game_state['enemies'])
    next(row for row in enemies if row['id'] == battle.source_id)['legendary_actions'] = []
    battle.session.game_state = {**battle.session.game_state, 'enemies': enemies}
    for elapsed in range(1, 10):
        previous_round = battle.combat.round_number
        battle.combat.round_number += 1
        await advance_combat_clock(db, battle.session, battle.combat, previous_round=previous_round)
        assert world_tick(battle.session) == start_tick + elapsed
        assert battle.combat.entity_positions[target]['z'] == height - elapsed * 60
        assert descent(battle, target)['protected']
        assert battle.rolls == dice
    assert battle.combat.round_number == start_round + 9
    order = battle.combat.turn_order
    last, = [row for row in order if row['character_id'] == last_actor]
    battle.combat.turn_order = [row for row in order if row['character_id'] != last_actor] + [last]
    battle.combat.current_turn_index = len(order) - 1
    await db.commit()

    view = descent(battle, target)
    assert view['remaining_rounds'] == 1 and view['current_z'] == height - 540
    return start_tick + 10, start_round + 10


@pytest.mark.parametrize(('height', 'rule', 'distance', 'roll'), [
    pytest.param(600, None, None, [], id='exact-deadline-safe'),
    pytest.param(620, None, None, [], id='unselected-distance-rule'),
    pytest.param(620, 'remaining', 20, [3, 4], id='remaining-twenty-feet'),
    pytest.param(620, 'entire', 620, [2] * 20, id='entire-fall-dice-cap'),
    pytest.param(605, 'remaining', 5, [], id='remaining-under-ten-feet'),
    pytest.param(840, 'remaining', 240, [2] * 20, id='remaining-dice-cap'),
])
async def test_native_mapped_enemy_expiration_at_tenth_world_tick(
        client, db_session, native_boss, monkeypatch, height, rule, distance, roll):
    b = native_boss
    set_rule(monkeypatch, rule)
    targets, _ = await prepare(db_session, b, 1)
    target, = targets
    b.queues[6].clear()
    b.queues[6].extend([6, 6, *roll])
    await set_authored_height(db_session, b, height)
    action, origin, paid, origin_dice = await open_action(client, db_session, b, targets)
    assert paid['target_results'][0]['forced_movement']['fall']['protected']
    assert b.combat.entity_positions[target]['z'] == height
    assert enemy(b, target)['hp_current'] == 88
    assert enemy(b, ALLY)['spell_slots'] == {'1st': 0, '2nd': 0}
    assert b.rolls[origin_dice:] == BOSS_DICE + [(20, 1)]

    expected_tick, expected_round = await stage_clock_before_deadline(db_session, b, target, height, last_actor=ALLY)
    decision = AsyncMock(return_value={'action_type': 'dodge', 'action_name': 'Dodge', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    command = {'combat_id': b.combat.id, 'expected_turn_token': turn_token(b.combat)}
    result = await post(client, b, 'original-deadline-ai-turn', '/ai-turn', b.host, command)
    check_public(result)
    terminal = await state(db_session, b)
    assert world_tick(b.session) == expected_tick and b.combat.round_number == expected_round
    final = descent(b, target)
    actual = (b.combat.entity_positions[target]['z'], enemy(b, target)['hp_current'],
        final['status'], final['protected'], final['landed'])
    unresolved = rule is None and height > 600
    expected = (height - 600, 88, 'needs_fall_resolution', False, False) if unresolved else (
        0, 88 - sum(roll), 'landed', False, True)
    assert actual == expected, ('Mapped expiry has not settled its injury', actual, expected)
    assert ('prone' in enemy(b, target)['conditions']) is bool(roll)
    assert b.rolls[origin_dice:] == BOSS_DICE + [(20, 1)] + [(6, die) for die in roll]

    rows = public_expiry_rows(result)
    if distance is None:
        assert not rows
        await post(client, b, 'ordinary-stale-ai-turn', '/ai-turn', b.host, command, status=409)
    else:
        row, = rows
        assert row['target_id'] == target and row['fall_distance_ft'] == height - 600
        assert row['fall_damage_distance_ft'] == distance
        assert row['final_damage'] == sum(roll) and row['position']['z'] == 0
        assert row.get('damage_roll', {}).get('rolls', []) == roll
        assert await post(client, b, 'same-deadline-ai-receipt', '/ai-turn', b.host, command) == result
    assert await post(client, b, 'same-paid-boss-command', action, b.host, origin) == paid
    assert await state(db_session, b) == terminal
    assert enemy(b, ALLY)['spell_slots'] == {'1st': 0, '2nd': 0}
    assert decision.await_count == 1 and not any(b.queues.values())


async def test_native_mapped_ally_expiration_preserves_indomitable_and_turn_receipts(
        client, db_session, native_boss, monkeypatch):
    b = native_boss
    set_rule(monkeypatch, 'remaining')
    await set_authored_height(db_session, b, 620)
    b.queues[6].extend([3, 4])
    origin_dice = len(b.rolls)
    opening_turn = {'combat_id': b.combat.id, 'expected_turn_token': turn_token(b.combat),
        'request_id': str(uuid4())}
    ended = await post(client, b, 'open-authored-boss-window', '/end-turn', b.host, opening_turn)
    window = ended['legendary_action_prompt']
    boss = {'combat_id': b.combat.id, 'window_id': window['window_id'], 'action_id': 'c179-move',
        'actor_id': b.source_id, 'target_ids': [b.ward.id, b.peer.id]}
    await post(client, b, 'paid-authored-boss-action', '/legendary-action', b.host, boss)
    guest = await get(client, b, 'feather-choice', b.guest)
    feather = guest['turn_states'][b.rescuer.id]['pending_attack_reaction']
    cast = reaction(b, b.rescuer, feather, 'feather_fall', target_id=b.ward.id)
    paid_cast = await post(client, b, 'paid-feather-fall', '/reaction', b.guest, cast)
    await state(db_session, b)
    paid_boss = await post(client, b, 'paid-boss-replay-before-descent', '/legendary-action', b.host, boss)
    assert paid_boss['target_results'][0]['forced_movement']['fall']['protected']
    assert b.ward.hp_current == 88 and b.peer.hp_current == 94 and b.rescuer.spell_slots == {'1st': 1}
    dice_before_expiry = BOSS_DICE + [(20, 1), (20, 20)]
    assert b.rolls[origin_dice:] == dice_before_expiry

    b.ward.concentration = 'Bless'
    b.queues[20].extend([1, 20])
    expected_tick, expected_round = await stage_clock_before_deadline(
        db_session, b, b.ward.id, 620, last_actor=b.rescuer.id)
    command = {'combat_id': b.combat.id, 'expected_turn_token': turn_token(b.combat),
        'request_id': str(uuid4())}
    waiting = await post(client, b, 'original-deadline-party-turn', '/end-turn', b.guest, command)
    check_public(waiting)
    before_choice = await state(db_session, b)
    assert world_tick(b.session) == expected_tick and b.combat.round_number == expected_round
    assert b.ward.hp_current == 81 and b.combat.entity_positions[b.ward.id]['z'] == 0, (
        'Mapped fall injury must apply before its concentration choice', b.ward.hp_current, waiting)
    assert b.ward.concentration == 'Bless' and b.ward.class_resources['indomitable_remaining'] == 1
    assert 'prone' in b.ward.conditions
    assert not waiting.get('reaction_prompt')
    owner = await get(client, b, 'concentrating-owner', b.host)
    prompt = owner['turn_states'][b.ward.id]['pending_indomitable']
    assert prompt['save_result']['ability'] == 'con' and prompt['save_result']['dc'] == 10
    assert not prompt['save_result']['success']
    observer = await get(client, b, 'non-owning-rescuer', b.guest)
    assert not observer['turn_states'].get(b.ward.id, {}).get('pending_indomitable')
    reroll = reaction(b, b.ward, prompt, 'indomitable')
    await post(client, b, 'wrong-concentration-owner', '/reaction', b.guest, reroll, status=403)
    assert await post(client, b, 'same-waiting-turn-receipt', '/end-turn', b.guest, command) == waiting
    assert await state(db_session, b) == before_choice
    assert b.rolls[origin_dice:] == [*dice_before_expiry, (6, 3), (6, 4), (20, 1)]

    finish = await post(client, b, 'spend-indomitable-once', '/reaction', b.host, reroll)
    terminal = await state(db_session, b)
    assert b.ward.concentration == 'Bless' and b.ward.class_resources['indomitable_remaining'] == 0
    assert b.ward.hp_current == 81 and b.peer.hp_current == 94 and b.rescuer.spell_slots == {'1st': 1}
    assert b.rolls[origin_dice:] == [*dice_before_expiry, (6, 3), (6, 4), (20, 1), (20, 20)]
    assert not any(b.queues.values())
    advanced = await post(client, b, 'resume-original-deadline-turn', '/end-turn', b.guest, command)
    expired, = public_expiry_rows(advanced)
    assert expired['target_id'] == b.ward.id and expired['final_damage'] == 7
    assert expired['damage_roll']['rolls'] == [3, 4]
    assert expired['fall_distance_ft'] == expired['fall_damage_distance_ft'] == 20
    assert not advanced.get('reaction_prompt') and not advanced.get('pending_save')
    assert await post(client, b, 'same-terminal-deadline-turn', '/end-turn', b.guest, command) == advanced
    assert await post(client, b, 'same-indomitable-receipt', '/reaction', b.host, reroll) == finish
    assert await post(client, b, 'same-paid-boss-command', '/legendary-action', b.host, boss) == paid_boss
    assert await post(client, b, 'same-paid-feather-command', '/reaction', b.guest, cast) == paid_cast
    assert await state(db_session, b) == terminal


async def open_ward_descent(client, db_session, b):
    await set_authored_height(db_session, b, 620)
    opening = {'combat_id': b.combat.id, 'expected_turn_token': turn_token(b.combat), 'request_id': str(uuid4())}
    turn = await post(client, b, 'open-exit-boss-window', '/end-turn', b.host, opening)
    boss = {'combat_id': b.combat.id, 'window_id': turn['legendary_action_prompt']['window_id'],
        'action_id': 'c179-move', 'actor_id': b.source_id, 'target_ids': [b.ward.id, b.peer.id]}
    await post(client, b, 'paid-exit-boss-action', '/legendary-action', b.host, boss)
    owner = await get(client, b, 'exit-feather-choice', b.guest)
    feather = owner['turn_states'][b.rescuer.id]['pending_attack_reaction']
    cast = reaction(b, b.rescuer, feather, 'feather_fall', target_id=b.ward.id)
    await post(client, b, 'pay-exit-feather', '/reaction', b.guest, cast)
    await state(db_session, b)


@pytest.mark.parametrize('variant', ['valid', 'moved', 'changed-drop', 'legacy', 'before-deadline'])
async def test_native_mapped_feather_exit_keeps_only_proven_origin(client, db_session, native_boss, variant):
    b = native_boss
    await open_ward_descent(client, db_session, b)
    if variant != 'before-deadline':
        await stage_clock_before_deadline(db_session, b, b.ward.id, 620, last_actor=b.rescuer.id)
    ledger = deepcopy(b.session.game_state[MOTION])
    cast_id, = ledger['combat_binding']['cast_ids']
    original = ledger['casts'][cast_id]
    target, = original['targets']
    deadline = target['deadline_tick']
    if variant == 'moved':
        b.combat.entity_positions = {**b.combat.entity_positions,
            b.ward.id: {**b.combat.entity_positions[b.ward.id], 'x': 12, 'y': 11}}
    elif variant == 'changed-drop':
        grid = deepcopy(b.combat.grid_data)
        grid['_authored_fall_cells'][f'{LEDGE[0]}_{LEDGE[1]}']['landing_z_ft'] += 5
        b.combat.grid_data = grid
    elif variant == 'legacy':
        original.pop('combat_fall_snapshot')
        b.session.game_state = {**b.session.game_state, MOTION: ledger}
    await db_session.commit()
    dice = list(b.rolls)
    exit_req = {'combat_id': b.combat.id, 'request_id': str(uuid4())}
    result = await post(client, b, 'mapped-feather-exit', '/end', b.host, exit_req)
    await db_session.refresh(b.session)
    await db_session.refresh(b.ward)
    await db_session.refresh(b.rescuer)
    assert result['combat_over']
    if variant == 'before-deadline':
        assert target['cast_tick'] < world_tick(b.session) < deadline
    else:
        assert world_tick(b.session) == deadline
    assert not b.session.combat_active and b.ward.hp_current == 88
    assert b.rescuer.spell_slots == {'1st': 1} and b.rolls == dice
    stored = b.session.game_state[MOTION]
    assert 'combat_binding' not in stored
    landed = stored['casts'][cast_id]['targets'][0]
    assert landed['deadline_tick'] == target['deadline_tick'] and not landed['landed']
    record = landed.get('mapped_exit_origin')
    if variant in ('valid', 'legacy', 'before-deadline'):
        assert record and record['combat_id'] == exit_req['combat_id']
        assert record['event']['position'] == target['origin'] and record['event']['landing_z_ft'] == 0
        assert record['event']['target_id'] == b.ward.id and record['deadline_tick'] == deadline
        assert record['cast_id'] == cast_id and record['cast_stamp'] == original['stamp']
        assert record['stamp'] == combat_command_fingerprint({key: value for key, value in record.items()
                                                              if key != 'stamp'})
        scene = read_gameplay_state(b.session).world.physical_scene
        assert scene.positions[b.ward.id].z == 620 - 60 * (world_tick(b.session) - target['cast_tick'])
        assert landed['protected'] is (variant == 'before-deadline')
    else:
        assert record is None
    world = await client.get(f'/game/sessions/{b.session.id}', headers=b.host)
    assert world.status_code == 200 and 'mapped_exit_origin' not in str(world.json())
    assert await post(client, b, 'same-mapped-feather-exit', '/end', b.host, exit_req) == result
    await db_session.refresh(b.session)
    assert b.session.game_state[MOTION] == stored and b.rolls == dice


def check_world_expiry_public(result):
    public_view = deepcopy(result)
    prompt = public_view.get('exploration_reaction_prompt')
    if prompt:
        assert prompt.pop('continuation', None) == 'exploration_concentration'
    check_public(public_view)
    serialized = json.dumps(result)
    for key in ('mapped_exit_origin', 'mapped_fall_origin', '_concentration_check'):
        assert f'"{key}"' not in serialized


@pytest.mark.parametrize(('entry', 'rule', 'variant'), [
    ('exit', 'remaining', 'concentration'),
    ('exit', 'entire', 'legacy'),
    ('world', 'remaining', 'concentration'),
    ('world', 'entire', 'valid'),
    ('world', 'remaining', 'forged'),
    ('world', 'remaining', 'moved'),
])
async def test_native_world_mapped_expiry(client, db_session, native_boss, monkeypatch, entry, rule, variant):
    from tests.integration.test_long_casting_player import body, post as cast_command, start, view
    from tests.integration.test_mending_executor import equip

    b = native_boss
    set_rule(monkeypatch, rule)
    await open_ward_descent(client, db_session, b)
    deadline = world_tick(b.session) + 10
    dice = list(b.rolls)
    choosing = variant == 'concentration'
    trusted = variant not in {'forged', 'moved'}
    distance, roll = (20, [3, 4]) if rule == 'remaining' else (620, [2] * 20)
    if trusted:
        b.queues[6].extend(roll)
    if choosing:
        b.ward.concentration = 'Bless'
        b.queues[20].extend([1, 20])
    if entry == 'exit':
        await stage_clock_before_deadline(db_session, b, b.ward.id, 620, last_actor=b.rescuer.id)
    if variant == 'legacy':
        ledger = deepcopy(b.session.game_state[MOTION])
        cast, = ledger['casts'].values()
        cast.pop('combat_fall_snapshot')
        b.session.game_state = {**b.session.game_state, MOTION: ledger}
    await db_session.commit()

    exit_req = {'combat_id': b.combat.id, 'request_id': str(uuid4())}

    async def exit_combat():
        response = await client.post(b.url + '/end', headers=b.host, json=exit_req)
        assert response.status_code == 200, response.text
        result = response.json()
        check_world_expiry_public(result)
        return result

    exited = await exit_combat()
    assert exited['combat_over']
    await db_session.refresh(b.session)
    if entry == 'world':
        assert world_tick(b.session) == deadline - 9
        assert not exited.get('feather_fall_expiration_results') and b.rolls == dice
        if variant == 'forged':
            ledger = deepcopy(b.session.game_state[MOTION])
            cast, = ledger['casts'].values()
            row, = cast['targets']
            proof = row['mapped_exit_origin']
            proof['event']['target_id'] = b.peer.id
            proof['stamp'] = combat_command_fingerprint({key: value for key, value in proof.items() if key != 'stamp'})
            b.session.game_state = {**b.session.game_state, MOTION: ledger}
        elif variant == 'moved':
            world = read_gameplay_state(b.session)
            world.world.physical_scene.positions[b.ward.id].x -= 1
            write_gameplay_state(b.session, world)
        await db_session.refresh(b.peer)
        equip(b.peer)
        await db_session.commit()
        _, result = await start(client, b.session, b.peer, b.host)
        for _ in range(8):
            current = await view(client, b.session, b.peer, b.host)
            minute = body(b.peer, current, casting_id=result['casting_id'])
            result = await cast_command(client, b.session, b.host, 'continue', minute)
        assert await cast_command(client, b.session, b.host, 'continue', minute) == result
    else:
        result = exited

    for actor in (b.session, b.ward, b.rescuer):
        await db_session.refresh(actor)
    tick = world_tick(b.session)
    assert tick == deadline
    point = read_gameplay_state(b.session).world.physical_scene.positions[b.ward.id]
    expected = (88 - sum(roll), 0) if trusted else (88, 560 if variant == 'moved' else 20)
    assert (b.ward.hp_current, point.z) == expected
    assert ('prone' in b.ward.conditions) is trusted
    assert b.rescuer.spell_slots == {'1st': 1}
    check_world_expiry_public(result)
    logs = list((await db_session.scalars(select(GameLog).where(GameLog.session_id == b.session.id))).all())
    landings = [log.dice_result['target_results'][0] for log in logs
        if (log.dice_result or {}).get('type') == 'feather_fall_expiration']
    if trusted:
        landed, = landings
        assert landed['position']['z'] == 0 and landed['target_id'] == b.ward.id
        assert landed['fall_distance_ft'] == 20 and landed['fall_damage_distance_ft'] == distance
        assert landed['damage_roll']['rolls'] == roll and landed['final_damage'] == sum(roll)
        assert 'mapped_fall_origin' not in json.dumps(landed)
        dice += [(6, die) for die in roll]
        if entry == 'exit':
            assert result['feather_fall_expiration_results'] == landings
    else:
        assert not landings
    if choosing:
        session_path = f'/game/sessions/{b.session.id}'
        owner = await client.get(session_path, headers=b.host)
        guest = await client.get(session_path, headers=b.guest)
        assert owner.status_code == guest.status_code == 200
        assert not guest.json()['game_state'].get('pending_exploration_reaction')
        prompt = owner.json()['game_state']['pending_exploration_reaction']
        check_world_expiry_public({'exploration_reaction_prompt': prompt})
        if entry == 'exit':
            assert result['exploration_reaction_prompt'] == prompt
        assert prompt['reactor_character_id'] == b.ward.id and prompt['damage_applied'] == 7
        assert prompt['save_result']['dc'] == 10 and not prompt['save_result']['success']
        dice.append((20, 1))
        assert b.ward.concentration == 'Bless' and b.ward.class_resources['indomitable_remaining'] == 1
    assert b.rolls == dice
    assert await exit_combat() == exited
    if choosing:
        reaction_path = f'/game/sessions/{b.session.id}/exploration-reaction'
        req = {'prompt_id': prompt['id'], 'character_id': b.ward.id, 'reaction_type': 'indomitable'}
        denied = await client.post(reaction_path, headers=b.guest, json=req)
        assert denied.status_code == 403 and b.rolls == dice
        finished = await client.post(reaction_path, headers=b.host, json=req)
        assert finished.status_code == 200, finished.text
        repeated = await client.post(reaction_path, headers=b.host, json=req)
        assert repeated.status_code == 200 and repeated.json() == finished.json()
        dice.append((20, 20))
        await db_session.refresh(b.ward)
        assert b.ward.concentration == 'Bless' and b.ward.class_resources['indomitable_remaining'] == 0
        terminal = await exit_combat()
        assert not terminal.get('exploration_reaction_prompt') and await exit_combat() == terminal
        if entry == 'exit':
            resolved, = terminal['feather_fall_expiration_results']
            assert resolved['concentration_check']['broke'] is False
    await db_session.refresh(b.session)
    await db_session.refresh(b.ward)
    assert b.rolls == dice and not any(b.queues.values())
    assert b.ward.hp_current == expected[0] and world_tick(b.session) == tick


async def test_native_world_mapped_expiry_for_hostile_creature(client, db_session, native_boss, monkeypatch):
    b = native_boss
    set_rule(monkeypatch, 'remaining')
    targets, _ = await prepare(db_session, b, 1)
    target, = targets
    b.queues[6].clear()
    b.queues[6].extend([6, 6, 3, 4])
    await set_authored_height(db_session, b, 620)
    await open_action(client, db_session, b, targets)
    assert enemy(b, target)['hp_current'] == 88
    assert enemy(b, ALLY)['spell_slots'] == {'1st': 0, '2nd': 0}
    dice = list(b.rolls)
    deadline, _ = await stage_clock_before_deadline(db_session, b, target, 620, last_actor=ALLY)

    command = {'combat_id': b.combat.id, 'request_id': str(uuid4())}
    result = await post(client, b, 'enemy-mapped-world-exit', '/end', b.host, command)
    await db_session.refresh(b.session)
    assert world_tick(b.session) == deadline
    assert enemy(b, target)['hp_current'] == 81
    assert 'prone' in enemy(b, target)['conditions']
    row, = result['feather_fall_expiration_results']
    assert row['target_id'] == target and row['target_state']['hp_current'] == 81
    assert row['position']['z'] == read_gameplay_state(b.session).world.physical_scene.positions[target].z == 0
    assert b.rolls == dice + [(6, 3), (6, 4)] and not any(b.queues.values())
    assert enemy(b, ALLY)['spell_slots'] == {'1st': 0, '2nd': 0}
    assert await post(client, b, 'enemy-mapped-world-exit-replay', '/end', b.host, command) == result
