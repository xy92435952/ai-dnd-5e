"""Exercise a hostile ledge fall during the ally AI's automatic Maneuvering Attack movement."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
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
from tests.integration.test_authored_module_import import auth
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401
from tests.integration.test_voluntary_drag_feather_fall_247 import ACTUAL_FALL_DICE, native


pytestmark = [
    pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True),
]
ATTACK_DICE = [(20, 16), (6, 3), (6, 4), (8, 5)]
ENTERED_PATH = [{'x': 5, 'y': 5}]
HOSTILE_EDGE = {'x': 5, 'y': 6}


async def open_turn(db, client, fixture, monkeypatch, *, slots=(1, 1), observes=False, group=False):
    from services import ai_combat_agent

    _, session, combat, attacker, carrier, observer, decoy, host, guest, queues, rolls = fixture
    set_character_control(session, attacker, user_id=None)
    set_character_control(session, carrier, user_id=None)
    carrier.hp_current = 10
    attacker.level = 3
    attacker.derived = calc_derived('Fighter', 3, attacker.ability_scores, 'Battle Master')
    decoy.conditions, decoy.condition_durations = [], {}
    # Observe both spell reactions before either caster reaches their next turn.
    combat.turn_order = sorted(
        ({**row, 'd20': 10, 'initiative': 10 + row['dex_mod']} if row['character_id'] == decoy.id else row
            for row in combat.turn_order),
        key=lambda row: (row['initiative'], row['is_player']), reverse=True,
    )
    assert [row['character_id'] for row in combat.turn_order[:2]] == [attacker.id, decoy.id]
    observer.known_spells = observer.prepared_spells = ['Counterspell'] if observes else []
    observer.spell_slots = {'3rd': 1} if observes else {}
    observer_headers = host
    if observes:
        player = User(id=str(uuid4()), username='ledge_observer_266', password_hash='unused')
        db.add(player)
        await db.flush()
        observer.user_id, observer.is_player = player.id, True
        observer.level = 5
        observer.derived = {**calc_derived('Wizard', 5, observer.ability_scores), 'hp_max': 30}
        set_character_control(session, observer, user_id=player.id)
        db.add(SessionMember(session_id=session.id, user_id=player.id, character_id=observer.id, role='player'))
        combat.turn_order = [
            {**row, 'is_player': True} if row['character_id'] == observer.id else row
            for row in combat.turn_order
        ]
        observer_headers = auth(player)

    enemies = deepcopy(session.game_state['enemies'])
    enemy, = enemies
    hostile = enemy['id']
    enemy.update(char_class='Wizard', level=5, known_spells=['Feather Fall'],
        prepared_spells=['Feather Fall'], equipment={'gear': ['Small Feather']},
        spell_slots=dict(zip(('1st', '2nd'), slots, strict=True)), conditions=['grappled'],
        condition_durations={'grappled': {'source_id': carrier.id}})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, attacker.id: {'x': 6, 'y': 7, 'z': 20},
        decoy.id: {'x': 10, 'y': 10, 'z': 20}, hostile: {'x': 5, 'y': 7, 'z': 20}}

    module = await db.get(Module, session.module_id)
    parsed = deepcopy(module.parsed_content)
    cells = parsed['scenes'][0]['battlefield']['cells']
    ledge, = cells
    ledge.update(HOSTILE_EDGE)
    if group:
        cells.append({**ledge, **ENTERED_PATH[0]})
    module.parsed_content = parsed
    battlefield = _authored_battlefield(module, session.game_state)
    assert battlefield['_authored_fall_cells']['5_6']['fall_from_z_ft'] == 20
    combat.grid_data = {**combat.grid_data, **battlefield}
    queues[6].extend(value for _, value in ACTUAL_FALL_DICE * (2 if group else 1))
    queues[8] = type(queues[6])([5])
    initial = list(rolls)
    plan = AsyncMock(return_value={'action_type': 'attack', 'target_id': hostile, 'reason': 'fixed',
        '_planned': True, 'attack_maneuver': 'maneuvering', 'maneuver_target_id': carrier.id})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', plan)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    await db.commit()

    url = f'/game/combat/{session.id}'
    command = {'combat_id': str(combat.id), 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    opened = await native(client, url, '/ai-turn', host, command)
    return SimpleNamespace(session=session, combat=combat, attacker=attacker, carrier=carrier, observer=observer,
        hostile=hostile, host=host, guest=guest, observer_headers=observer_headers, rolls=rolls, initial=initial,
        plan=plan, url=url, command=command, opened=opened)


async def snapshot(db, e):
    for record in (e.session, e.combat, e.attacker, e.carrier, e.observer):
        await db.refresh(record)
    return deepcopy((e.session.game_state, e.combat.entity_positions, e.combat.turn_states,
        e.carrier.hp_current, e.carrier.conditions, e.observer.spell_slots, e.rolls))


def assert_movement(e, result, *, waiting, carrier_fell=False):
    assert bool(result['pending_movement']) is waiting
    assert result['damage'] == 15
    assert result['maneuver_results'][0]['damage_roll']['rolls'] == [5]
    assert e.combat.entity_positions[e.carrier.id] == {**ENTERED_PATH[0], 'z': 0 if carrier_fell else 20}
    assert e.carrier.hp_current == (3 if carrier_fell else 10)
    state = get_turn_state(e.combat, e.carrier.id)
    assert state['reaction_used'] and state['movement_used'] == 25
    assert not state.get('pending_maneuver_move')
    assert e.attacker.class_resources['superiority_dice_remaining'] == 2
    frame = movement_frame(e.combat, e.carrier.id, 0)
    if waiting:
        assert frame['phase'] == 'hazard'
        movement = frame['result']
    else:
        assert frame is None
        movement = result['maneuver_effect']['movement']
        assert movement['stop_reason'] == 'fall'
    assert movement['path'] == ENTERED_PATH
    assert movement['distance_ft'] == movement['cost_ft'] == 5


def assert_hostile(e, *, slots, paid, landed, protected, carrier_fell=False):
    enemy, = e.session.game_state['enemies']
    falls = ACTUAL_FALL_DICE * (int(landed) + int(carrier_fell))
    observed = (e.combat.entity_positions[e.hostile], enemy['hp_current'], enemy['spell_slots'],
        e.rolls[len(e.initial):])
    expected = ({**HOSTILE_EDGE, 'z': 0 if landed else 20}, 78 if landed else 85, slots, [*ATTACK_DICE, *falls])
    assert observed == expected, ('Automatic AI reaction movement entered a real drag ledge', observed)
    assert bool(get_turn_state(e.combat, e.hostile).get('reaction_used')) is paid
    assert is_falling_under_protection(e.session, e.combat, e.hostile) is protected
    assert ('prone' in enemy['conditions']) is landed


async def assert_terminal_replay(client, db, e, terminal):
    assert not terminal['pending_movement'] and not terminal.get('pending_counterspell')
    before = await snapshot(db, e)
    assert await native(client, e.url, '/ai-turn', e.host, e.command) == terminal
    assert await snapshot(db, e) == before
    e.plan.assert_awaited_once()


@pytest.mark.parametrize('slots,group', [
    ((0, 0), False), ((1, 1), False), ((0, 1), False), ((1, 1), True),
], ids=['exhausted', 'lowest-slot', 'next-slot', 'simultaneous-carrier'])
async def test_automatic_maneuver_drags_hostile_into_real_fall(
        client, db_session, authored_reaction_drop, monkeypatch, slots, group):
    e = await open_turn(db_session, client, authored_reaction_drop, monkeypatch, slots=slots, group=group)
    await snapshot(db_session, e)
    pays = bool(any(slots))
    assert_movement(e, e.opened, waiting=False, carrier_fell=group)
    assert_hostile(e, slots={'1st': 0, '2nd': int(all(slots))}, paid=pays, landed=not pays, protected=pays,
        carrier_fell=group)
    assert not windows(e.session)
    e.plan.assert_awaited_once()
    if pays:
        await assert_terminal_replay(client, db_session, e, e.opened)


async def test_exhausted_hostile_fall_replays_automatic_ai_turn(
        client, db_session, authored_reaction_drop, monkeypatch):
    e = await open_turn(db_session, client, authored_reaction_drop, monkeypatch, slots=(0, 0))
    await assert_terminal_replay(client, db_session, e, e.opened)


@pytest.mark.parametrize('decision,group', [
    ('decline', False), ('counterspell', False), ('counterspell', True),
], ids=['decline', 'counterspell', 'simultaneous-counterspell'])
async def test_automatic_drag_hostile_counterspell_replays_original_ai_turn(
        client, db_session, authored_reaction_drop, monkeypatch, decision, group):
    e = await open_turn(db_session, client, authored_reaction_drop, monkeypatch, observes=True, group=group)
    pending = await snapshot(db_session, e)
    assert e.opened['pending_movement'] and e.opened['pending_counterspell'] and windows(e.session), (
        'No hostile Feather Fall window after actual automatic ally movement', e.combat.entity_positions[e.hostile],
        e.rolls[len(e.initial):])
    assert_movement(e, e.opened, waiting=True)
    slots = {'1st': 0, '2nd': 1}
    assert_hostile(e, slots=slots, paid=True, landed=False, protected=False)
    window, = windows(e.session).values()
    assert (window.caster_id, window.reactor_id) == (e.hostile, e.observer.id)
    assert window.stack[0].side == 'enemy' and window.stack[0].spell_level == 1
    board = await native(client, e.url, '', e.observer_headers)
    prompt = board['turn_states'][e.observer.id]['pending_spell_reaction']
    assert (prompt['caster_id'], prompt['pending_reaction_id']) == (e.hostile, window.reaction_id)

    counters = decision == 'counterspell'
    reaction = choice(e.observer, e.combat, prompt, decision, **({'spell_slot_level': 3} if counters else {}))
    for viewer in (e.host, e.guest):
        public = await native(client, e.url, '', viewer)
        assert not public['turn_states'][e.observer.id].get('pending_spell_reaction')
        await native(client, e.url, '/reaction', viewer, reaction, status=403)
    assert not e.opened.get('reaction_prompt')
    assert await native(client, e.url, '/ai-turn', e.host, e.command) == e.opened
    assert await snapshot(db_session, e) == pending
    e.plan.assert_awaited_once()

    resolved = await native(client, e.url, '/reaction', e.observer_headers, reaction)
    assert not resolved['pending_movement'] and not resolved.get('pending_counterspell')
    assert resolved['reaction_effect']['outcome'] == ('countered' if counters else 'resolved')
    after_reaction = await snapshot(db_session, e)
    assert_hostile(e, slots=slots, paid=True, landed=counters, protected=not counters, carrier_fell=group)
    assert e.observer.spell_slots == {'3rd': int(not counters)}
    assert bool(get_turn_state(e.combat, e.observer.id).get('reaction_used')) is counters
    assert not windows(e.session)
    assert await native(client, e.url, '/reaction', e.observer_headers, reaction) == resolved
    assert await snapshot(db_session, e) == after_reaction

    terminal = await native(client, e.url, '/ai-turn', e.host, e.command)
    await snapshot(db_session, e)
    assert_movement(e, terminal, waiting=False, carrier_fell=group)
    assert_hostile(e, slots=slots, paid=True, landed=counters, protected=not counters, carrier_fell=group)
    assert await native(client, e.url, '/reaction', e.observer_headers, reaction) == resolved
    await assert_terminal_replay(client, db_session, e, terminal)
