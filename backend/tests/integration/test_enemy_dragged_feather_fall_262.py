"""Native voluntary drag to a ledge where an enemy can cast Feather Fall."""
from copy import deepcopy
from dataclasses import dataclass

import pytest

from models import Character, CombatState, Session
from services.combat_fall_move_service import is_falling_under_protection
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state
from services.instant_counterspell_service import windows
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401
from tests.integration.test_reaction_move_simultaneous_feather_fall_245 import fall_choice
from tests.integration.test_voluntary_drag_feather_fall_247 import (
    ACTUAL_FALL_DICE, CARRIER_DROP, PASSENGER_DROP, move_body, native, prepare_voluntary_drag,
)


pytestmark = [pytest.mark.integration,
              pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)]


@dataclass
class DraggedEnemy:
    session: Session
    combat: CombatState
    carrier: Character
    observer: Character
    target_id: str
    host: dict
    guest: dict
    move: dict
    rolls: list
    original_rolls: list

    @property
    def enemy(self):
        enemy, = self.session.game_state['enemies']
        assert enemy['id'] == self.target_id
        return enemy


async def prepare_enemy_drag(db, fixture, mode, *, layout='passenger', safe_steps=0):
    _, session, combat, _, carrier, observer, former_passenger, host, guest, queues, rolls = fixture
    await prepare_voluntary_drag(db, fixture, layout)
    former_passenger.conditions, former_passenger.condition_durations = [], {}
    observes = mode in {'decline', 'counterspell'}
    observer.known_spells = observer.prepared_spells = ['Counterspell'] if observes else []
    observer.spell_slots = {'3rd': 1} if observes else {}

    state = deepcopy(session.game_state)
    enemy, = state['enemies']
    slot_count = int(mode != 'exhausted')
    enemy.update(char_class='Wizard', level=5, known_spells=['Feather Fall'],
        prepared_spells=['Feather Fall'], equipment={'gear': ['Small Feather']},
        spell_slots={'1st': slot_count, '2nd': slot_count}, conditions=['grappled'],
        condition_durations={'grappled': {'source_id': carrier.id}})
    target_id = enemy['id']
    session.game_state = state
    combat.entity_positions = {**combat.entity_positions,
        former_passenger.id: {'x': 10, 'y': 10, 'z': 20},
        carrier.id: {'x': 5 + safe_steps, 'y': 6, 'z': 20},
        target_id: {'x': 5 + safe_steps, 'y': 7, 'z': 20}}
    states = deepcopy(combat.turn_states)
    states[target_id]['reaction_used'] = False
    combat.turn_states = states
    # Unexpected fall damage is permitted so the unpatched height and HP are observable.
    queues[6].extend(value for _, value in ACTUAL_FALL_DICE * (2 if layout == 'both' else 1))
    await db.commit()
    return DraggedEnemy(session, combat, carrier, observer, target_id, host, guest,
        move_body(combat, carrier), rolls, list(rolls))


async def request(client, battle, path, headers, body=None, *, status=200):
    return await native(client, f'/game/combat/{battle.session.id}', path, headers, body, status=status)


async def snapshot(db, battle):
    for row in (battle.session, battle.combat, battle.carrier, battle.observer):
        await db.refresh(row)
    return deepcopy((battle.session.game_state, battle.combat.entity_positions, battle.combat.turn_states,
        battle.carrier.conditions, battle.carrier.hp_current, battle.observer.spell_slots, battle.rolls))


def assert_paid_steps(battle, response, *, pending, steps=1):
    assert bool(response['pending_movement']) is pending
    assert response['movement_cost'] == response['movement_used'] == 2 * steps
    path = [(cell['x'], cell['y']) for cell in response['movement_path']]
    assert path == [(x, 6) for x in range(3 + steps, 3, -1)]
    assert response['entity_positions'][battle.carrier.id] == CARRIER_DROP
    assert battle.combat.entity_positions[battle.carrier.id] == CARRIER_DROP
    assert get_turn_state(battle.combat, battle.carrier.id)['movement_used'] == 2 * steps
    assert not get_turn_state(battle.combat, battle.carrier.id).get('reaction_used')
    assert battle.carrier.hp_current == 30
    if not pending:
        assert response['movement_stop']['reason'] == 'fall'
        assert movement_frame(battle.combat, battle.carrier.id, 0) is None


def assert_enemy_fall(battle, *, paid, protected, waiting=False):
    height = 20 if protected or waiting else 0
    enemy = battle.enemy
    observed = (battle.combat.entity_positions[battle.target_id], enemy['hp_current'],
        enemy['spell_slots'], battle.rolls[len(battle.original_rolls):])
    assert observed == ({**PASSENGER_DROP, 'z': height}, 100 if height else 93,
        {'1st': 0, '2nd': int(paid)}, [] if height else ACTUAL_FALL_DICE), observed
    assert bool(get_turn_state(battle.combat, battle.target_id).get('reaction_used')) is paid
    assert is_falling_under_protection(battle.session, battle.combat, battle.target_id) is protected
    assert ('grappled' in enemy['conditions']) is bool(height)
    assert ('prone' in enemy['conditions']) is not bool(height)
    grapple = (enemy.get('condition_durations') or {}).get('grappled') or {}
    assert grapple.get('source_id') == (battle.carrier.id if height else None)


@pytest.mark.parametrize('mode', ['exhausted', 'automatic'])
async def test_dragged_hostile_fall_uses_own_lowest_slot_and_one_paid_step(
        client, db_session, authored_reaction_drop, mode):
    battle = await prepare_enemy_drag(db_session, authored_reaction_drop, mode)
    result = await request(client, battle, '/move', battle.guest, battle.move)
    final = await snapshot(db_session, battle)
    assert_paid_steps(battle, result, pending=False)
    protected = mode == 'automatic'
    assert_enemy_fall(battle, paid=protected, protected=protected)
    assert not windows(battle.session)
    assert not get_turn_state(battle.combat, battle.observer.id).get('reaction_used')
    assert await request(client, battle, '/move', battle.guest, battle.move) == result
    assert await snapshot(db_session, battle) == final


@pytest.mark.parametrize('mode,steps', [('decline', 1), ('counterspell', 1), ('counterspell', 2)],
    ids=['decline', 'counterspell', 'second-step-counterspell'])
async def test_dragged_hostile_fall_replays_carrier_move_and_observer_choice(
        client, db_session, authored_reaction_drop, mode, steps):
    battle = await prepare_enemy_drag(db_session, authored_reaction_drop, mode, safe_steps=steps - 1)
    opened = await request(client, battle, '/move', battle.guest, battle.move)
    waiting = await snapshot(db_session, battle)
    assert opened.get('pending_counterspell'), (battle.combat.entity_positions[battle.target_id],
        battle.enemy['hp_current'], battle.enemy['spell_slots'], battle.rolls[len(battle.original_rolls):])
    assert not opened.get('reaction_prompt')
    assert_paid_steps(battle, opened, pending=True, steps=steps)
    drag, = opened['grapple_drag']['targets']
    assert drag['target_id'] == battle.target_id and drag['steps'] == steps
    assert drag['distance_ft'] == 5 * steps
    assert drag['from'] == {**PASSENGER_DROP, 'x': 4 + steps} and drag['to'] == PASSENGER_DROP
    assert_enemy_fall(battle, paid=True, protected=False, waiting=True)
    window, = windows(battle.session).values()
    assert (window.caster_id, window.reactor_id) == (battle.target_id, battle.observer.id)
    assert window.stack[0].side == 'enemy' and window.stack[0].spell_level == 1

    public_guest = await request(client, battle, '', battle.guest)
    assert not public_guest['turn_states'][battle.observer.id].get('pending_spell_reaction')
    public_host = await request(client, battle, '', battle.host)
    prompt = public_host['turn_states'][battle.observer.id]['pending_spell_reaction']
    assert (prompt['spell_name'], prompt['caster_id'], prompt['pending_reaction_id']) == (
        '羽落术', battle.target_id, window.reaction_id)
    slots = [option['spell_slot_level'] for option in prompt['options'] if option['type'] == 'counterspell']
    assert slots == [3]
    counters = mode == 'counterspell'
    answer = choice(battle.observer, battle.combat, prompt, mode, **({'spell_slot_level': 3} if counters else {}))
    await request(client, battle, '/reaction', battle.guest, answer, status=403)
    await request(client, battle, '/reaction', battle.host,
        {**answer, 'target_id': battle.carrier.id}, status=409)
    assert await request(client, battle, '/move', battle.guest, battle.move) == opened
    await request(client, battle, '/move', battle.guest, {**battle.move, 'to_x': 4}, status=409)
    assert await snapshot(db_session, battle) == waiting

    child = await request(client, battle, '/reaction', battle.host, answer)
    final_state = await snapshot(db_session, battle)
    assert not child['pending_movement'] and not child.get('pending_counterspell')
    assert child['reaction_effect']['outcome'] == ('countered' if counters else 'resolved')
    assert_enemy_fall(battle, paid=True, protected=not counters)
    assert battle.observer.spell_slots == {'3rd': int(not counters)}
    assert bool(get_turn_state(battle.combat, battle.observer.id).get('reaction_used')) is counters
    assert not windows(battle.session)
    terminal = await request(client, battle, '/move', battle.guest, battle.move)
    assert_paid_steps(battle, terminal, pending=False, steps=steps)
    assert await request(client, battle, '/move', battle.guest, battle.move) == terminal
    assert await request(client, battle, '/reaction', battle.host, answer) == child
    assert await snapshot(db_session, battle) == final_state


@pytest.mark.parametrize('mode', ['automatic', 'counterspell'])
async def test_hostile_drag_passenger_has_own_reaction_when_carrier_also_falls(
        client, db_session, authored_reaction_drop, mode):
    battle = await prepare_enemy_drag(db_session, authored_reaction_drop, mode, layout='both')
    observed = await request(client, battle, '/move', battle.guest, battle.move)
    if mode == 'counterspell':
        assert observed.get('pending_counterspell'), (
            observed['entity_positions'][battle.target_id], battle.rolls[len(battle.original_rolls):])
        assert observed['pending_movement'] and observed['movement_used'] == 2
        board = await request(client, battle, '', battle.host)
        assert board['entity_positions'][battle.carrier.id] == CARRIER_DROP
        assert board['entity_positions'][battle.target_id] == PASSENGER_DROP
        assert battle.rolls == battle.original_rolls
        prompt = board['turn_states'][battle.observer.id]['pending_spell_reaction']
        assert prompt['caster_id'] == battle.target_id and prompt['spell_name'] == '羽落术'
        assert await request(client, battle, '/move', battle.guest, battle.move) == observed
        answer = choice(battle.observer, battle.combat, prompt, 'counterspell', spell_slot_level=3)
        child = await request(client, battle, '/reaction', battle.host, answer)
        assert not child['pending_movement'] and child['reaction_effect']['outcome'] == 'countered'
        assert await request(client, battle, '/reaction', battle.host, answer) == child

    final = await snapshot(db_session, battle)
    terminal = await request(client, battle, '/move', battle.guest, battle.move)
    assert not terminal['pending_movement'] and terminal['movement_stop']['reason'] == 'fall'
    assert terminal['movement_used'] == 2
    assert battle.combat.entity_positions[battle.carrier.id] == {**CARRIER_DROP, 'z': 0}
    survives = mode == 'automatic'
    expected = ({**PASSENGER_DROP, 'z': 20 if survives else 0}, 100 if survives else 93,
        {'1st': 0, '2nd': 1}, ACTUAL_FALL_DICE if survives else ACTUAL_FALL_DICE * 2)
    actual = (battle.combat.entity_positions[battle.target_id], battle.enemy['hp_current'],
        battle.enemy['spell_slots'], battle.rolls[len(battle.original_rolls):])
    assert actual == expected, actual
    assert ('grappled' in battle.enemy['conditions']) is not survives
    grapple = (battle.enemy.get('condition_durations') or {}).get('grappled') or {}
    assert grapple.get('source_id') == (None if survives else battle.carrier.id)
    assert battle.carrier.hp_current == 23 and 'prone' in battle.carrier.conditions
    assert bool(get_turn_state(battle.combat, battle.target_id).get('reaction_used'))
    assert is_falling_under_protection(battle.session, battle.combat, battle.target_id) is survives
    assert not is_falling_under_protection(battle.session, battle.combat, battle.carrier.id)
    assert not windows(battle.session) and movement_frame(battle.combat, battle.carrier.id, 0) is None
    assert await request(client, battle, '/move', battle.guest, battle.move) == terminal
    assert await snapshot(db_session, battle) == final


async def test_group_offer_can_protect_carrier_after_hostile_paid_own_fall(
        client, db_session, authored_reaction_drop):
    battle = await prepare_enemy_drag(db_session, authored_reaction_drop, 'automatic', layout='both')
    battle.observer.known_spells = battle.observer.prepared_spells = ['Feather Fall']
    battle.observer.spell_slots = {'1st': 2}
    await db_session.commit()
    opened = await request(client, battle, '/move', battle.guest, battle.move)
    assert opened['pending_movement'] and not opened.get('pending_counterspell')
    waiting = await request(client, battle, '', battle.host)
    await snapshot(db_session, battle)
    assert battle.enemy['spell_slots'] == {'1st': 0, '2nd': 1}, battle.enemy['spell_slots']
    prompt = waiting['turn_states'][battle.observer.id]['pending_attack_reaction']
    assert prompt['target_id'] == battle.carrier.id and prompt['trigger'] == 'fall_damage'
    assert [row['id'] for row in prompt.get('falling_targets', [])] in ([], [battle.carrier.id])
    assert is_falling_under_protection(battle.session, battle.combat, battle.target_id)
    assert not is_falling_under_protection(battle.session, battle.combat, battle.carrier.id)
    assert battle.rolls == battle.original_rolls
    answer = fall_choice(battle.observer, battle.combat, prompt, [battle.carrier])
    child = await request(client, battle, '/reaction', battle.host, answer)
    final = await snapshot(db_session, battle)
    terminal = await request(client, battle, '/move', battle.guest, battle.move)
    assert not terminal['pending_movement'] and not child['pending_movement']
    assert terminal['movement_used'] == 2 and terminal['movement_stop']['reason'] == 'fall'
    assert battle.combat.entity_positions[battle.carrier.id] == CARRIER_DROP
    assert battle.combat.entity_positions[battle.target_id] == PASSENGER_DROP
    assert battle.observer.spell_slots == {'1st': 1}
    assert is_falling_under_protection(battle.session, battle.combat, battle.target_id)
    assert is_falling_under_protection(battle.session, battle.combat, battle.carrier.id)
    assert 'grappled' in battle.enemy['conditions']
    assert battle.carrier.hp_current == 30 and battle.enemy['hp_current'] == 100
    assert battle.rolls == battle.original_rolls
    assert await request(client, battle, '/reaction', battle.host, answer) == child
    assert await request(client, battle, '/move', battle.guest, battle.move) == terminal
    assert await snapshot(db_session, battle) == final
