"""Keep both passengers on the same paid ordinary movement and Feather Fall chain."""
from copy import deepcopy

import pytest

from services.combat_command_service import combat_receipt
from services.combat_fall_move_service import is_falling_under_protection
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state
from services.instant_counterspell_service import windows
from services.long_casting_clock_service import finish_combat_clock, world_tick
from tests.integration.test_enemy_ai_ordinary_dragged_feather_fall_267 import (
    assert_terminal_replay, prepare_ai_drag,
)
from tests.integration.test_enemy_ally_reaction_dragged_feather_fall_276 import _add_rescuers
from tests.integration.test_enemy_ally_thunderwave_feather_fall_272 import slots
from tests.integration.test_enemy_dragged_feather_fall_262 import request, snapshot
from tests.integration.test_enemy_reaction_move_group_feather_fall_326 import (
    SECOND, SECOND_EDGE, place_second_passenger,
)
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401
from tests.integration.test_voluntary_drag_feather_fall_247 import ACTUAL_FALL_DICE, CARRIER_DROP, PASSENGER_DROP


pytestmark = [pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)]


def enemy(encounter, identity):
    return next(row for row in encounter.session.game_state['enemies'] if row['id'] == identity)


async def arrange(db, fixture, monkeypatch, mode):
    observed = mode in {'backup', 'both-countered'}
    steps = 2 if observed else 1
    encounter, command, plan, observer_auth = await prepare_ai_drag(
        db, fixture, monkeypatch, 'counterspell' if observed else 'automatic', steps=steps)
    combat, session = encounter.combat, encounter.session
    backup = None
    if observed or mode == 'range':
        rule = {'slots': (0, 1), 'offset': (0, 2) if observed else (13, 0)}
        backup, = await _add_rescuers(db, fixture, (rule,), PASSENGER_DROP)
    edge = {**SECOND_EDGE, 'x': 5} if mode == 'range' else SECOND_EDGE
    await place_second_passenger(db, fixture, edge)
    hero = fixture[3]
    combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 9, 'y': 9, 'z': 20},
        SECOND: {**edge, 'x': edge['x'] + steps}}
    if mode in {'range', 'empty'}:
        world = deepcopy(session.game_state)
        world['enemies'][0]['spell_slots'] = slots(0, 0)
        session.game_state = world
    alternate = fixture[6]
    if observed:
        combat.grid_data = {**combat.grid_data, '3_8': 'wall'}
        combat.entity_positions = {**combat.entity_positions, alternate.id: {'x': 1, 'y': 10, 'z': 20}}
        alternate.char_class, alternate.level = 'Wizard', 5
        alternate.known_spells = alternate.prepared_spells = ['Counterspell']
        alternate.spell_slots = {'3rd': 1}
    await db.commit()
    return encounter, command, plan, observer_auth, backup, alternate, edge, steps


def assert_paid_step(battle, response, targets, *, waiting, steps):
    state = get_turn_state(battle.combat, battle.carrier.id)
    assert state['action_used'] and state['disengaged'] and state['movement_used'] == 2 * steps
    assert not state.get('reaction_used')
    assert bool(movement_frame(battle.combat, battle.carrier.id, 0)) is waiting
    assert bool(response['pending_movement']) is waiting
    assert response['entity_positions'][battle.carrier.id] == CARRIER_DROP
    dragged = {row['target_id']: row for row in response['grapple_drag']['targets']}
    assert set(dragged) == set(targets)
    for identity, position in targets.items():
        row = dragged[identity]
        assert row['steps'] == steps and row['distance_ft'] == steps * 5
        assert (row['to']['x'], row['to']['y']) == (position['x'], position['y'])
    if not waiting:
        assert response['movement_stop']['reason'] == 'fall'


@pytest.mark.parametrize('mode', ['automatic', 'empty', 'range', 'backup', 'both-countered'])
async def test_delegated_drag_keeps_both_original_falls_on_one_paid_move(
        client, db_session, authored_reaction_drop, monkeypatch, mode):
    battle, command, plan, observer_auth, backup, alternate, edge, steps = await arrange(
        db_session, authored_reaction_drop, monkeypatch, mode)
    combat, session = battle.combat, battle.session
    targets = {battle.target_id: PASSENGER_DROP, SECOND: edge}

    opened = await request(client, battle, '/ai-turn', battle.host, command)
    await snapshot(db_session, battle)
    if observer_auth:
        assert_paid_step(battle, opened, targets, waiting=True, steps=steps)
        assert opened['pending_counterspell'] and not opened.get('reaction_prompt')
        assert all(combat.entity_positions[identity] == point for identity, point in targets.items())
        assert battle.rolls == battle.original_rolls
        lead, = windows(session).values()
        assert (lead.caster_id, lead.reactor_id) == (battle.target_id, battle.observer.id)
        assert lead.stack[0].spell_level == 1
        assert set(lead.cast_state['payment']['target_ids']) == set(targets)
        paid_move = deepcopy(movement_frame(combat, battle.carrier.id, 0)['request'])
        assert enemy(battle, battle.target_id)['spell_slots'] == slots(0, 1)
        assert enemy(battle, backup)['spell_slots'] == slots(0, 1)
        opening_state = await snapshot(db_session, battle)
        assert await request(client, battle, '/ai-turn', battle.host, command) == opened
        assert await snapshot(db_session, battle) == opening_state

        board = await request(client, battle, '', observer_auth)
        prompt = board['turn_states'][battle.observer.id]['pending_spell_reaction']
        first = choice(battle.observer, combat, prompt, 'counterspell', spell_slot_level=3)
        first_answer = await request(client, battle, '/reaction', observer_auth, first)
        await snapshot(db_session, battle)
        assert first_answer['reaction_effect']['outcome'] == 'countered'
        assert battle.observer.spell_slots == {'3rd': 0}
        assert first_answer['pending_movement'] and first_answer['pending_counterspell']
        assert not first_answer.get('reaction_prompt') and battle.rolls == battle.original_rolls

        second, = windows(session).values()
        assert (second.caster_id, second.reactor_id) == (backup, alternate.id)
        assert second.stack[0].spell_level == 2 and second.pending_spell_id != lead.pending_spell_id
        assert second.cast_state['fall_snapshot']['events'] == lead.cast_state['fall_snapshot']['events']
        assert set(second.cast_state['payment']['target_ids']) == set(targets)
        assert enemy(battle, backup)['spell_slots'] == slots(0, 0)
        assert movement_frame(combat, battle.carrier.id, 0)['request'] == paid_move
        assert all(combat.entity_positions[identity] == point for identity, point in targets.items())
        second_board = await request(client, battle, '', battle.host)
        second_prompt = second_board['turn_states'][alternate.id]['pending_spell_reaction']
        assert second_prompt['pending_reaction_id'] == second.reaction_id
        second_state = await snapshot(db_session, battle)
        successor = await request(client, battle, '/ai-turn', battle.host, command)
        assert successor['pending_movement'] and successor['pending_counterspell']
        assert successor['reaction_prompt']['pending_reaction_id'] == second.reaction_id
        assert await request(client, battle, '/ai-turn', battle.host, command) == successor
        assert await request(client, battle, '/reaction', observer_auth, first) == first_answer
        assert await snapshot(db_session, battle) == second_state

        countered = mode == 'both-countered'
        answer = choice(alternate, combat, second_prompt, 'counterspell' if countered else 'decline',
            **({'spell_slot_level': 3} if countered else {}))
        second_answer = await request(client, battle, '/reaction', battle.host, answer)
        assert second_answer['reaction_effect']['outcome'] == ('countered' if countered else 'resolved')
        assert set(second_answer['reaction_effect']['target_ids']) == set(targets)
        assert not second_answer['pending_movement'] and not second_answer.get('pending_counterspell')
        await db_session.refresh(alternate)
        assert alternate.spell_slots == {'3rd': int(not countered)}
        terminal = await request(client, battle, '/ai-turn', battle.host, command)
    else:
        terminal = opened

    await snapshot(db_session, battle)
    assert_paid_step(battle, terminal, targets, waiting=False, steps=steps)
    assert not windows(session)
    protected = {'automatic': set(targets), 'backup': set(targets), 'range': {SECOND}}.get(mode, set())
    for identity, point in targets.items():
        expected_hp, expected_z = (100, 20) if identity in protected else (93, 0)
        assert (enemy(battle, identity)['hp_current'], combat.entity_positions[identity]) == (
            expected_hp, {**point, 'z': expected_z})
        assert is_falling_under_protection(session, combat, identity) is (identity in protected)
        assert ('prone' in enemy(battle, identity)['conditions']) is (identity not in protected)
    assert enemy(battle, SECOND)['spell_slots'] == slots(0, 0)
    if mode not in {'range', 'empty'}:
        assert enemy(battle, battle.target_id)['spell_slots'] == slots(0, 1)
        assert get_turn_state(combat, battle.target_id)['reaction_used']
    if backup:
        assert enemy(battle, backup)['spell_slots'] == slots(0, 0)
        assert get_turn_state(combat, backup)['reaction_used']
    assert battle.rolls == battle.original_rolls + ACTUAL_FALL_DICE * (len(targets) - len(protected))
    settled = await snapshot(db_session, battle)
    if observer_auth:
        first_replay = await request(client, battle, '/reaction', observer_auth, first)
        assert first_replay['reaction_effect'] == first_answer['reaction_effect']
        assert not first_replay['pending_movement'] and not first_replay.get('pending_counterspell')
        assert await request(client, battle, '/reaction', battle.host, answer) == second_answer
    assert await snapshot(db_session, battle) == settled
    await assert_terminal_replay(db_session, client, battle, command, terminal, plan)


async def test_closing_the_grouped_drag_replays_the_ai_turn_and_paid_counterspell(
        client, db_session, authored_reaction_drop, monkeypatch):
    battle, command, plan, observer_auth, backup, alternate, edge, steps = await arrange(
        db_session, authored_reaction_drop, monkeypatch, 'backup')
    combat, session = battle.combat, battle.session
    targets = {battle.target_id: PASSENGER_DROP, SECOND: edge}
    opening = await request(client, battle, '/ai-turn', battle.host, command)
    await snapshot(db_session, battle)
    assert_paid_step(battle, opening, targets, waiting=True, steps=steps)
    first, = windows(session).values()
    assert set(first.cast_state['payment']['target_ids']) == set(targets)
    move_id = movement_frame(combat, battle.carrier.id, 0)['request']['request_id']
    board = await request(client, battle, '', observer_auth)
    prompt = board['turn_states'][battle.observer.id]['pending_spell_reaction']
    answer = choice(battle.observer, combat, prompt, 'counterspell', spell_slot_level=3)
    accepted = await request(client, battle, '/reaction', observer_auth, answer)
    await snapshot(db_session, battle)
    successor, = windows(session).values()
    assert accepted['reaction_effect']['outcome'] == 'countered' and accepted['pending_counterspell']
    assert (successor.caster_id, successor.reactor_id) == (backup, alternate.id)
    assert set(successor.cast_state['payment']['target_ids']) == set(targets)
    before = deepcopy(combat.entity_positions)
    tick = world_tick(session)
    await finish_combat_clock(db_session, session, combat)
    assert movement_frame(combat, battle.carrier.id, 0) is None
    assert before == combat.entity_positions
    assert get_turn_state(combat, battle.carrier.id)['movement_used'] == 2 * steps
    spent_reactions = (battle.target_id, backup, battle.observer.id)
    assert all(get_turn_state(combat, actor)['reaction_used'] for actor in spent_reactions)
    assert not get_turn_state(combat, alternate.id)['reaction_used']
    assert all(not is_falling_under_protection(session, combat, target) for target in targets)
    await db_session.delete(combat)
    await db_session.commit()
    await db_session.refresh(session)
    assert not session.combat_active and not windows(session) and world_tick(session) == tick + 1
    assert {target: enemy(battle, target)['hp_current'] for target in targets} == dict.fromkeys(targets, 100)
    assert enemy(battle, battle.target_id)['spell_slots'] == slots(0, 1)
    assert enemy(battle, backup)['spell_slots'] == slots(0, 0)
    assert battle.observer.spell_slots == {'3rd': 0} and alternate.spell_slots == {'3rd': 1}
    saved = deepcopy(session.game_state)

    terminal = await request(client, battle, '/ai-turn', battle.host, command)
    settled_answer = await request(client, battle, '/reaction', observer_auth, answer)
    assert settled_answer['reaction_effect'] == accepted['reaction_effect']
    assert await request(client, battle, '/ai-turn', battle.host, command) == terminal
    assert await request(client, battle, '/reaction', observer_auth, answer) == settled_answer
    await db_session.refresh(session)
    assert battle.rolls == battle.original_rolls and session.game_state == saved
    plan.assert_awaited_once()

    original_move = combat_receipt(session, f'move:{move_id}').response
    cases = {'ai-turn': terminal, 'move': original_move, 'counterspell': settled_answer,
        'counterspell.movement_result': settled_answer['movement_result']}
    stale = []
    for label, response in cases.items():
        assert response['combat_over'] and not response['pending_movement']
        assert not response.get('reaction_prompt') and not response.get('pending_counterspell')
        assert response['entity_positions'] == before
        for field in ('movement', 'dice_result', 'special_action'):
            if (response.get(field) or {}).get('pending'):
                stale.append(f'{label}.{field}.pending')
    assert not stale, ', '.join(stale)
