"""Native Recharge reaches one Feather Fall window for actual same-step drops."""
from copy import deepcopy

import pytest

from services.ai_counterspell_service import identity as ai_receipt_key
from services.combat_death_save_service import turn_token
from services.combat_recharge_sequence_service import require_recharge_frame
from services.combat_turn_state_service import get_turn_state
from services.feather_fall_combat_motion_service import public_combat_feather_fall_rows
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_recharge_feather_fall_178 import (
    PEER,
    enemy,
    get,
    native_recharge,  # noqa: F401
    post,
    reaction,
    replay,
    state,
    upload_env,  # noqa: F401
)
from tests.integration.test_pure_recharge_feather_fall_180 import native_recharge as pure_recharge  # noqa: F401


pytestmark = pytest.mark.integration
PEER_DROP = {**PEER, 'x': 16}
DAMAGE_DICE = [(6, 6), (6, 6)]
SAVE_DICE = [(20, 1), (20, 1)]
FALL_DICE = [(6, 3), (6, 4)]


def _offered(prompt):
    option, = [row for row in prompt['options'] if row['type'] == 'feather_fall']
    targets = set(option['target_ids'])
    if len(targets) > 1 or prompt.get('falling_targets'):
        assert targets == {row['id'] for row in prompt['falling_targets']}
        assert prompt['max_targets'] == 5
    return targets


def _no_private_rows(value):
    if isinstance(value, dict):
        assert not {'boss_fall_group', 'recharge_fall_group', '_combat_fall_event'}.intersection(value)
        for child in value.values():
            _no_private_rows(child)
    elif isinstance(value, list):
        for child in value:
            _no_private_rows(child)


def _put_drop(grid, point, definition):
    key = f'{point["x"]}_{point["y"]}'
    grid['_authored_fall_cells'][key] = {**definition, 'label': 'Second twenty-foot drop'}
    return key


async def _prepare_peer(db, b, *, mode='same', fall_damage=(), pure=False):
    """Move only the second authored drop unless the test exercises pure pull."""
    b.queues[20].clear()
    b.queues[20].extend([1, 20 if mode == 'saved' else 1])
    b.queues[6].clear()
    b.queues[6].extend([*([] if pure else [6, 6]), *fall_damage])
    grid = deepcopy(b.combat.grid_data)
    cells = grid['_authored_fall_cells']
    first_key = f'{b.drop["x"]}_{b.drop["y"]}'
    definition = cells.pop('16_5', None) or cells[first_key]
    grid.pop('16_5', None)
    peer_before = PEER
    peer_drop = {**PEER_DROP, 'x': 17} if mode == 'later' else PEER_DROP
    if mode == 'blocked':
        b.combat.entity_positions = {**b.combat.entity_positions, b.rescuer.id: PEER_DROP}
    if mode == 'pure-pull':
        b.before, b.drop = {**b.before, 'y': 8}, {**b.drop, 'y': 7}
        cells['14_7'] = cells.pop(first_key)
        grid['14_7'] = grid.pop(first_key)
        peer_before, peer_drop = {**PEER, 'x': 17}, {**PEER, 'x': 16}
        b.combat.entity_positions = {**b.combat.entity_positions, b.ward.id: b.before, b.peer.id: peer_before,
            b.rescuer.id: {'x': 10, 'y': 7, 'z': 20}}
        enemies = deepcopy(b.session.game_state['enemies'])
        ability = next(row for row in enemies if row['id'] == b.source_id)['recharge_abilities'][0]
        ability['pull_distance_ft'] = ability.pop('push_distance_ft')
        ability['reach_or_range'] = '15 ft.'
        b.session.game_state = {**b.session.game_state, 'enemies': enemies}
    grid[_put_drop(grid, peer_drop, definition)] = 'drop'
    b.combat.grid_data = grid
    await db.commit()
    return peer_before, peer_drop


async def _open(client, db, b, *, pure=False):
    start = len(b.rolls)
    original = {'combat_id': b.combat.id, 'expected_turn_token': turn_token(b.combat)}
    opened = await post(client, b, 'open-recharge', '/ai-turn', b.host, original)
    snapshot = await state(db, b)
    frame = require_recharge_frame(b.combat)
    assert [row['target_id'] for row in frame['targets']] == [b.ward.id, b.peer.id]
    assert opened['pending_damage'] and opened['pending_defense'] and opened.get('reaction_prompt') is None
    assert (opened.get('damage_roll') or {}).get('rolls') == (None if pure else [6, 6])
    assert get_turn_state(b.combat, b.source_id)['action_used']
    assert not enemy(b, b.source_id)['recharge_abilities'][0]['available']
    assert b.combat.entity_positions[b.ward.id] == b.drop
    owner = await get(client, b, 'prompt-owner', b.guest)
    other = await get(client, b, 'prompt-other-seat', b.host)
    for public in (opened, owner, other):
        _no_private_rows(public)
    prompt = owner['turn_states'][b.rescuer.id]['pending_attack_reaction']
    assert prompt['trigger'] == 'fall_damage' and prompt['target_id'] == b.ward.id
    assert not (other['turn_states'].get(b.rescuer.id) or {}).get('pending_attack_reaction')
    assert await replay(client, b, 'recharge-waiting-receipt', '/ai-turn', b.host, original) == opened
    assert await state(db, b) == snapshot
    return original, prompt, start


async def _reject(client, db, b, label, command, status, *, headers=None):
    snapshot = await state(db, b)
    await post(client, b, label, '/reaction', headers or b.guest, command, status)
    assert await state(db, b) == snapshot


def _cast(b, prompt, selected):
    return reaction(b, b.rescuer, prompt, 'feather_fall', target_id=b.ward.id, feather_fall_target_ids=selected)


def _fallen(b, result, actor, drop, *, protected, distance=5):
    target = next(item for item in result['target_results'] if item['target_id'] == actor.id)
    movement = target['forced_movement']
    fall = movement['fall']
    assert movement['distance_ft'] == distance and movement['requested_distance_ft'] == 15
    assert movement['to'] == b.combat.entity_positions[actor.id] == {**drop, 'z': 20 if protected else 0}
    assert target['target_state']['hp_current'] == actor.hp_current
    assert bool(fall.get('protected')) is protected
    assert ('prone' in actor.conditions) is not protected
    if not protected:
        assert fall['damage_roll']['rolls'] == [3, 4] and fall['final_damage'] == 7


async def _terminal(client, db, b, original, *child_commands):
    snapshot = await state(db, b)
    final = await replay(client, b, 'recharge-terminal-receipt', '/ai-turn', b.host, original)
    assert not final.get('pending_defense') and not final.get('pending_save') and not final.get('reaction_prompt')
    _no_private_rows(final)
    assert not enemy(b, b.source_id)['recharge_abilities'][0]['available']
    assert b.combat.turn_order[b.combat.current_turn_index]['character_id'] == b.ward.id
    for index, (headers, command) in enumerate(child_commands):
        child = await replay(client, b, f'child-{index}-terminal-receipt', '/reaction', headers, command)
        assert not child.get('pending_counterspell') and not child.get('reaction_prompt')
        _no_private_rows(child)
    assert await state(db, b) == snapshot
    assert b.decision.await_count == 1 and not any(b.queues.values())
    return final


@pytest.mark.parametrize('native_recharge', ['two-falls'], indirect=True)
@pytest.mark.parametrize('choice', ['both', 'peer-only'])
async def test_recharge_same_step_target_selection(client, db_session, native_recharge, choice):
    b = native_recharge
    _, peer_drop = await _prepare_peer(db_session, b, fall_damage=[3, 4] if choice == 'peer-only' else [])
    root, prompt, start = await _open(client, db_session, b)
    assert _offered(prompt) == {b.ward.id, b.peer.id}
    assert b.combat.entity_positions[b.peer.id] == peer_drop
    assert b.ward.hp_current == b.peer.hp_current == 88 and b.rolls[start:] == [*DAMAGE_DICE, *SAVE_DICE]
    selection = [b.ward.id, b.peer.id] if choice == 'both' else [b.peer.id]
    cast = _cast(b, prompt, selection)
    if choice == 'both':
        await _reject(client, db_session, b, 'wrong-account', cast, 403, headers=b.host)
        await _reject(client, db_session, b, 'nonmember', _cast(b, prompt, [b.source_id]), 409)
        stored = read_gameplay_state(b.session)
        key = ai_receipt_key(b.combat.id, root['expected_turn_token'])
        previous = stored.adjudication.combat_commands.pop(key)
        write_gameplay_state(b.session, stored)
        await db_session.commit()
        await _reject(client, db_session, b, 'missing-parent-ai-receipt', cast, 409)
        stored = read_gameplay_state(b.session)
        stored.adjudication.combat_commands[key] = previous
        write_gameplay_state(b.session, stored)
        await db_session.commit()

    answer = await post(client, b, 'select-targets', '/reaction', b.guest, cast)
    assert answer['reaction_effect']['target_ids'] == selection
    await _reject(client, db_session, b, 'changed-selection-receipt', _cast(b, prompt, [b.ward.id]), 409)
    final = await _terminal(client, db_session, b, root, (b.guest, cast))
    assert final['damage'] == 24 and final['damage_roll']['rolls'] == [6, 6]
    assert b.rescuer.spell_slots == {'1st': 1} and get_turn_state(b.combat, b.rescuer.id)['reaction_used']
    ward_protected = choice == 'both'
    _fallen(b, final, b.ward, b.drop, protected=ward_protected)
    _fallen(b, final, b.peer, peer_drop, protected=True)
    assert b.ward.hp_current == (88 if ward_protected else 81) and b.peer.hp_current == 88
    rows = public_combat_feather_fall_rows(b.session, b.combat)
    assert {row['character_id'] for row in rows if row['protected'] and row['remaining_feet'] == 20} == set(selection)
    assert b.rolls[start:] == [*DAMAGE_DICE, *SAVE_DICE, *([] if ward_protected else FALL_DICE)]


@pytest.mark.parametrize('native_recharge', ['two-falls'], indirect=True)
@pytest.mark.parametrize('mode', ['saved', 'blocked', 'later'])
async def test_other_recharge_targets_do_not_join_earlier_drop(client, db_session, native_recharge, mode):
    b = native_recharge
    peer_before, peer_drop = await _prepare_peer(db_session, b, mode=mode, fall_damage=[3, 4] if mode == 'later' else [])
    root, prompt, start = await _open(client, db_session, b)
    assert _offered(prompt) == {b.ward.id}
    assert b.combat.entity_positions[b.peer.id] == peer_before
    await _reject(client, db_session, b, 'peer-is-not-falling-in-first-step', _cast(b, prompt, [b.peer.id]), 409)
    cast = reaction(b, b.rescuer, prompt, 'feather_fall', target_id=b.ward.id)
    await post(client, b, 'protect-ward', '/reaction', b.guest, cast)
    final = await _terminal(client, db_session, b, root, (b.guest, cast))
    _fallen(b, final, b.ward, b.drop, protected=True)
    assert b.ward.hp_current == 88 and b.rescuer.spell_slots == {'1st': 1}
    if mode == 'later':
        _fallen(b, final, b.peer, peer_drop, protected=False, distance=10)
        assert b.peer.hp_current == 81
    else:
        assert b.combat.entity_positions[b.peer.id] == peer_before
        assert b.peer.hp_current == (94 if mode == 'saved' else 88) and 'prone' not in b.peer.conditions
    expected_saves = [(20, 1), (20, 20 if mode == 'saved' else 1)]
    assert b.rolls[start:] == [*DAMAGE_DICE, *expected_saves, *(FALL_DICE if mode == 'later' else [])]


@pytest.mark.parametrize('native_recharge', ['enemy-counter', 'counter-counter'], indirect=True)
async def test_recharge_selected_group_survives_nested_counterspell(client, db_session, native_recharge):
    b = native_recharge
    countered = b.mode == 'enemy-counter'
    _, peer_drop = await _prepare_peer(db_session, b, fall_damage=[3, 4, 3, 4] if countered else [])
    root, prompt, start = await _open(client, db_session, b)
    assert _offered(prompt) == {b.ward.id, b.peer.id}
    cast = _cast(b, prompt, [b.ward.id, b.peer.id])
    answer = await post(client, b, 'pay-feather-fall', '/reaction', b.guest, cast)
    await state(db_session, b)
    assert b.rescuer.spell_slots == {'1st': 1} and enemy(b, b.counter_id)['spell_slots'].get('3rd', 0) == 0
    replies = [(b.guest, cast)]
    if not countered:
        assert answer['pending_counterspell']
        assert b.ward.hp_current == b.peer.hp_current == 88 and b.rolls[start:] == [*DAMAGE_DICE, *SAVE_DICE]
        stable = await state(db_session, b)
        await replay(client, b, 'rescue-paid-in-counter-window', '/reaction', b.guest, cast)
        assert await state(db_session, b) == stable
        view = await get(client, b, 'counter-counter-owner', b.host)
        option = view['turn_states'][b.backup.id]['pending_spell_reaction']
        counter = reaction(b, b.backup, option, 'counterspell', target_id=b.counter_id, spell_slot_level=3)
        await _reject(client, db_session, b, 'wrong-counter-account', counter, 403)
        await post(client, b, 'stop-enemy-counter', '/reaction', b.host, counter)
        replies.append((b.host, counter))
    final = await _terminal(client, db_session, b, root, *replies)
    assert b.ward.hp_current == b.peer.hp_current == (81 if countered else 88)
    _fallen(b, final, b.ward, b.drop, protected=not countered)
    _fallen(b, final, b.peer, peer_drop, protected=not countered)
    assert b.rolls[start:] == [*DAMAGE_DICE, *SAVE_DICE, *(FALL_DICE * 2 if countered else [])]
    if b.backup:
        assert b.backup.spell_slots.get('3rd', 0) == 0


@pytest.mark.parametrize('native_recharge', ['counter-counter'], indirect=True)
async def test_recharge_reoffer_keeps_the_original_turn_for_the_remaining_faller(client, db_session, native_recharge):
    b = native_recharge
    _, peer_drop = await _prepare_peer(db_session, b)
    enemies = deepcopy(b.session.game_state['enemies'])
    next(row for row in enemies if row['id'] == b.counter_id)['spell_slots'] = {}
    b.session.game_state = {**b.session.game_state, 'enemies': enemies}
    b.backup.known_spells = b.backup.prepared_spells = ['Feather Fall']
    b.backup.spell_slots, b.backup.equipment = {'1st': 1}, {'gear': ['Small Feather']}
    b.combat.entity_positions = {**b.combat.entity_positions, b.backup.id: {'x': 11, 'y': 7, 'z': 20}}
    await db_session.commit()

    root, first, start = await _open(client, db_session, b)
    assert _offered(first) == {b.ward.id, b.peer.id}
    protect_peer = _cast(b, first, [b.peer.id])
    await post(client, b, 'first-caster-protects-second-member', '/reaction', b.guest, protect_peer)
    snapshot = await state(db_session, b)
    assert b.ward.hp_current == b.peer.hp_current == 88
    assert b.rolls[start:] == [*DAMAGE_DICE, *SAVE_DICE]
    assert turn_token(b.combat) == root['expected_turn_token']
    assert b.rescuer.spell_slots == {'1st': 1} and b.backup.spell_slots == {'1st': 1}
    view = await get(client, b, 'remaining-target-offer', b.host)
    second = view['turn_states'][b.backup.id]['pending_attack_reaction']
    assert second['pending_reaction_id'] != first['pending_reaction_id']
    assert _offered(second) == {b.ward.id}
    await replay(client, b, 'recharge-waiting-for-second-caster', '/ai-turn', b.host, root)
    assert await state(db_session, b) == snapshot
    protect_ward = reaction(b, b.backup, second, 'feather_fall', target_id=b.ward.id, feather_fall_target_ids=[b.ward.id])
    await post(client, b, 'second-caster-protects-remaining-member', '/reaction', b.host, protect_ward)
    final = await _terminal(client, db_session, b, root, (b.guest, protect_peer), (b.host, protect_ward))
    _fallen(b, final, b.ward, b.drop, protected=True)
    _fallen(b, final, b.peer, peer_drop, protected=True)
    assert b.rescuer.spell_slots == {'1st': 1} and b.backup.spell_slots.get('1st', 0) == 0
    assert b.ward.hp_current == b.peer.hp_current == 88 and b.rolls[start:] == [*DAMAGE_DICE, *SAVE_DICE]


@pytest.mark.parametrize('native_recharge', ['two-falls'], indirect=True)
async def test_other_recharge_faller_concentration_resumes_the_original_group(client, db_session, native_recharge):
    b = native_recharge
    _, peer_drop = await _prepare_peer(db_session, b, fall_damage=[3, 4])
    b.peer.concentration, b.peer.level = 'Bless', 9
    b.peer.class_resources = {'indomitable_remaining': 1}
    b.queues[20].extend([20, 1, 20])
    await db_session.commit()
    root, prompt, start = await _open(client, db_session, b)
    assert _offered(prompt) == {b.ward.id, b.peer.id}
    assert b.rolls[start:] == [*DAMAGE_DICE, *SAVE_DICE, (20, 20)]
    cast = _cast(b, prompt, [b.ward.id])
    await post(client, b, 'protect-first-only', '/reaction', b.guest, cast)
    snapshot = await state(db_session, b)
    assert b.ward.hp_current == 88 and b.peer.hp_current == 81 and b.peer.concentration == 'Bless'
    waiting = await replay(client, b, 'original-while-peer-fall-concentration', '/ai-turn', b.host, root)
    peer_result = next(row for row in waiting['target_results'] if row['target_id'] == b.peer.id)
    assert waiting['pending_concentration'] and waiting['damage_roll']['rolls'] == [6, 6]
    assert peer_result['target_state']['hp_current'] == 81
    assert await state(db_session, b) == snapshot
    owner = await get(client, b, 'later-member-concentration', b.host)
    pending = owner['turn_states'][b.peer.id]['pending_indomitable']
    assert pending['save_result']['ability'] == 'con' and pending['save_result']['dc'] == 10
    reroll = reaction(b, b.peer, pending, 'indomitable')
    await post(client, b, 'keep-later-member-concentration', '/reaction', b.host, reroll)
    final = await _terminal(client, db_session, b, root, (b.guest, cast), (b.host, reroll))
    assert b.peer.concentration == 'Bless' and b.peer.class_resources['indomitable_remaining'] == 0
    _fallen(b, final, b.ward, b.drop, protected=True)
    _fallen(b, final, b.peer, peer_drop, protected=False)
    assert b.rolls[start:] == [*DAMAGE_DICE, *SAVE_DICE, (20, 20), *FALL_DICE, (20, 1), (20, 20)]


@pytest.mark.parametrize('pure_recharge', ['two-falls'], indirect=True)
@pytest.mark.parametrize('direction', ['push', 'pull'])
async def test_displacement_only_recharge_can_protect_both_without_injury_roll(client, db_session, pure_recharge, direction):
    b = pure_recharge
    _, peer_drop = await _prepare_peer(db_session, b, pure=True, mode='pure-pull' if direction == 'pull' else 'same')
    root, prompt, start = await _open(client, db_session, b, pure=True)
    assert _offered(prompt) == {b.ward.id, b.peer.id}
    cast = _cast(b, prompt, [b.ward.id, b.peer.id])
    await post(client, b, 'protect-both', '/reaction', b.guest, cast)
    final = await _terminal(client, db_session, b, root, (b.guest, cast))
    assert final['damage'] == 0 and final['damage_roll'] is None
    assert b.ward.hp_current == b.peer.hp_current == 100 and b.rescuer.spell_slots == {'1st': 1}
    for actor, drop in ((b.ward, b.drop), (b.peer, peer_drop)):
        _fallen(b, final, actor, drop, protected=True)
        row = next(item for item in final['target_results'] if item['target_id'] == actor.id)
        assert row['forced_movement']['type'] == direction
    assert b.rolls[start:] == SAVE_DICE
