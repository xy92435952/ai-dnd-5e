"""Real authored battle drops share one reaction only when they begin together."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.combat_boss_save_damage_service import require_boss_frame
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from services.feather_fall_combat_motion_service import public_combat_feather_fall_rows
from tests.integration.test_boss_feather_fall_179 import (
    PEER,
    SOURCE,
    enemy,
    get,
    native_boss,  # noqa: F401 - imported pytest fixture
    post,
    reaction,
    replay,
    state,
    upload_env,  # noqa: F401 - dependency of native_boss
)

pytestmark = pytest.mark.integration
ACTION_DICE = [(6, 6), (6, 6), (20, 1), (20, 1)]
DROP_DICE = [(6, 3), (6, 4)]


def offer_targets(prompt):
    feather, = [option for option in prompt['options'] if option['type'] == 'feather_fall']
    return set(feather['target_ids'])


async def prepare_peer_drop(db, battle, *, later=False, saved=False):
    """Only adjust the second authored drop and its original save."""
    is_lair = battle.kind == 'lair'
    peer_point = {**PEER, 'x': 16} if is_lair else PEER
    distance = 2 if later else 1
    peer_drop = {**peer_point, 'x': peer_point['x'] + (-distance if is_lair else distance)}
    drop_key = f'{peer_drop["x"]}_{peer_drop["y"]}'
    first_key = f'{battle.drop["x"]}_{battle.drop["y"]}'
    grid = deepcopy(battle.combat.grid_data)
    original_peer_drop = grid['_authored_fall_cells'].pop('16_5', None)
    if original_peer_drop and '16_5' in grid:
        grid.pop('16_5')
    grid['_authored_fall_cells'][drop_key] = {
        **(original_peer_drop or grid['_authored_fall_cells'][first_key]),
        'label': 'Second twenty-foot drop',
    }
    battle.combat.grid_data = grid
    if peer_point != PEER:
        battle.combat.entity_positions = {**battle.combat.entity_positions, battle.peer.id: peer_point}
    battle.queues[20][-1] = 20 if saved else 1
    await db.commit()
    return peer_point, peer_drop


async def open_action(client, db, battle, *, peer_saved=False, prefall_checks=()):
    dice_start = len(battle.rolls)
    end = {'combat_id': battle.combat.id, 'expected_turn_token': turn_token(battle.combat),
        'request_id': str(uuid4())}
    ended = await post(client, battle, 'end-turn', '/end-turn', battle.host, end)
    window = ended[f'{battle.kind}_action_prompt']
    targets = [battle.ward.id, battle.peer.id]
    assert window['actions'][0]['target_ids'] == targets
    endpoint = f'/{battle.kind}-action'
    command = {'combat_id': battle.combat.id, 'window_id': window['window_id'], 'action_id': 'c179-move',
        'actor_id' if battle.kind == 'legendary' else 'source_id': battle.source_id, 'target_ids': targets}
    opened = await post(client, battle, 'open', endpoint, battle.host, command)
    snapshot = await state(db, battle)
    frame = require_boss_frame(battle.combat)
    assert [row['target_id'] for row in frame['targets']] == targets
    assert frame['targets'][1]['save_result']['success'] is peer_saved
    assert battle.combat.entity_positions[battle.source_id] == SOURCE
    assert battle.combat.entity_positions[battle.ward.id] == battle.drop
    assert opened['damage_roll']['rolls'] == [6, 6]
    assert battle.rolls[dice_start:] == [*ACTION_DICE[:3], (20, 20 if peer_saved else 1), *prefall_checks]
    assert opened['pending_damage'] and opened['reaction_prompt'] is None
    assert battle.ward.hp_current == 88
    assert battle.peer.hp_current == (94 if peer_saved else 88)
    assert battle.rescuer.spell_slots == {'1st': 2}
    if battle.kind == 'legendary':
        assert enemy(battle, battle.source_id)['legendary_action_uses_remaining'] == 1
    else:
        assert battle.session.game_state['lair_action_used_round'] == battle.combat.round_number

    public = await get(client, battle, 'fall-owner', battle.guest)
    prompt = public['turn_states'][battle.rescuer.id]['pending_attack_reaction']
    assert prompt['trigger'] == 'fall_damage' and prompt['target_id'] == battle.ward.id
    observer = await get(client, battle, 'fall-wrong-seat', battle.host)
    assert not (observer['turn_states'].get(battle.rescuer.id) or {}).get('pending_attack_reaction')
    assert await replay(client, battle, 'same-original-while-falling', endpoint, battle.host, command) == opened
    assert await state(db, battle) == snapshot
    return endpoint, command, prompt, dice_start


async def require_no_spend(client, db, battle, command, label, status, headers=None):
    snapshot = await state(db, battle)
    await post(client, battle, label, '/reaction', headers or battle.guest, command, status)
    assert await state(db, battle) == snapshot


def require_fall_result(battle, result, actor, drop, *, protected, distance=5):
    row = next(item for item in result['target_results'] if item['target_id'] == actor.id)
    movement = row['forced_movement']
    fall = movement['fall']
    assert fall.get('protected', False) is protected
    assert fall['target_id'] == actor.id and movement['distance_ft'] == distance
    expected_drop = drop if protected else {**drop, 'z': 0}
    assert movement['to'] == battle.combat.entity_positions[actor.id] == expected_drop
    assert ('prone' in actor.conditions) is not protected
    return fall


async def advance_one_round(client, db, battle, monkeypatch):
    from services import ai_combat_agent

    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', AsyncMock(return_value={
        'action_type': 'dodge', 'action_name': 'Dodge', 'reason': 'Offline round verification', '_planned': True}))
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    round_after = battle.combat.round_number + 1
    actors = {battle.ward.id: battle.host, battle.peer.id: battle.host, battle.rescuer.id: battle.guest}
    for _ in battle.combat.turn_order:
        if battle.combat.round_number == round_after:
            break
        view = await get(client, battle, 'before-round-step', battle.host)
        if window := view.get('legendary_action_prompt'):
            await post(client, battle, 'skip-next-legendary-action', '/legendary-action/skip', battle.host,
                {'combat_id': battle.combat.id, 'window_id': window['window_id']})
            await state(db, battle)
        current_id = battle.combat.turn_order[battle.combat.current_turn_index]['character_id']
        command = {'combat_id': battle.combat.id, 'expected_turn_token': turn_token(battle.combat)}
        if current_id in actors:
            await post(client, battle, 'advance-player-turn', '/end-turn', actors[current_id],
                {**command, 'request_id': str(uuid4())})
        else:
            await post(client, battle, 'advance-monster-turn', '/ai-turn', battle.host, command)
        await state(db, battle)
    assert battle.combat.round_number == round_after


@pytest.mark.parametrize(('native_boss', 'mode'), [
    ('two-falls', 'both'),
    ('two-falls', 'peer-only'),
    ('two-falls', 'successful-save'),
    ('two-falls', 'later-step'),
    ('two-falls', 'blocked-peer'),
    ('lair-cast', 'both'),
], ids=['both', 'peer-only', 'successful-save', 'later-step', 'blocked-peer', 'lair-both'], indirect=['native_boss'])
async def test_authored_boss_fall_group_selection(client, db_session, native_boss, monkeypatch, mode):
    b = native_boss
    saved = mode == 'successful-save'
    later = mode == 'later-step'
    peer_point, peer_drop = await prepare_peer_drop(db_session, b, later=later, saved=saved)
    blocked = mode == 'blocked-peer'
    if blocked:
        b.combat.entity_positions = {**b.combat.entity_positions, b.rescuer.id: peer_drop}
        await db_session.commit()
    endpoint, root, prompt, dice_start = await open_action(client, db_session, b, peer_saved=saved)
    grouped = not (saved or later or blocked)
    expected_ids = {b.ward.id, b.peer.id} if grouped else {b.ward.id}
    assert offer_targets(prompt) == expected_ids
    if grouped:
        assert len(prompt['falling_targets']) == 2
        assert 2 <= prompt['max_targets'] <= 5
    assert b.combat.entity_positions[b.peer.id] == (peer_drop if grouped else peer_point)
    selected = [b.peer.id] if mode == 'peer-only' else [b.ward.id, b.peer.id] if grouped else [b.ward.id]
    base = reaction(b, b.rescuer, prompt, 'feather_fall', target_id=b.ward.id)
    cast = {**base, **({'feather_fall_target_ids': selected} if grouped else {})}

    if mode == 'both' and b.kind == 'legendary':
        await require_no_spend(client, db_session, b, cast, 'wrong-account', 403, headers=b.host)
        await require_no_spend(client, db_session, b, {**cast, 'target_id': b.peer.id}, 'wrong-anchor', 409)
        await require_no_spend(client, db_session, b, {**cast, 'feather_fall_target_ids': [b.source_id]},
            'not-a-member', 409)
        for label, malformed in (
            ('empty', []), ('duplicate', [b.ward.id, b.ward.id]), ('six', [str(uuid4()) for _ in range(6)]),
        ):
            await require_no_spend(client, db_session, b, {**cast, 'feather_fall_target_ids': malformed},
                f'malformed-{label}', 422)

        positions = deepcopy(b.combat.entity_positions)
        b.combat.entity_positions = {**positions, b.peer.id: {**peer_drop, 'z': 0}}
        await db_session.commit()
        await require_no_spend(client, db_session, b, cast, 'stale-member', 409)
        b.combat.entity_positions = positions
        await db_session.commit()
    if later:
        await require_no_spend(client, db_session, b, {**base, 'feather_fall_target_ids': [b.peer.id]},
            'different-entry-step', 409)
    if saved or blocked:
        await require_no_spend(client, db_session, b, {**base, 'feather_fall_target_ids': [b.peer.id]},
            'successful-save-or-blocked-move-cannot-join', 409)

    answer = await post(client, b, 'cast-specified-targets', '/reaction', b.guest, cast)
    terminal = await state(db_session, b)
    assert b.rescuer.spell_slots == {'1st': 1}
    assert get_turn_state(b.combat, b.rescuer.id)['reaction_used']
    if mode == 'peer-only':
        await require_no_spend(client, db_session, b, {**cast, 'feather_fall_target_ids': [b.ward.id]},
            'changed-selection-on-paid-receipt', 409)
    assert await replay(client, b, 'exact-choice', '/reaction', b.guest, cast) == answer
    final = await replay(client, b, 'exact-boss', endpoint, b.host, root)
    assert await state(db_session, b) == terminal
    assert not final['reaction_prompt'] and not final['pending_defense']
    ward_selected = b.ward.id in selected
    require_fall_result(b, final, b.ward, b.drop, protected=ward_selected)
    assert b.ward.hp_current == (88 if ward_selected else 81)
    if saved or blocked:
        assert b.peer.hp_current == (94 if saved else 88)
        assert b.combat.entity_positions[b.peer.id] == peer_point
    else:
        peer_selected = b.peer.id in selected
        require_fall_result(b, final, b.peer, peer_drop, protected=peer_selected, distance=10 if later else 5)
        assert b.peer.hp_current == (88 if peer_selected else 81)
    charges = enemy(b, b.source_id)
    if b.kind == 'legendary':
        assert charges['legendary_action_uses_remaining'] == 1
    else:
        assert b.session.game_state['lair_action_used_round'] == b.combat.round_number
    expected_rolls = [*ACTION_DICE[:3], (20, 20 if saved else 1)]
    assert b.rolls[dice_start:] == expected_rolls + (DROP_DICE if mode in {'peer-only', 'later-step'} else [])
    assert set(answer['reaction_effect']['target_ids']) == set(selected)
    descents = {row['character_id']: row for row in public_combat_feather_fall_rows(b.session, b.combat)}
    assert set(descents) == set(selected)
    assert all(row['protected'] and row['remaining_feet'] == 20 for row in descents.values())
    if mode == 'both' and b.kind == 'legendary':
        before_round = list(b.rolls)
        await advance_one_round(client, db_session, b, monkeypatch)
        descents = {row['character_id']: row for row in public_combat_feather_fall_rows(b.session, b.combat)}
        assert set(descents) == {b.ward.id, b.peer.id}
        assert all(row['landed'] and not row['protected'] and row['remaining_feet'] == 0
            for row in descents.values())
        assert b.combat.entity_positions[b.ward.id] == {**b.drop, 'z': 0}
        assert b.combat.entity_positions[b.peer.id] == {**peer_drop, 'z': 0}
        assert b.ward.hp_current == b.peer.hp_current == 88
        assert 'prone' not in b.ward.conditions and 'prone' not in b.peer.conditions
        assert b.rescuer.spell_slots == {'1st': 1}
        assert b.rolls == before_round


@pytest.mark.parametrize('native_boss', ['enemy-counter', 'counter-counter'], indirect=True)
async def test_same_falls_counterspell_preserves_both_targets(client, db_session, native_boss):
    b = native_boss
    _, peer_drop = await prepare_peer_drop(db_session, b)
    countered = b.mode == 'enemy-counter'
    if countered:
        b.queues[6].extend([2, 5])
    endpoint, root, prompt, dice_start = await open_action(client, db_session, b)
    assert offer_targets(prompt) == {b.ward.id, b.peer.id}
    cast = reaction(b, b.rescuer, prompt, 'feather_fall', target_id=b.ward.id,
        feather_fall_target_ids=[b.ward.id, b.peer.id])
    opened = await post(client, b, 'cast-group', '/reaction', b.guest, cast)
    await state(db_session, b)
    assert b.rescuer.spell_slots == {'1st': 1}
    assert enemy(b, b.counter_id)['spell_slots'].get('3rd', 0) == 0
    choices = [(b.guest, cast)]
    if countered:
        assert not opened.get('pending_counterspell')
    else:
        assert opened['pending_counterspell']
        assert b.ward.hp_current == b.peer.hp_current == 88
        assert b.rolls[dice_start:] == ACTION_DICE
        snapshot = await state(db_session, b)
        await replay(client, b, 'paid-awaiting-counter-counter', '/reaction', b.guest, cast)
        assert await state(db_session, b) == snapshot
        view = await get(client, b, 'backup-counterspell', b.host)
        pending = view['turn_states'][b.backup.id]['pending_spell_reaction']
        counter = reaction(b, b.backup, pending, 'counterspell', target_id=b.counter_id, spell_slot_level=3)
        await require_no_spend(client, db_session, b, counter, 'wrong-counterspell-seat', 403)
        await post(client, b, 'stop-counterspell', '/reaction', b.host, counter)
        choices.append((b.host, counter))

    committed = await state(db_session, b)
    resolved = await replay(client, b, 'exact-boss-terminal', endpoint, b.host, root)
    for headers, choice in choices:
        reply = await replay(client, b, 'exact-choice-terminal', '/reaction', headers, choice)
        assert not reply.get('pending_counterspell') and not reply.get('reaction_prompt')
    assert await state(db_session, b) == committed
    assert b.rescuer.spell_slots == {'1st': 1}
    assert b.ward.hp_current == b.peer.hp_current == (81 if countered else 88)
    require_fall_result(b, resolved, b.ward, b.drop, protected=not countered)
    require_fall_result(b, resolved, b.peer, peer_drop, protected=not countered)
    assert b.rolls[dice_start:] == ACTION_DICE + ([*DROP_DICE, (6, 2), (6, 5)] if countered else [])
    assert enemy(b, b.source_id)['legendary_action_uses_remaining'] == 1
    if b.backup:
        assert b.backup.spell_slots.get('3rd', 0) == 0


@pytest.mark.parametrize('native_boss', ['two-falls'], indirect=True)
async def test_unselected_faller_keeps_original_concentration_choice(client, db_session, native_boss):
    b = native_boss
    _, peer_drop = await prepare_peer_drop(db_session, b)
    b.ward.concentration = 'Bless'
    b.queues[20].extend([20, 1, 20])
    await db_session.commit()
    endpoint, root, prompt, dice_start = await open_action(client, db_session, b, prefall_checks=[(20, 20)])
    assert offer_targets(prompt) == {b.ward.id, b.peer.id}
    cast = reaction(b, b.rescuer, prompt, 'feather_fall', target_id=b.ward.id,
        feather_fall_target_ids=[b.peer.id])
    await post(client, b, 'choose-peer', '/reaction', b.guest, cast)
    await state(db_session, b)
    assert b.ward.hp_current == 81 and b.ward.concentration == 'Bless'
    assert b.peer.hp_current == 88
    view = await get(client, b, 'ward-choice-owner', b.host)
    concentration = view['turn_states'][b.ward.id]['pending_indomitable']
    assert concentration['save_result']['ability'] == 'con'
    assert concentration['save_result']['dc'] == 10
    reroll = reaction(b, b.ward, concentration, 'indomitable')
    await post(client, b, 'keep-ward-concentration', '/reaction', b.host, reroll)
    terminal = await state(db_session, b)
    final = await replay(client, b, 'boss-after-concentration', endpoint, b.host, root)
    await replay(client, b, 'cast-after-concentration', '/reaction', b.guest, cast)
    await replay(client, b, 'ward-reroll-exact', '/reaction', b.host, reroll)
    assert await state(db_session, b) == terminal
    assert b.ward.concentration == 'Bless' and b.ward.class_resources['indomitable_remaining'] == 0
    require_fall_result(b, final, b.ward, b.drop, protected=False)
    require_fall_result(b, final, b.peer, peer_drop, protected=True)
    assert b.rolls[dice_start:] == [*ACTION_DICE, (20, 20), *DROP_DICE, (20, 1), (20, 20)]

@pytest.mark.parametrize('native_boss', ['counter-counter'], indirect=True)
async def test_unselected_faller_is_reoffered_to_a_second_feather_caster(client, db_session, native_boss):
    b = native_boss
    _, peer_drop = await prepare_peer_drop(db_session, b)
    enemies = deepcopy(b.session.game_state['enemies'])
    counter_wizard = next(row for row in enemies if row['id'] == b.counter_id)
    counter_wizard['spell_slots'] = {}
    b.session.game_state = {**b.session.game_state, 'enemies': enemies}
    b.backup.known_spells = b.backup.prepared_spells = ['Feather Fall']
    b.backup.spell_slots = {'1st': 1}
    b.backup.equipment = {'gear': ['Small Feather']}
    b.combat.entity_positions = {**b.combat.entity_positions, b.backup.id: {'x': 12, 'y': 7, 'z': 20}}
    await db_session.commit()

    endpoint, root, first, dice_start = await open_action(client, db_session, b)
    assert offer_targets(first) == {b.ward.id, b.peer.id}
    cast_peer = reaction(b, b.rescuer, first, 'feather_fall', target_id=b.ward.id,
        feather_fall_target_ids=[b.peer.id])
    await post(client, b, 'first-caster-selects-peer', '/reaction', b.guest, cast_peer)
    await state(db_session, b)
    assert b.ward.hp_current == b.peer.hp_current == 88
    assert b.rescuer.spell_slots == {'1st': 1}
    assert b.backup.spell_slots == {'1st': 1}
    assert not get_turn_state(b.combat, b.backup.id).get('reaction_used')
    assert b.rolls[dice_start:] == ACTION_DICE
    other_view = await get(client, b, 'pending-other-caster', b.host)
    second = other_view['turn_states'][b.backup.id]['pending_attack_reaction']
    assert second['pending_reaction_id'] != first['pending_reaction_id']
    assert offer_targets(second) == {b.ward.id}
    initial_view = await get(client, b, 'pending-hidden-from-first-caster', b.guest)
    assert not (initial_view['turn_states'].get(b.backup.id) or {}).get('pending_attack_reaction')
    cast_ward = reaction(b, b.backup, second, 'feather_fall', target_id=b.ward.id,
        feather_fall_target_ids=[b.ward.id])
    await require_no_spend(client, db_session, b, cast_ward, 'wrong-seat-for-reoffer', 403)
    await require_no_spend(client, db_session, b, {**cast_ward, 'feather_fall_target_ids': [b.peer.id]},
        'protected-peer-cannot-be-reselected', 409, headers=b.host)
    await post(client, b, 'second-caster-selects-ward', '/reaction', b.host, cast_ward)

    terminal = await state(db_session, b)
    final = await replay(client, b, 'original-after-two-casts', endpoint, b.host, root)
    await replay(client, b, 'first-cast-after-terminal', '/reaction', b.guest, cast_peer)
    await replay(client, b, 'second-cast-after-terminal', '/reaction', b.host, cast_ward)
    assert await state(db_session, b) == terminal
    assert b.rescuer.spell_slots == {'1st': 1}
    assert b.backup.spell_slots.get('1st', 0) == 0
    assert get_turn_state(b.combat, b.rescuer.id)['reaction_used']
    assert get_turn_state(b.combat, b.backup.id)['reaction_used']
    assert b.ward.hp_current == b.peer.hp_current == 88
    require_fall_result(b, final, b.ward, b.drop, protected=True)
    require_fall_result(b, final, b.peer, peer_drop, protected=True)
    assert b.rolls[dice_start:] == ACTION_DICE
