"""Exercise an allied AI's paid ordinary movement dragging a hostile into an authored fall."""
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Module, SessionMember, User
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_fall_move_service import is_falling_under_protection
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.game_combat_setup_service import _authored_battlefield
from services.instant_counterspell_service import windows
from tests.integration.test_ai_move_feather_fall_248 import set_ai_carrier
from tests.integration.test_authored_module_import import auth
from tests.integration.test_enemy_dragged_feather_fall_262 import prepare_enemy_drag, request, snapshot
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401
from tests.integration.test_voluntary_drag_feather_fall_247 import ACTUAL_FALL_DICE, CARRIER_DROP, PASSENGER_DROP


pytestmark = [
    pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True),
]


async def prepare_ai_drag(db, fixture, monkeypatch, mode, *, layout='passenger', steps=1):
    e = await prepare_enemy_drag(db, fixture, mode, layout=layout, safe_steps=steps - 1)
    _, _, _, hero, _, _, bystander, *_ = fixture
    start = e.combat.entity_positions[e.target_id]
    owner, _, plan = await set_ai_carrier(db, fixture, monkeypatch, 'disengage')
    assert owner == e.carrier.id
    e.combat.entity_positions = {**e.combat.entity_positions, e.target_id: start}
    initiative = {row['character_id']: row for row in e.combat.turn_order}
    # Neither caster starts a new turn before the paid reactions are checked.
    e.combat.turn_order = [initiative[actor] for actor in
        (hero.id, e.carrier.id, bystander.id, e.observer.id, e.target_id)]
    e.combat.current_turn_index = 1
    observer_headers = None
    if mode in {'decline', 'counterspell'}:
        user = User(id=str(uuid4()), username='ledge_observer_267', password_hash='unused')
        db.add(user)
        await db.flush()
        e.observer.user_id, e.observer.is_player = user.id, True
        e.observer.level = 5
        e.observer.derived = {**calc_derived('Wizard', 5, e.observer.ability_scores), 'hp_max': 30}
        set_character_control(e.session, e.observer, user_id=user.id)
        db.add(SessionMember(session_id=e.session.id, user_id=user.id, character_id=e.observer.id, role='player'))
        e.combat.turn_order = [row if row['character_id'] != e.observer.id else {**row, 'is_player': True}
            for row in e.combat.turn_order]
        observer_headers = auth(user)

    command = {'combat_id': e.combat.id, 'expected_turn_token': turn_token(e.combat), 'request_id': str(uuid4())}
    await db.commit()
    return e, command, plan, observer_headers


def assert_paid_move(e, response, *, waiting, steps=1, carrier_landed=False):
    state = get_turn_state(e.combat, e.carrier.id)
    assert state['action_used'] and state['disengaged'] and state['movement_used'] == 2 * steps
    assert not state.get('reaction_used')
    assert bool(state.get('ai_attack_continuation')) is waiting
    assert bool(movement_frame(e.combat, e.carrier.id, 0)) is waiting
    assert bool(response['pending_movement']) is waiting
    assert (response['next_turn_index'] == 1) is waiting
    assert response['entity_positions'][e.carrier.id] == {**CARRIER_DROP, 'z': 0 if carrier_landed else 20}
    drag, = response['grapple_drag']['targets']
    assert drag['target_id'] == e.target_id and drag['applied']
    assert {axis: drag['to'][axis] for axis in ('x', 'y')} == {'x': 4, 'y': 7}
    if waiting:
        assert drag['to'] == PASSENGER_DROP
    assert drag['steps'] == steps and drag['distance_ft'] == 5 * steps
    if not waiting:
        assert response['movement_stop']['reason'] == 'fall'


def assert_fall(e, *, paid, protected, landed, carrier_landed=False, slots=(0, 1)):
    height = 0 if landed else 20
    observed = (e.combat.entity_positions[e.target_id], e.enemy['hp_current'], e.enemy['spell_slots'])
    assert observed == ({**PASSENGER_DROP, 'z': height}, 93 if landed else 100,
        dict(zip(('1st', '2nd'), slots, strict=True))), observed
    assert bool(get_turn_state(e.combat, e.target_id).get('reaction_used')) is paid
    assert is_falling_under_protection(e.session, e.combat, e.target_id) is protected
    assert ('grappled' in e.enemy['conditions']) is (landed == carrier_landed)
    assert ('prone' in e.enemy['conditions']) is landed
    assert e.carrier.hp_current == (23 if carrier_landed else 30)
    assert e.rolls[len(e.original_rolls):] == ACTUAL_FALL_DICE * (landed + carrier_landed)


async def assert_terminal_replay(db, client, e, command, terminal, plan):
    final = await snapshot(db, e)
    assert await request(client, e, '/ai-turn', e.host, command) == terminal
    await request(client, e, '/ai-turn', e.guest, command, status=403)
    assert await snapshot(db, e) == final
    plan.assert_awaited_once()


@pytest.mark.parametrize('slots', [(0, 0), (1, 1), (0, 1)], ids=['exhausted', 'lowest', 'next-slot'])
async def test_ai_ordinary_drag_checks_the_hostiles_own_reaction_without_observers(
        client, db_session, authored_reaction_drop, monkeypatch, slots):
    e, command, plan, _ = await prepare_ai_drag(db_session, authored_reaction_drop, monkeypatch, 'automatic')
    world = deepcopy(e.session.game_state)
    world['enemies'][0]['spell_slots'] = dict(zip(('1st', '2nd'), slots, strict=True))
    e.session.game_state = world
    await db_session.commit()
    await request(client, e, '/ai-turn', e.guest, command, status=403)

    terminal = await request(client, e, '/ai-turn', e.host, command)
    await snapshot(db_session, e)
    paid = bool(sum(slots))
    assert_paid_move(e, terminal, waiting=False)
    assert_fall(e, paid=paid, protected=paid, landed=not paid, slots=(0, int(slots == (1, 1))))
    assert not windows(e.session)
    await assert_terminal_replay(db_session, client, e, command, terminal, plan)


@pytest.mark.parametrize('mode,layout,steps', [
    ('decline', 'passenger', 1),
    ('counterspell', 'passenger', 1),
    ('counterspell', 'passenger', 2),
    ('decline', 'both', 1),
    ('counterspell', 'both', 1),
], ids=['decline', 'counter', 'counter-second-step', 'decline-both', 'counter-both'])
async def test_ai_ordinary_drag_preserves_paid_turn_through_enemy_feather_fall_and_counterspell(
        client, db_session, authored_reaction_drop, monkeypatch, mode, layout, steps):
    e, command, plan, observer_headers = await prepare_ai_drag(
        db_session, authored_reaction_drop, monkeypatch, mode, layout=layout, steps=steps)
    opened = await request(client, e, '/ai-turn', e.host, command)
    waiting = await snapshot(db_session, e)
    assert opened['pending_movement'] and opened.get('pending_counterspell'), (
        e.combat.entity_positions[e.target_id], e.enemy['hp_current'], e.enemy['spell_slots'])
    assert not opened.get('reaction_prompt')
    assert_paid_move(e, opened, waiting=True, steps=steps)
    assert_fall(e, paid=True, protected=False, landed=False)
    window, = windows(e.session).values()
    assert (window.caster_id, window.reactor_id) == (e.target_id, e.observer.id)
    assert window.stack[0].side == 'enemy' and window.stack[0].spell_level == 1
    board = await request(client, e, '', observer_headers)
    prompt = board['turn_states'][e.observer.id]['pending_spell_reaction']
    assert (prompt['spell_name'], prompt['caster_id'], prompt['pending_reaction_id']) == (
        '羽落术', e.target_id, window.reaction_id)
    assert [option['spell_slot_level'] for option in prompt['options'] if option['type'] == 'counterspell'] == [3]
    counters = mode == 'counterspell'
    answer = choice(e.observer, e.combat, prompt, mode, **({'spell_slot_level': 3} if counters else {}))
    for viewer in (e.host, e.guest):
        board = await request(client, e, '', viewer)
        assert not board['turn_states'][e.observer.id].get('pending_spell_reaction')
        await request(client, e, '/reaction', viewer, answer, status=403)
    await request(client, e, '/reaction', observer_headers, {**answer, 'target_id': e.carrier.id}, status=409)
    assert await request(client, e, '/ai-turn', e.host, command) == opened
    assert await snapshot(db_session, e) == waiting

    settled = await request(client, e, '/reaction', observer_headers, answer)
    after_child = await snapshot(db_session, e)
    assert not settled['pending_movement'] and not settled.get('pending_counterspell')
    assert settled['reaction_effect']['outcome'] == ('countered' if counters else 'resolved')
    assert_fall(e, paid=True, protected=not counters, landed=counters, carrier_landed=layout == 'both')
    assert e.observer.spell_slots == {'3rd': int(not counters)}
    assert bool(get_turn_state(e.combat, e.observer.id).get('reaction_used')) is counters
    assert not windows(e.session)
    assert await request(client, e, '/reaction', observer_headers, answer) == settled
    assert await snapshot(db_session, e) == after_child

    terminal = await request(client, e, '/ai-turn', e.host, command)
    await snapshot(db_session, e)
    assert_paid_move(e, terminal, waiting=False, steps=steps, carrier_landed=layout == 'both')
    assert await request(client, e, '/reaction', observer_headers, answer) == settled
    await assert_terminal_replay(db_session, client, e, command, terminal, plan)


async def test_ai_ordinary_drag_protected_hostile_descends_when_the_round_advances(
        client, db_session, authored_reaction_drop, monkeypatch):
    e, command, plan, _ = await prepare_ai_drag(db_session, authored_reaction_drop, monkeypatch, 'automatic')
    order = e.combat.turn_order
    e.combat.turn_order = [row for row in order if row['character_id'] != e.carrier.id] + [order[1]]
    e.combat.current_turn_index = len(order) - 1
    command['expected_turn_token'] = turn_token(e.combat)
    old_round = e.combat.round_number
    await db_session.commit()

    terminal = await request(client, e, '/ai-turn', e.host, command)
    await snapshot(db_session, e)
    assert_paid_move(e, terminal, waiting=False)
    assert e.combat.round_number == old_round + 1 and e.combat.current_turn_index == 0
    assert e.combat.entity_positions[e.target_id] == {**PASSENGER_DROP, 'z': 0}
    assert e.enemy['hp_current'] == 100 and 'prone' not in e.enemy['conditions']
    assert e.enemy['spell_slots'] == {'1st': 0, '2nd': 1}
    assert get_turn_state(e.combat, e.target_id)['reaction_used']
    assert not is_falling_under_protection(e.session, e.combat, e.target_id)
    assert e.rolls == e.original_rolls and not windows(e.session)
    await assert_terminal_replay(db_session, client, e, command, terminal, plan)


async def test_ai_ordinary_drag_refreshes_the_first_reaction_receipt_after_two_hostile_falls(
        client, db_session, authored_reaction_drop, monkeypatch):
    e, command, plan, observer_headers = await prepare_ai_drag(
        db_session, authored_reaction_drop, monkeypatch, 'counterspell')
    queues = authored_reaction_drop[-2]
    queues[6].extend(value for _, value in ACTUAL_FALL_DICE)  # Parent lands both enemies.
    other_id = str(uuid4())
    world = deepcopy(e.session.game_state)
    world['enemies'].append({**deepcopy(world['enemies'][0]), 'id': other_id, 'name': 'Other ledge wizard'})
    e.session.game_state = world
    e.combat.entity_positions = {**e.combat.entity_positions, other_id: {'x': 5, 'y': 5, 'z': 20}}
    enemy_turn = next(row for row in e.combat.turn_order if row['character_id'] == e.target_id)
    e.combat.turn_order = [*e.combat.turn_order, {**enemy_turn, 'character_id': other_id,
        'name': 'Other ledge wizard'}]
    e.combat.turn_states = {**e.combat.turn_states, other_id: {'reaction_used': False}}
    module = await db_session.get(Module, e.session.module_id)
    authored = deepcopy(module.parsed_content)
    cells = authored['scenes'][0]['battlefield']['cells']
    original_ledge = next(cell for cell in cells if (cell['x'], cell['y']) == (4, 7))
    cells.append({**original_ledge, 'y': 5, 'label': 'Other authored ledge'})
    module.parsed_content = authored
    e.combat.grid_data = {**e.combat.grid_data, **_authored_battlefield(module, e.session.game_state)}
    await db_session.commit()
    assert e.combat.grid_data['_authored_fall_cells']['4_5']['fall_from_z_ft'] == 20

    opened = await request(client, e, '/ai-turn', e.host, command)
    assert opened['pending_movement'] and opened.get('pending_counterspell')
    assert opened['entity_positions'][e.target_id] == PASSENGER_DROP
    assert opened['entity_positions'][other_id] == {'x': 4, 'y': 5, 'z': 20}
    board = await request(client, e, '', observer_headers)
    first = board['turn_states'][e.observer.id]['pending_spell_reaction']
    assert first['caster_id'] in {e.target_id, other_id}
    first_choice = choice(e.observer, e.combat, first, 'decline')
    advanced = await request(client, e, '/reaction', observer_headers, first_choice)
    assert advanced['reaction_effect']['outcome'] == 'resolved'
    assert advanced['pending_movement'] and advanced['pending_counterspell']
    board = await request(client, e, '', observer_headers)
    second = board['turn_states'][e.observer.id]['pending_spell_reaction']
    assert {first['caster_id'], second['caster_id']} == {e.target_id, other_id}
    assert second['pending_reaction_id'] != first['pending_reaction_id']
    next_wait = await request(client, e, '/ai-turn', e.host, command)
    assert next_wait['pending_movement'] and next_wait['pending_counterspell']
    assert await request(client, e, '/ai-turn', e.host, command) == next_wait

    answer = choice(e.observer, e.combat, second, 'counterspell', spell_slot_level=3)
    settled = await request(client, e, '/reaction', observer_headers, answer)
    assert settled['reaction_effect']['outcome'] == 'countered'
    after_children = await snapshot(db_session, e)
    refreshed = await request(client, e, '/reaction', observer_headers, first_choice)
    assert refreshed['reaction_effect']['outcome'] == 'resolved'
    assert refreshed['pending_movement'] is False and refreshed['pending_counterspell'] is False
    assert refreshed['ai_turn_resumable'] is True
    assert refreshed['reaction_prompt'] is None
    assert await request(client, e, '/reaction', observer_headers, answer) == settled
    assert await snapshot(db_session, e) == after_children

    terminal = await request(client, e, '/ai-turn', e.host, command)
    assert not terminal['pending_movement'] and terminal['movement_stop']['reason'] == 'fall'
    await snapshot(db_session, e)
    living = {enemy['id']: enemy for enemy in e.session.game_state['enemies']}
    assert living[first['caster_id']]['hp_current'] == 100
    assert living[second['caster_id']]['hp_current'] == 93
    assert all(enemy['spell_slots'] == {'1st': 0, '2nd': 1} for enemy in living.values())
    assert all(get_turn_state(e.combat, actor)['reaction_used'] for actor in living)
    assert e.observer.spell_slots == {'3rd': 0} and not windows(e.session)
    assert get_turn_state(e.combat, e.carrier.id)['movement_used'] == 2
    assert e.rolls == e.original_rolls + ACTUAL_FALL_DICE
    assert await request(client, e, '/reaction', observer_headers, first_choice) == refreshed
    await assert_terminal_replay(db_session, client, e, command, terminal, plan)
