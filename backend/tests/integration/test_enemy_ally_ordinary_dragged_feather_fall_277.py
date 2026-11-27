"""Hostile allies protect an actual passenger during paid ordinary movement."""
from copy import deepcopy

import pytest

from services.combat_death_save_service import turn_token
from services.combat_fall_move_service import is_falling_under_protection
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state
from services.instant_counterspell_service import windows
from tests.integration.test_enemy_ai_ordinary_dragged_feather_fall_267 import prepare_ai_drag
from tests.integration.test_enemy_dragged_feather_fall_262 import prepare_enemy_drag, request, snapshot
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401
from tests.integration.test_voluntary_drag_feather_fall_247 import ACTUAL_FALL_DICE, CARRIER_DROP, PASSENGER_DROP

pytestmark = [
    pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True),
]
ALLY = 'hostile-ordinary-drag-rescuer-277'


async def prepare(db, fixture, monkeypatch, source, *, limit='eligible', mode='automatic', steps=1):
    if source == 'human':
        battle = await prepare_enemy_drag(db, fixture, mode, safe_steps=steps - 1)
        route, operator, command, planner = '/move', battle.guest, battle.move, None
        observer = battle.host
    else:
        battle, command, planner, observer = await prepare_ai_drag(
            db, fixture, monkeypatch, mode, steps=steps)
        route, operator = '/ai-turn', battle.host

    world = deepcopy(battle.session.game_state)
    target, = world['enemies']
    target['spell_slots'] = {'1st': int(limit == 'self-eligible'), '2nd': 0}
    rescuer = {**deepcopy(target), 'id': ALLY, 'name': 'Ledge rescuer',
        'spell_slots': {'1st': int(limit not in {'no-slot', 'second-slot'}),
                        '2nd': int(limit != 'no-slot')},
        'conditions': [], 'condition_durations': {}, 'hp_current': 100}
    if limit == 'no-material':
        rescuer['equipment'] = {}
    point = {**PASSENGER_DROP, **({'x': 17} if limit == '65-feet' else {'y': 9})}
    battle.session.game_state = {**world, 'enemies': [target, rescuer]}
    combat = battle.combat
    combat.entity_positions = {**combat.entity_positions, ALLY: point}
    # Do not let the newly added ally start a turn as the paid AI move finishes.
    combat.turn_order = [{'character_id': ALLY, 'name': rescuer['name'], 'initiative': 20,
        'is_enemy': True, 'is_player': False}, *combat.turn_order]
    combat.current_turn_index += 1
    turns = deepcopy(combat.turn_states)
    if source == 'human':
        # Old compatible saves omit the optional Disengage flag before a character acts.
        turns[battle.carrier.id].pop('disengaged', None)
    turns[ALLY] = {**get_turn_state(combat, ALLY), 'reaction_used': limit == 'spent-reaction'}
    combat.turn_states = turns
    command['expected_turn_token'] = turn_token(combat)
    await db.commit()
    return battle, route, operator, command, planner, observer, point


def assert_move(battle, response, *, steps, waiting, source):
    assert bool(response['pending_movement']) is waiting
    assert response['entity_positions'][battle.carrier.id] == CARRIER_DROP
    carrier = get_turn_state(battle.combat, battle.carrier.id)
    assert carrier['movement_used'] == 2 * steps
    assert not carrier.get('reaction_used') and battle.carrier.hp_current == 30
    assert bool(movement_frame(battle.combat, battle.carrier.id, 0)) is waiting
    if source == 'human':
        assert response['movement_used'] == response['movement_cost'] == 2 * steps
        points = [(p['x'], p['y']) for p in response['movement_path']]
        assert points == [(x, 6) for x in range(3 + steps, 3, -1)]
    else:
        assert carrier['action_used'] and carrier['disengaged']
        assert bool(carrier.get('ai_attack_continuation')) is waiting
    drag, = response['grapple_drag']['targets']
    assert (drag['target_id'], drag['steps'], drag['distance_ft']) == (battle.target_id, steps, 5 * steps)
    assert drag['applied'] and (drag['to']['x'], drag['to']['y']) == (4, 7)
    if not waiting:
        assert response['movement_stop']['reason'] == 'fall'


def assert_fall(battle, point, *, protected, waiting=False, limit='eligible', countered=False):
    enemies = {enemy['id']: enemy for enemy in battle.session.game_state['enemies']}
    target, rescuer = enemies[battle.target_id], enemies[ALLY]
    remains_high = protected or waiting
    self_cast = limit == 'self-eligible'
    ally_cast = (protected or waiting or countered) and not self_cast
    spent_1st = ally_cast and limit != 'second-slot'
    spent_2nd = ally_cast and limit == 'second-slot'
    slot_1st = int(limit not in {'no-slot', 'second-slot'} and not spent_1st)
    slot_2nd = int(limit != 'no-slot' and not spent_2nd)
    observed = (battle.combat.entity_positions[battle.target_id], target['hp_current'],
        rescuer['spell_slots'], battle.rolls[len(battle.original_rolls):])
    assert observed == ({**PASSENGER_DROP, 'z': 20 if remains_high else 0},
        100 if remains_high else 93, {'1st': slot_1st, '2nd': slot_2nd}, [] if remains_high else ACTUAL_FALL_DICE), (
            'Ordinary drag must use the legal rescuer and apply the result to the passenger', observed)
    assert rescuer['hp_current'] == 100 and battle.combat.entity_positions[ALLY] == point
    assert target['spell_slots'] == {'1st': 0, '2nd': 0}
    assert bool(get_turn_state(battle.combat, battle.target_id).get('reaction_used')) is self_cast
    assert bool(get_turn_state(battle.combat, ALLY).get('reaction_used')) is (ally_cast or limit == 'spent-reaction')
    assert ('prone' in target['conditions']) is not remains_high
    assert ('grappled' in target['conditions']) is remains_high
    assert is_falling_under_protection(battle.session, battle.combat, battle.target_id) is protected
    assert not is_falling_under_protection(battle.session, battle.combat, ALLY)


@pytest.mark.parametrize('source', ['human', 'ai'])
@pytest.mark.parametrize('limit', [
    'eligible', 'second-slot', 'no-slot', '65-feet', 'spent-reaction', 'no-material', 'self-eligible',
])
async def test_ordinary_drag_selects_only_a_legal_hostile_rescuer(
        client, db_session, authored_reaction_drop, monkeypatch, source, limit):
    battle, route, operator, command, planner, _, point = await prepare(
        db_session, authored_reaction_drop, monkeypatch, source, limit=limit)
    result = await request(client, battle, route, operator, command)
    final = await snapshot(db_session, battle)
    assert_move(battle, result, steps=1, waiting=False, source=source)
    assert_fall(battle, point, protected=limit in {'eligible', 'second-slot', 'self-eligible'}, limit=limit)
    assert not windows(battle.session)
    assert await request(client, battle, route, operator, command) == result
    assert await snapshot(db_session, battle) == final
    if planner is not None:
        planner.assert_awaited_once()


@pytest.mark.parametrize('source', ['human', 'ai'])
@pytest.mark.parametrize('mode,steps', [('decline', 1), ('counterspell', 2)])
async def test_ordinary_drag_keeps_original_move_and_actual_rescuer_choice(
        client, db_session, authored_reaction_drop, monkeypatch, source, mode, steps):
    battle, route, operator, command, planner, observer, point = await prepare(
        db_session, authored_reaction_drop, monkeypatch, source, mode=mode, steps=steps)
    opened = await request(client, battle, route, operator, command)
    waiting = await snapshot(db_session, battle)
    assert opened.get('pending_counterspell'), (
        'A legal independent Feather Fall caster did not open the observer window',
        battle.combat.entity_positions[battle.target_id], battle.rolls[len(battle.original_rolls):])
    assert not opened.get('reaction_prompt')
    assert_move(battle, opened, steps=steps, waiting=True, source=source)
    assert_fall(battle, point, protected=False, waiting=True)
    window, = windows(battle.session).values()
    assert (window.caster_id, window.reactor_id) == (ALLY, battle.observer.id)
    assert window.pending_snapshot['target_id'] == battle.target_id
    assert window.stack[0].side == 'enemy' and window.stack[0].spell_level == 1
    public_board = await request(client, battle, '', operator)
    assert not public_board['turn_states'][battle.observer.id].get('pending_spell_reaction')
    observer_board = await request(client, battle, '', observer)
    prompt = observer_board['turn_states'][battle.observer.id]['pending_spell_reaction']
    assert (prompt['spell_name'], prompt['caster_id'], prompt['pending_reaction_id']) == (
        '羽落术', ALLY, window.reaction_id)
    assert [option['spell_slot_level'] for option in prompt['options'] if option['type'] == 'counterspell'] == [3]

    counters = mode == 'counterspell'
    answer = choice(battle.observer, battle.combat, prompt, mode, **({'spell_slot_level': 3} if counters else {}))
    await request(client, battle, '/reaction', operator, answer, status=403)
    if counters:
        await request(client, battle, '/reaction', observer, {**answer, 'target_id': battle.target_id}, status=409)
    assert await request(client, battle, route, operator, command) == opened
    assert await snapshot(db_session, battle) == waiting

    child = await request(client, battle, '/reaction', observer, answer)
    after_child = await snapshot(db_session, battle)
    effect = child['reaction_effect']
    assert (effect['caster_id'], effect['target_ids'], effect['slot_level_number']) == (ALLY, [battle.target_id], 1)
    assert effect['outcome'] == ('countered' if counters else 'resolved')
    assert not child['pending_movement'] and not child.get('pending_counterspell')
    assert_fall(battle, point, protected=not counters, countered=counters)
    assert battle.observer.spell_slots == {'3rd': int(not counters)}
    assert bool(get_turn_state(battle.combat, battle.observer.id).get('reaction_used')) is counters
    assert not windows(battle.session)
    assert await request(client, battle, '/reaction', observer, answer) == child
    assert await snapshot(db_session, battle) == after_child

    terminal = await request(client, battle, route, operator, command)
    after_terminal = await snapshot(db_session, battle)
    assert_move(battle, terminal, steps=steps, waiting=False, source=source)
    assert await request(client, battle, route, operator, command) == terminal
    assert await request(client, battle, '/reaction', observer, answer) == child
    assert await snapshot(db_session, battle) == after_terminal
    if planner is not None:
        planner.assert_awaited_once()
