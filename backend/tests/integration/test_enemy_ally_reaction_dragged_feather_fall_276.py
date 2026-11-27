"""Native Maneuvering Attack routes can use a distinct hostile Feather Fall caster."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_fall_move_service import is_falling_under_protection
from services.combat_turn_state_service import get_turn_state
from services.instant_counterspell_service import windows
from tests.integration import test_enemy_ai_auto_maneuver_dragged_feather_fall_266 as automatic
from tests.integration import test_enemy_ai_maneuver_dragged_feather_fall_265 as delegated
from tests.integration import test_enemy_reaction_dragged_feather_fall_263 as active
from tests.integration.test_enemy_ally_thunderwave_feather_fall_272 import assert_ally, assert_feather_effect, slots
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401


pytestmark = [pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)]


async def _add_rescuers(db, fixture, rules, edge):
    _, session, combat, *_ = fixture
    world = deepcopy(session.game_state)
    passenger, = world['enemies']
    positions = dict(combat.entity_positions)
    states = dict(combat.turn_states or {})
    order = list(combat.turn_order)
    allies = []
    for index, rule in enumerate(rules):
        identity = str(uuid4())
        dx, dy = rule.get('offset', (0, 2 + index))
        point = {**edge, 'x': edge['x'] + dx, 'y': edge['y'] + dy, 'z': 20}
        assert point not in positions.values()
        allies.append({**deepcopy(passenger), 'id': identity, 'name': f'Maneuver rescuer {index + 1}',
            'hp_current': 100, 'hp_max': 100, 'conditions': [], 'condition_durations': {},
            'prepared_spells': ['Feather Fall'] if rule.get('prepared', True) else ['Shield'],
            'equipment': {'gear': ['Small Feather']} if rule.get('material', True) else {},
            'spell_slots': slots(*rule.get('slots', (1, 1)))})
        positions[identity] = point
        states[identity] = {'reaction_used': rule.get('spent', False)}
        order.append({'character_id': identity, 'name': allies[-1]['name'], 'initiative': 0,
            'is_enemy': True, 'is_player': False})
    world['enemies'].extend(reversed(allies))
    session.game_state = world
    combat.entity_positions, combat.turn_states, combat.turn_order = positions, states, order
    await db.commit()
    return [ally['id'] for ally in allies]


async def _start_active(db, client, fixture, monkeypatch, *rules, self_cast=False, observes=False, group=False):
    start_reaction_move = active.start_reaction_move
    allies = []

    async def start_with_allies(client, fixture):
        allies.extend(await _add_rescuers(db, fixture, rules, active.PASSENGER_DROP))
        return await start_reaction_move(client, fixture)

    monkeypatch.setattr(active, 'start_reaction_move', start_with_allies)
    battle = await active.start_battle(db, client, fixture, slot=self_cast, observes=observes, group=group)
    return battle, allies


async def _start_ai(db, client, fixture, monkeypatch, mode, *, observes):
    engaged = automatic if mode == 'automatic' else delegated
    edge = automatic.HOSTILE_EDGE if mode == 'automatic' else delegated.PASSENGER_DROP
    rule = {'offset': (6, 0)} if mode == 'automatic' else {}
    original = engaged.native
    allies = []

    async def native_with_ally(client, url, endpoint, headers, payload=None, **kwargs):
        if not allies and endpoint == '/ai-turn':
            allies.extend(await _add_rescuers(db, fixture, (rule,), edge))
        return await original(client, url, endpoint, headers, payload, **kwargs)

    monkeypatch.setattr(engaged, 'native', native_with_ally)
    start = automatic.open_turn if mode == 'automatic' else delegated.start
    battle = await start(db, client, fixture, monkeypatch, slots=(0, 0), observes=observes)
    return battle, allies[0]


def _assert_passenger(battle, target, edge, *, landed=False, protected=True, self_cast=False):
    enemy = next(row for row in battle.session.game_state['enemies'] if row['id'] == target)
    expected = {**edge, 'z': 0 if landed else 20}, 78 if landed else 85, slots(0, int(self_cast))
    observed = battle.combat.entity_positions[target], enemy['hp_current'], enemy['spell_slots']
    assert observed == expected, ('The paid reaction move entered the passenger ledge', observed, expected)
    assert bool(get_turn_state(battle.combat, target).get('reaction_used')) is self_cast
    assert is_falling_under_protection(battle.session, battle.combat, target) is protected
    assert ('prone' in enemy['conditions']) is landed


def _assert_move_fall(result, target, caster, *, level, carrier_fell=False):
    hazards = [hazard for hazard in result['hazards'] if hazard.get('target_id') == target]
    hazard, = hazards
    assert hazard['trigger'] == 'fall_damage' and hazard['protected']
    assert_feather_effect(hazard['feather_fall'], caster, target, level=level, outcome='resolved')
    assert sum(hazard['trigger'] == 'fall_damage' for hazard in result['hazards']) == 1 + int(carrier_fell)


@pytest.mark.parametrize('rule,remaining,level,group', [
    ({}, (0, 1), 1, False), ({'offset': (12, 0), 'slots': (0, 1)}, (0, 0), 2, False), ({}, (0, 1), 1, True),
], ids=['first-slot-at-ten-feet', 'second-slot-at-sixty-feet', 'passenger-only-with-carrier-falling'])
async def test_maneuver_passenger_uses_an_independent_rescuer(
        client, db_session, authored_reaction_drop, monkeypatch, rule, remaining, level, group):
    battle, (ally,) = await _start_active(db_session, client, authored_reaction_drop, monkeypatch, rule, group=group)
    settled = await active.snapshot(db_session, battle)
    _assert_passenger(battle, battle.hostile_id, active.PASSENGER_DROP)
    assert_ally(battle, ally, slots(*remaining), reacted=True)
    active.assert_movement(battle, battle.opened, pending=False, carrier_fell=group)
    _assert_move_fall(battle.opened['reaction_effect'], battle.hostile_id, ally, level=level, carrier_fell=group)
    assert battle.rolls[len(battle.original_rolls):] == active.ATTACK_DICE + (active.ACTUAL_FALL_DICE if group else [])
    assert not windows(battle.session)
    assert await active.assert_replays(client, battle, pending=False) == battle.opened
    assert await active.snapshot(db_session, battle) == settled


@pytest.mark.parametrize('rule', [
    {'offset': (13, 0)}, {'slots': (0, 0)}, {'spent': True}, {'material': False}, {'prepared': False},
], ids=['sixty-five-feet', 'exhausted', 'spent-reaction', 'missing-material', 'unprepared'])
async def test_maneuver_passenger_lands_when_no_ally_qualifies(
        client, db_session, authored_reaction_drop, monkeypatch, rule):
    battle, (ally,) = await _start_active(db_session, client, authored_reaction_drop, monkeypatch, rule, observes=True)
    settled = await active.snapshot(db_session, battle)
    active.assert_movement(battle, battle.opened, pending=False)
    active.assert_enemy(battle, paid=False, landed=True, protected=False)
    assert_ally(battle, ally, slots(*rule.get('slots', (1, 1))), reacted=rule.get('spent', False))
    assert battle.observer.spell_slots == {'3rd': 1} and not windows(battle.session)
    assert await active.assert_replays(client, battle, pending=False) == battle.opened
    assert await active.snapshot(db_session, battle) == settled


async def test_maneuver_passenger_uses_saved_initiative_for_eligible_rescuers(
        client, db_session, authored_reaction_drop, monkeypatch):
    battle, (spent, first, later) = await _start_active(
        db_session, client, authored_reaction_drop, monkeypatch, {'spent': True}, {}, {})
    await active.snapshot(db_session, battle)
    _assert_passenger(battle, battle.hostile_id, active.PASSENGER_DROP)
    assert_ally(battle, spent, slots(1, 1), reacted=True)
    assert_ally(battle, first, slots(0, 1), reacted=True)
    assert_ally(battle, later, slots(1, 1), reacted=False)
    active.assert_movement(battle, battle.opened, pending=False)
    _assert_move_fall(battle.opened['reaction_effect'], battle.hostile_id, first, level=1)


async def test_maneuver_passenger_prefers_self_and_resumes_a_self_window_without_ally_fields(
        client, db_session, authored_reaction_drop, monkeypatch):
    battle, (ally,) = await _start_active(
        db_session, client, authored_reaction_drop, monkeypatch, {}, self_cast=True, observes=True)
    await active.snapshot(db_session, battle)
    window, = windows(battle.session).values()
    assert window.caster_id == battle.hostile_id and 'ally_caster_position' not in window.cast_state
    assert 'ally_slot_remaining' not in window.cast_state
    board = await active.native(client, battle.url, '', battle.host)
    prompt = board['turn_states'][battle.observer.id]['pending_spell_reaction']
    decline = choice(battle.observer, battle.combat, prompt, 'decline')
    terminal = await active.native(client, battle.url, '/reaction', battle.host, decline)
    settled = await active.snapshot(db_session, battle)
    _assert_passenger(battle, battle.hostile_id, active.PASSENGER_DROP, self_cast=True)
    assert_ally(battle, ally, slots(1, 1), reacted=False)
    assert_feather_effect(terminal['reaction_effect'], battle.hostile_id, battle.hostile_id, level=1, outcome='resolved')
    active.assert_movement(battle, await active.assert_replays(client, battle, pending=False), pending=False)
    assert await active.native(client, battle.url, '/reaction', battle.host, decline) == terminal
    assert await active.snapshot(db_session, battle) == settled


@pytest.mark.parametrize('answer', ['decline', 'counterspell'])
async def test_maneuver_rescuer_counter_window_keeps_the_three_original_receipts(
        client, db_session, authored_reaction_drop, monkeypatch, answer):
    battle, (ally,) = await _start_active(db_session, client, authored_reaction_drop, monkeypatch, {}, observes=True)
    waiting = await active.snapshot(db_session, battle)
    _assert_passenger(battle, battle.hostile_id, active.PASSENGER_DROP, protected=False)
    active.assert_movement(battle, battle.opened, pending=True)
    assert_ally(battle, ally, slots(0, 1), reacted=True)
    window, = windows(battle.session).values()
    assert (window.caster_id, window.reactor_id) == (ally, battle.observer.id)
    board = await active.native(client, battle.url, '', battle.host)
    prompt = board['turn_states'][battle.observer.id]['pending_spell_reaction']
    assert prompt['caster_id'] == ally and prompt['pending_reaction_id'] == window.reaction_id
    countered = answer == 'counterspell'
    command = choice(battle.observer, battle.combat, prompt, answer, **({'spell_slot_level': 3} if countered else {}))
    await active.native(client, battle.url, '/reaction', battle.guest, command, status=403)
    await active.native(client, battle.url, '/reaction', battle.host, {**command, 'target_id': battle.hostile_id}, status=409)
    assert await active.assert_replays(client, battle, pending=True) == battle.opened
    assert await active.snapshot(db_session, battle) == waiting

    terminal = await active.native(client, battle.url, '/reaction', battle.host, command)
    settled = await active.snapshot(db_session, battle)
    effect = terminal['reaction_effect']
    assert_feather_effect(effect, ally, battle.hostile_id, level=1, outcome='countered' if countered else 'resolved')
    _assert_passenger(battle, battle.hostile_id, active.PASSENGER_DROP, landed=countered, protected=not countered)
    assert_ally(battle, ally, slots(0, 1), reacted=True)
    assert battle.observer.spell_slots == {'3rd': int(not countered)}
    assert battle.rolls[len(battle.original_rolls):] == active.ATTACK_DICE + (active.ACTUAL_FALL_DICE if countered else [])
    movement = await active.assert_replays(client, battle, pending=False)
    active.assert_movement(battle, movement, pending=False)
    assert await active.native(client, battle.url, '/reaction', battle.host, command) == terminal
    assert await active.snapshot(db_session, battle) == settled


async def test_delegated_maneuver_grants_a_paid_reaction_that_allows_hostile_ally_rescue(
        client, db_session, authored_reaction_drop, monkeypatch):
    battle, ally = await _start_ai(db_session, client, authored_reaction_drop, monkeypatch, 'delegated', observes=False)
    await delegated.snapshot(db_session, battle)
    _assert_passenger(battle, battle.hostile, delegated.PASSENGER_DROP)
    assert_ally(battle, ally, slots(0, 1), reacted=True)
    delegated.assert_move(battle, battle.opened, waiting=False)
    _assert_move_fall(battle.opened['reaction_effect'], battle.hostile, ally, level=1)
    assert await delegated.native(client, battle.url, '/reaction', battle.guest, battle.move) == battle.opened
    await delegated.assert_ai_terminal(client, battle, exact_replay=True)
    assert battle.rolls[len(battle.initial):] == delegated.ATTACK_DICE


async def test_automatic_ai_drag_allows_counterspell_against_the_distinct_rescuer(
        client, db_session, authored_reaction_drop, monkeypatch):
    battle, ally = await _start_ai(db_session, client, authored_reaction_drop, monkeypatch, 'automatic', observes=True)
    await automatic.snapshot(db_session, battle)
    _assert_passenger(battle, battle.hostile, automatic.HOSTILE_EDGE, protected=False)
    assert_ally(battle, ally, slots(0, 1), reacted=True)
    automatic.assert_movement(battle, battle.opened, waiting=True)
    board = await automatic.native(client, battle.url, '', battle.observer_headers)
    prompt = board['turn_states'][battle.observer.id]['pending_spell_reaction']
    assert prompt['caster_id'] == ally
    command = choice(battle.observer, battle.combat, prompt, 'counterspell', spell_slot_level=3)
    terminal = await automatic.native(client, battle.url, '/reaction', battle.observer_headers, command)
    assert_feather_effect(terminal['reaction_effect'], ally, battle.hostile, level=1, outcome='countered')
    await automatic.snapshot(db_session, battle)
    _assert_passenger(battle, battle.hostile, automatic.HOSTILE_EDGE, landed=True, protected=False)
    assert_ally(battle, ally, slots(0, 1), reacted=True)
    assert battle.rolls[len(battle.initial):] == automatic.ATTACK_DICE + automatic.ACTUAL_FALL_DICE
    resumed = await automatic.native(client, battle.url, '/ai-turn', battle.host, battle.command)
    automatic.assert_movement(battle, resumed, waiting=False)
    await automatic.assert_terminal_replay(client, db_session, battle, resumed)
