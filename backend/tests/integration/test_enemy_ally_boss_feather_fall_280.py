"""Native legendary and lair damage, displacement, and hostile Feather Fall."""

from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.combat_fall_move_service import is_falling_under_protection
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.instant_counterspell_service import windows
from tests.integration.test_boss_feather_fall_179 import (
    enemy, get, native_boss, post, reaction, state, upload_env,  # noqa: F401
)
from tests.integration.test_boss_simultaneous_feather_fall_243 import prepare_peer_drop
from tests.integration.test_long_casting_counterspell import choice as counter_choice


pytestmark = [pytest.mark.integration, pytest.mark.parametrize(
    'native_boss', ['two-falls', 'lair-cast'], indirect=True, ids=['legendary', 'lair'])]
FALLERS = ['b280-ledge-guard-1', 'b280-ledge-guard-2']
ALLY = 'b280-hostile-ledge-wizard'
BACKUP = 'b280-hostile-backup'
FALL_DICE = [(6, 3), (6, 4)]
ALLY_POINT = {'x': 12, 'y': 4, 'z': 20}


def npc(identity, name, slots=None, *, spell='Feather Fall'):
    scores = dict(str=10, dex=10, con=10, int=16, wis=10, cha=10)
    actor = {'id': identity, 'name': name, 'hp_current': 100, 'hp_max': 100, 'ac': 10,
        'ability_scores': scores, 'conditions': [], 'condition_durations': {}, 'spell_slots': slots or {}}
    if slots is not None:
        actor.update(char_class='Wizard', known_spells=[spell], prepared_spells=[spell],
            spell_ability='int', equipment={'gear': ['Small Feather']} if spell == 'Feather Fall' else {})
    return actor


async def prepare(db, b, count, *, slots=None, ally_point=None, staggered=False,
        observer=False, fallback=False, nested=False):
    peer_point, peer_drop = await prepare_peer_drop(db, b, later=staggered)
    if staggered and b.kind == 'lair':
        # Pull the second guard two spaces before the occupied source space.
        grid = deepcopy(b.combat.grid_data)
        grid['_authored_fall_cells']['15_5'] = grid['_authored_fall_cells'].pop('14_5')
        b.combat.grid_data = grid
        peer_point, peer_drop = {**peer_point, 'x': 17}, {**peer_drop, 'x': 15}
    targets = FALLERS[:count]
    b.rescuer.known_spells = b.rescuer.prepared_spells = ['Counterspell'] if observer else []
    b.rescuer.spell_slots = {'3rd': 1} if observer else {}
    if observer:
        b.rescuer.level = 5
    if fallback:
        b.peer.char_class = 'Wizard'
        b.peer.known_spells = b.peer.prepared_spells = ['Feather Fall']
        b.peer.spell_slots = {'1st': 1}
        b.peer.equipment = {'gear': ['Small Feather']}
    b.queues[20].clear()
    b.queues[20].extend([1] * count)
    b.queues[6].clear()
    b.queues[6].extend([6, 6] + [3, 4] * count)

    enemies = deepcopy(b.session.game_state['enemies'])
    source, = enemies
    action, = source[f'{b.kind}_actions']
    fallers = [npc(identity, f'Ledge guard {index}') for index, identity in enumerate(targets, 1)]
    action['target_ids'] = targets
    action['target_names'] = [actor['name'] for actor in fallers]
    ally_slots = {'1st': 0, '2nd': 1} if slots is None else slots
    enemies += [*fallers, npc(ALLY, 'Hostile ledge wizard', ally_slots)]
    if nested:
        enemies.append(npc(BACKUP, 'Hostile backup wizard', {'3rd': 1}, spell='Counterspell'))
    b.session.game_state = {**b.session.game_state, 'enemies': enemies}
    b.combat.entity_positions = {**b.combat.entity_positions,
        b.ward.id: {'x': 18, 'y': 10, 'z': 20},
        b.peer.id: {'x': 13 if fallback else 19, 'y': 6 if fallback else 10, 'z': 20},
        **dict(zip(targets, [b.before, peer_point][:count], strict=True)),
        ALLY: ally_point or ALLY_POINT,
        **({BACKUP: {'x': 11, 'y': 6, 'z': 20}} if nested else {})}
    b.combat.turn_order = [*b.combat.turn_order, *[
        {'character_id': actor['id'], 'name': actor['name'], 'initiative': index,
            'is_enemy': True, 'is_player': False} for index, actor in enumerate(enemies[1:], 1)]]
    await db.commit()
    return targets, [b.drop, peer_drop][:count]


async def open_action(client, db, b, targets):
    dice_at = len(b.rolls)
    ended = await post(client, b, 'real-turn-advance', '/end-turn', b.host,
        {'combat_id': b.combat.id, 'expected_turn_token': turn_token(b.combat), 'request_id': str(uuid4())})
    window = ended[f'{b.kind}_action_prompt']
    assert window['actor_id'] == b.source_id
    assert window['actions'][0]['target_ids'] == targets
    endpoint = f'/{b.kind}-action'
    request = {'combat_id': b.combat.id, 'window_id': window['window_id'], 'action_id': 'c179-move',
        'actor_id' if b.kind == 'legendary' else 'source_id': b.source_id, 'target_ids': targets}
    result = await post(client, b, 'original-authored-boss-action', endpoint, b.host, request)
    await state(db, b)
    assert_paid_action(b, result, targets)
    return endpoint, request, result, dice_at


def assert_paid_action(b, result, targets):
    assert result['damage_roll']['rolls'] == [6, 6] and result['damage_roll']['total'] == 12
    assert [row['target_id'] for row in result['target_results']] == targets
    assert all(not row['save']['success'] for row in result['target_results'])
    if b.kind == 'legendary':
        assert enemy(b, b.source_id)['legendary_action_uses_remaining'] == 1
    else:
        assert b.session.game_state['lair_action_used_round'] == b.combat.round_number
    assert b.ward.hp_current == b.peer.hp_current == b.rescuer.hp_current == 100


def assert_rescuer(b, slots, reacted, *, point=None):
    rescuer = enemy(b, ALLY)
    assert rescuer['hp_current'] == 100 and rescuer['spell_slots'] == slots
    assert bool(get_turn_state(b.combat, ALLY).get('reaction_used')) is reacted
    assert b.combat.entity_positions[ALLY] == (point or ALLY_POINT)
    assert not is_falling_under_protection(b.session, b.combat, ALLY)


def assert_falls(b, result, targets, points, protected, *, staggered=False):
    measured = [(b.combat.entity_positions[identity], enemy(b, identity)['hp_current'],
        bool(is_falling_under_protection(b.session, b.combat, identity))) for identity in targets]
    expected = [({**point, 'z': 20 if saved else 0}, 88 if saved else 81, saved)
        for point, saved in zip(points, protected, strict=True)]
    assert measured == expected, ('Admitted distinct hostile caster omitted by real boss fall',
        b.kind, measured, expected)
    for index, (row, actual) in enumerate(zip(result['target_results'], expected, strict=True)):
        move = row['forced_movement']
        assert move['to'] == actual[0] and move['distance_ft'] == (10 if staggered and index == 1 else 5)
        fall = move['fall']
        assert fall['target_id'] == row['target_id']
        assert bool(fall.get('protected')) is actual[2]
        assert fall.get('final_damage', 0) == (0 if actual[2] else 7)


@pytest.mark.parametrize(('count', 'mode'), [
    (1, 'second'), (2, 'lowest'), (2, 'empty'), (2, 'staggered'), (2, 'range-subset'),
], ids=['single-second-slot', 'same-step-lowest-slot', 'same-step-empty-slots', 'later-step', 'same-step-range-subset'])
async def test_native_boss_ally_rescue_preserves_dice_and_actions(client, db_session, native_boss, count, mode):
    b = native_boss
    staggered = mode == 'staggered'
    slots = {'1st': int(mode == 'lowest'), '2nd': int(mode != 'empty')}
    # The first ledge is exactly 60 feet away, while the simultaneous peer is beyond range.
    point = {'x': 2, 'y': b.drop['y'], 'z': b.drop['z']} if mode == 'range-subset' else None
    targets, points = await prepare(db_session, b, count, slots=slots, ally_point=point, staggered=staggered)
    endpoint, command, result, dice_at = await open_action(client, db_session, b, targets)
    protected = [mode != 'empty'] * count
    if staggered or mode == 'range-subset':
        protected[1] = False
    assert_falls(b, result, targets, points, protected, staggered=staggered)
    if protected[0]:
        slots['1st' if mode == 'lowest' else '2nd'] -= 1
    assert_rescuer(b, slots, protected[0], point=point)
    assert not result.get('pending_counterspell') and not result.get('pending_damage')
    assert not windows(b.session)
    terminal = await state(db_session, b)
    assert await post(client, b, 'exact-original-boss-terminal', endpoint, b.host, command) == result
    assert await state(db_session, b) == terminal
    assert b.rolls[dice_at:] == [(6, 6), (6, 6), *([(20, 1)] * count),
        *(FALL_DICE * protected.count(False))]


@pytest.mark.parametrize('decision', ['decline', 'counter', 'party-fallback', 'counter-counter'])
async def test_native_boss_counterspell_tracks_actual_ally_and_original_action(
        client, db_session, native_boss, decision):
    b = native_boss
    fallback = decision == 'party-fallback'
    nested = decision == 'counter-counter'
    targets, points = await prepare(db_session, b, 2, observer=True, fallback=fallback, nested=nested)
    endpoint, command, opened, dice_at = await open_action(client, db_session, b, targets)
    assert opened.get('pending_counterspell') and opened.get('pending_damage'), (
        'Admitted hostile ally did not open paid boss Feather Fall', b.kind,
        [(b.combat.entity_positions[identity], enemy(b, identity)['hp_current']) for identity in targets])
    assert opened['reaction_prompt'] is None
    assert b.rolls[dice_at:] == [(6, 6), (6, 6), (20, 1), (20, 1)]
    assert [enemy(b, identity)['hp_current'] for identity in targets] == [88, 88]
    assert [b.combat.entity_positions[identity] for identity in targets] == points
    assert_rescuer(b, {'1st': 0, '2nd': 0}, True)
    window, = windows(b.session).values()
    assert window.caster_id == ALLY
    host = await get(client, b, 'non-controller', b.host)
    assert not (host['turn_states'].get(b.rescuer.id) or {}).get('pending_spell_reaction')
    guest = await get(client, b, 'authorized-counter-view', b.guest)
    prompt = guest['turn_states'][b.rescuer.id]['pending_spell_reaction']
    assert prompt['trigger'] == 'spell_cast' and prompt['caster_id'] == ALLY
    assert any(option['type'] == 'counterspell' and option['target_id'] == ALLY for option in prompt['options'])
    declines = decision == 'decline'
    answer = counter_choice(b.rescuer, b.combat, prompt, 'decline' if declines else 'counterspell',
        **({} if declines else {'spell_slot_level': 3}))
    waiting = await state(db_session, b)
    await post(client, b, 'wrong-counter-controller', '/reaction', b.host, answer, 403)
    await post(client, b, 'counter-original-faller-instead-of-caster', '/reaction', b.guest,
        {**answer, 'target_id': targets[0]}, 409)
    assert await post(client, b, 'exact-paid-boss-waiting', endpoint, b.host, command) == opened
    assert await state(db_session, b) == waiting

    if decision == 'counter':
        gameplay = read_gameplay_state(b.session)
        key = f"boss-window:{b.combat.id}:{b.kind}:{command['window_id']}"
        receipt = gameplay.adjudication.combat_commands[key]
        original = receipt.fingerprint
        receipt.fingerprint = '0' * 64
        write_gameplay_state(b.session, gameplay)
        await db_session.commit()
        invalid = await state(db_session, b)
        await post(client, b, 'counter-changed-boss-receipt', '/reaction', b.guest, answer, 409)
        assert await state(db_session, b) == invalid
        gameplay = read_gameplay_state(b.session)
        gameplay.adjudication.combat_commands[key].fingerprint = original
        write_gameplay_state(b.session, gameplay)
        await db_session.commit()
        assert await state(db_session, b) == waiting

    response = await post(client, b, 'resolve-actual-hostile-caster', '/reaction', b.guest, answer)
    await state(db_session, b)
    effect = response['reaction_effect']
    assert effect['caster_id'] == ALLY and effect['target_ids'] == targets
    assert effect['outcome'] == ('resolved' if declines or nested else 'countered')
    if nested:
        assert enemy(b, BACKUP)['spell_slots'] == {'3rd': 0}
        assert get_turn_state(b.combat, BACKUP)['reaction_used']
    if fallback:
        player = await get(client, b, 'party-fallback-view', b.host)
        fall = player['turn_states'][b.peer.id]['pending_attack_reaction']
        assert fall['trigger'] == 'fall_damage' and fall['target_id'] == targets[0]
        rescue = reaction(b, b.peer, fall, 'feather_fall', target_id=targets[0], feather_fall_target_ids=targets)
        rescues = await post(client, b, 'party-fallback-casts-on-original-group', '/reaction', b.host, rescue)
        assert rescues['reaction_effect']['target_ids'] == targets
        await state(db_session, b)
        assert b.peer.spell_slots == {'1st': 0}
        assert await post(client, b, 'exact-party-fallback', '/reaction', b.host, rescue) == rescues
    snapshot = await state(db_session, b)
    terminal = await post(client, b, 'exact-original-boss-terminal', endpoint, b.host, command)
    retried = await post(client, b, 'exact-original-counter-choice-terminal', '/reaction', b.guest, answer)
    assert not retried.get('pending_counterspell') and not retried.get('reaction_prompt')
    if not fallback:
        assert retried == response
    assert await state(db_session, b) == snapshot
    assert_paid_action(b, terminal, targets)
    protected = decision != 'counter'
    assert_falls(b, terminal, targets, points, [protected, protected])
    assert b.rescuer.spell_slots == {'3rd': int(declines)}
    assert_rescuer(b, {'1st': 0, '2nd': 0}, True)
    assert not windows(b.session) and not terminal.get('pending_damage')
    assert b.rolls[dice_at:] == [(6, 6), (6, 6), (20, 1), (20, 1),
        *(FALL_DICE * (0 if protected else 2))]


async def test_same_step_six_fallers_spend_one_reaction_and_protect_the_caster(
        client, db_session, native_boss):
    b = native_boss
    await prepare(db_session, b, 2, slots={'1st': 0, '2nd': 0})
    source = b.combat.entity_positions[b.source_id]
    offsets = [(0, -1), (1, 0), (0, 1), (-1, 0), (1, 1), (-1, -1)]

    def point(vector, spaces):
        dx, dy = vector
        return {'x': source['x'] + spaces * dx, 'y': source['y'] + spaces * dy, 'z': 20}

    targets = [*FALLERS, 'b280-ledge-guard-3', 'b280-ledge-guard-4', 'b280-ledge-guard-5', ALLY]
    fallers = [npc(identity, f'Ledge guard {index}') for index, identity in enumerate(targets[:-1], 1)]
    caster = npc(ALLY, 'Hostile ledge wizard', {'1st': 1, '2nd': 1})
    boss = deepcopy(enemy(b, b.source_id))
    action, = boss[f'{b.kind}_actions']
    action['target_ids'] = targets
    action['target_names'] = [actor['name'] for actor in [*fallers, caster]]
    b.session.game_state = {**b.session.game_state, 'enemies': [boss, *fallers, caster]}
    b.combat.entity_positions = {**b.combat.entity_positions, **{identity: point(vector, 1 if b.kind == 'legendary' else 3)
        for identity, vector in zip(targets, offsets, strict=True)}}
    placed = {row['character_id'] for row in b.combat.turn_order}
    b.combat.turn_order = [*b.combat.turn_order, *[
        {'character_id': actor['id'], 'name': actor['name'], 'initiative': 1,
         'is_enemy': True, 'is_player': False} for actor in fallers if actor['id'] not in placed]]
    points = [point(vector, 2) for vector in offsets]
    grid = deepcopy(b.combat.grid_data)
    template = next(iter(grid['_authored_fall_cells'].values()))
    grid['_authored_fall_cells'] = {
        f"{drop['x']}_{drop['y']}": {**template, 'label': f'Capped group drop {index}'}
        for index, drop in enumerate(points, 1)}
    b.combat.grid_data = grid
    b.queues[20].clear()
    b.queues[20].extend([1] * len(targets))
    b.queues[6].clear()
    b.queues[6].extend([6, 6] + [3, 4] * len(targets))
    await db_session.commit()

    endpoint, command, result, dice_at = await open_action(client, db_session, b, targets)
    assert_falls(b, result, targets, points, [True, True, True, True, False, True])
    assert enemy(b, ALLY)['spell_slots'] == {'1st': 0, '2nd': 1}
    assert get_turn_state(b.combat, ALLY)['reaction_used']
    snapshot = await state(db_session, b)
    assert await post(client, b, 'exact-capped-original-boss-terminal', endpoint, b.host, command) == result
    assert await state(db_session, b) == snapshot
    assert b.rolls[dice_at:] == [(6, 6), (6, 6), *([(20, 1)] * len(targets)), *FALL_DICE]
