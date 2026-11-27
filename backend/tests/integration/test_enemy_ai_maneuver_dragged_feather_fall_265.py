"""Test the hostile fall after a real ally AI Maneuvering Attack grant."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from models import SessionMember, User
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_fall_move_service import is_falling_under_protection
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.instant_counterspell_service import windows
from tests.integration.test_authored_module_import import auth
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401
from tests.integration.test_reaction_move_simultaneous_feather_fall_245 import (
    CARRIER_DROP, PASSENGER_DROP, add_carrier_ledge,
)
from tests.integration.test_voluntary_drag_feather_fall_247 import ACTUAL_FALL_DICE, native

pytestmark = [pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)]
ATTACK_DICE = [(20, 16), (6, 3), (6, 4), (8, 5)]
ENTERED_PATH = [{'x': 4, 'y': 6}]


async def start(db, client, fixture, monkeypatch, *, slots=(1, 1), observes=False, group=False, check_grant=False):
    from services import ai_combat_agent

    _, session, combat, attacker, carrier, observer, decoy, host, guest, queues, rolls = fixture
    if group:
        await add_carrier_ledge(db, fixture)
    set_character_control(session, attacker, user_id=None)
    attacker.level = 3
    attacker.derived = calc_derived('Fighter', 3, attacker.ability_scores, 'Battle Master')
    decoy.conditions, decoy.condition_durations = [], {}
    observer.known_spells = observer.prepared_spells = ['Counterspell'] if observes else []
    observer.spell_slots = {'3rd': 1} if observes else {}
    observer_auth = host
    if observes:
        user = User(id=str(uuid4()), username='observer265', password_hash='unused')
        db.add(user)
        await db.flush()
        observer.user_id, observer.is_player = user.id, True
        observer.level = 5
        observer.derived = {**calc_derived('Wizard', 5, observer.ability_scores), 'hp_max': 30}
        set_character_control(session, observer, user_id=user.id)
        db.add(SessionMember(session_id=session.id, user_id=user.id, character_id=observer.id, role='player'))
        combat.turn_order = [{**row, 'is_player': True} if row['character_id'] == observer.id else row
            for row in combat.turn_order]
        observer_auth = auth(user)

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
    queues[6].extend(value for _, value in ACTUAL_FALL_DICE * (2 if group else 1))
    queues[8] = type(queues[6])([5])
    initial = list(rolls)
    choose = AsyncMock(return_value={'action_type': 'attack', 'target_id': hostile, 'reason': 'fixed',
        '_planned': True, 'attack_maneuver': 'maneuvering', 'maneuver_target_id': carrier.id})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', choose)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    await db.commit()

    url = f'/game/combat/{session.id}'
    ai = {'combat_id': str(combat.id), 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    attack = await native(client, url, '/ai-turn', host, ai)
    assert attack['pending_movement'] and attack['damage'] == 15
    assert attack['maneuver_results'][0]['damage_roll']['rolls'] == [5]
    if check_grant:
        assert await native(client, url, '/ai-turn', host, ai) == attack
    await db.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 85
    assert rolls == [*initial, *ATTACK_DICE]
    board = await native(client, url, '', guest)
    prompt = board['turn_states'][carrier.id]['pending_maneuver_move']
    assert prompt['target_id'] == hostile
    move = {'character_id': carrier.id, 'combat_id': combat.id, 'target_id': hostile,
        'reaction_type': 'maneuver_move', 'pending_reaction_id': prompt['pending_reaction_id'],
        'maneuver_move_path': [*ENTERED_PATH, {'x': 3, 'y': 6}]}
    opened = await native(client, url, '/reaction', guest, move)
    return SimpleNamespace(session=session, combat=combat, attacker=attacker, carrier=carrier, observer=observer,
        hostile=hostile, host=host, guest=guest, observer_auth=observer_auth, rolls=rolls, initial=initial,
        choose=choose, url=url, ai=ai, attack=attack, move=move, opened=opened)


async def snapshot(db, e):
    for row in (e.session, e.combat, e.attacker, e.carrier, e.observer):
        await db.refresh(row)
    return deepcopy((e.session.game_state, e.combat.entity_positions, e.combat.turn_states,
        e.carrier.hp_current, e.carrier.conditions, e.observer.spell_slots, e.rolls))


def assert_move(e, result, *, waiting, carrier_fell=False):
    assert bool(result['pending_movement']) is waiting
    assert e.combat.entity_positions[e.carrier.id] == {**CARRIER_DROP, 'z': 0 if carrier_fell else 20}
    assert e.carrier.hp_current == (23 if carrier_fell else 30)
    state = get_turn_state(e.combat, e.carrier.id)
    assert state['reaction_used'] and state['movement_used'] == 25
    assert e.attacker.class_resources['superiority_dice_remaining'] == 2
    frame = movement_frame(e.combat, e.carrier.id, 0)
    if waiting:
        movement = frame['result']
        assert frame['phase'] == 'hazard' and frame['source']['prompt']['ai_attack_followup']
    else:
        assert frame is None
        movement = result['reaction_effect']
        assert movement['stop_reason'] == 'fall'
        assert result['ai_turn_resumable']
    assert movement['path'] == ENTERED_PATH
    assert movement['distance_ft'] == movement['cost_ft'] == 5


def assert_enemy(e, *, slots, paid, landed, protected, carrier_fell=False):
    enemy, = e.session.game_state['enemies']
    observed = e.combat.entity_positions[e.hostile], enemy['hp_current'], enemy['spell_slots']
    expected = {**PASSENGER_DROP, 'z': 0 if landed else 20}, 78 if landed else 85, slots
    assert observed == expected, ('Real granted AI drag into authored fall', observed, e.rolls[len(e.initial):])
    assert bool(get_turn_state(e.combat, e.hostile).get('reaction_used')) is paid
    assert is_falling_under_protection(e.session, e.combat, e.hostile) is protected
    assert ('prone' in enemy['conditions']) is landed
    assert ('grappled' in enemy['conditions']) is (carrier_fell == landed)
    falls = ACTUAL_FALL_DICE * (int(landed) + int(carrier_fell))
    assert e.rolls == [*e.initial, *ATTACK_DICE, *falls]


async def assert_ai_terminal(client, e, *, exact_replay):
    terminal = await native(client, e.url, '/ai-turn', e.host, e.ai)
    assert not terminal.get('pending_movement') and terminal['damage'] == e.attack['damage']
    assert terminal['maneuver_results'][0]['damage_roll'] == e.attack['maneuver_results'][0]['damage_roll']
    if exact_replay:
        assert await native(client, e.url, '/ai-turn', e.host, e.ai) == terminal
    assert e.choose.await_count == 1


@pytest.mark.parametrize('slots,group', [((0, 0), False), ((1, 1), False), ((0, 1), False), ((1, 1), True)],
    ids=['exhausted', 'automatic-lowest', 'automatic-next-slot', 'automatic-simultaneous'])
async def test_ai_granted_drag_resolves_actual_hostile_fall(
        client, db_session, authored_reaction_drop, monkeypatch, slots, group):
    e = await start(db_session, client, authored_reaction_drop, monkeypatch, slots=slots, group=group)
    await snapshot(db_session, e)
    pays = bool(any(slots))
    assert_enemy(e, slots={'1st': 0, '2nd': int(all(slots))}, paid=pays, landed=not pays,
        protected=pays, carrier_fell=group)
    assert_move(e, e.opened, waiting=False, carrier_fell=group)
    assert not windows(e.session)
    assert await native(client, e.url, '/reaction', e.guest, e.move) == e.opened
    await assert_ai_terminal(client, e, exact_replay=pays)


async def test_exhausted_hostile_fall_keeps_exact_terminal_ai_turn_response(
        client, db_session, authored_reaction_drop, monkeypatch):
    e = await start(db_session, client, authored_reaction_drop, monkeypatch, slots=(0, 0))
    await snapshot(db_session, e)
    assert_enemy(e, slots={'1st': 0, '2nd': 0}, paid=False, landed=True, protected=False)
    await assert_ai_terminal(client, e, exact_replay=True)


@pytest.mark.parametrize('decision,group', [('decline', False), ('counterspell', False), ('counterspell', True)],
    ids=['decline', 'counterspell', 'simultaneous-counterspell'])
async def test_ai_granted_drag_counterspell_keeps_original_owners_cost_and_receipts(
        client, db_session, authored_reaction_drop, monkeypatch, decision, group):
    e = await start(db_session, client, authored_reaction_drop, monkeypatch, observes=True, group=group,
        check_grant=decision == 'decline')
    pending = await snapshot(db_session, e)
    assert e.opened.get('pending_movement') and windows(e.session), (
        'No hostile Feather Fall window on the paid AI-granted drag', e.combat.entity_positions[e.hostile],
        e.session.game_state['enemies'][0]['spell_slots'], e.rolls[len(e.initial):])
    assert_move(e, e.opened, waiting=True)
    assert_enemy(e, slots={'1st': 0, '2nd': 1}, paid=True, landed=False, protected=False)
    window, = windows(e.session).values()
    assert (window.caster_id, window.reactor_id) == (e.hostile, e.observer.id)
    assert window.stack[0].side == 'enemy' and window.stack[0].spell_level == 1
    board = await native(client, e.url, '', e.observer_auth)
    prompt = board['turn_states'][e.observer.id]['pending_spell_reaction']
    assert (prompt['spell_name'], prompt['caster_id'], prompt['pending_reaction_id']) == (
        '\u7fbd\u843d\u672f', e.hostile, window.reaction_id)
    counters = decision == 'counterspell'
    command = choice(e.observer, e.combat, prompt, decision, **({'spell_slot_level': 3} if counters else {}))
    for viewer in (e.host, e.guest):
        public = await native(client, e.url, '', viewer)
        assert not public['turn_states'][e.observer.id].get('pending_spell_reaction')
        await native(client, e.url, '/reaction', viewer, command, status=403)
    await native(client, e.url, '/reaction', e.observer_auth, {**command, 'target_id': e.carrier.id}, status=409)
    await native(client, e.url, '/reaction', e.guest, {**e.move, 'maneuver_move_path': ENTERED_PATH}, status=409)
    assert await native(client, e.url, '/reaction', e.guest, e.move) == e.opened
    ai_wait = await native(client, e.url, '/ai-turn', e.host, e.ai)
    assert ai_wait['pending_movement'] and ai_wait['pending_counterspell']
    assert ai_wait['damage'] == e.attack['damage']
    assert not ai_wait.get('reaction_prompt')
    assert await native(client, e.url, '/ai-turn', e.host, e.ai) == ai_wait
    assert e.choose.await_count == 1
    assert await snapshot(db_session, e) == pending

    settled = await native(client, e.url, '/reaction', e.observer_auth, command)
    final = await snapshot(db_session, e)
    assert not settled['pending_movement'] and not settled.get('pending_counterspell')
    assert settled['reaction_effect']['outcome'] == ('countered' if counters else 'resolved')
    assert_enemy(e, slots={'1st': 0, '2nd': 1}, paid=True, landed=counters, protected=not counters,
        carrier_fell=group)
    assert e.observer.spell_slots == {'3rd': int(not counters)}
    assert bool(get_turn_state(e.combat, e.observer.id).get('reaction_used')) is counters
    assert not windows(e.session)
    original = await native(client, e.url, '/reaction', e.guest, e.move)
    assert_move(e, original, waiting=False, carrier_fell=group)
    assert await native(client, e.url, '/reaction', e.guest, e.move) == original
    assert await native(client, e.url, '/reaction', e.observer_auth, command) == settled
    assert await snapshot(db_session, e) == final
    await assert_ai_terminal(client, e, exact_replay=True)
