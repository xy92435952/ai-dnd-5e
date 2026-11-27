"""A hostile passenger may protect itself during a real Maneuvering Attack move."""
from copy import deepcopy
from dataclasses import dataclass

import pytest

from models import Character, CombatState, Session
from services.combat_fall_move_service import is_falling_under_protection
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.instant_counterspell_service import windows
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_reaction_move_feather_fall_173 import (
    authored_reaction_drop, start_reaction_move, upload_env,  # noqa: F401
)
from tests.integration.test_reaction_move_simultaneous_feather_fall_245 import (
    CARRIER_DROP, PASSENGER_DROP, add_carrier_ledge, native,
)
from tests.integration.test_voluntary_drag_feather_fall_247 import ACTUAL_FALL_DICE


pytestmark = [pytest.mark.integration,
              pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)]
ATTACK_DICE = [(20, 16), (6, 3), (6, 4), (10, 5)]
COUNTER_GUARD = 'enemy-counter-guard-263'


@dataclass
class PaidBattle:
    session: Session
    combat: CombatState
    hero: Character
    carrier: Character
    observer: Character
    hostile_id: str
    host: dict
    guest: dict
    rolls: list
    original_rolls: list
    url: str
    damage: dict
    damage_result: dict
    move: dict
    opened: dict

    @property
    def hostile(self):
        return next(enemy for enemy in self.session.game_state['enemies'] if enemy['id'] == self.hostile_id)


async def start_battle(db, client, fixture, *, slot=True, observes=False, group=False, counter_chain=False):
    _, session, combat, hero, carrier, observer, decoy, host, guest, queues, rolls = fixture
    if group:
        await add_carrier_ledge(db, fixture)
    decoy.conditions, decoy.condition_durations = [], {}
    observer.known_spells = observer.prepared_spells = ['Counterspell'] if observes else []
    observer.spell_slots = {'3rd': 1} if observes else {}

    world = deepcopy(session.game_state)
    enemy, = world['enemies']
    identity = enemy['id']
    enemy.update(char_class='Wizard', level=5, known_spells=['Feather Fall'],
        prepared_spells=['Feather Fall'], equipment={'gear': ['Small Feather']},
        spell_slots={'1st': int(slot), '2nd': int(slot)}, conditions=['grappled'],
        condition_durations={'grappled': {'source_id': carrier.id}})
    combat.entity_positions = {**combat.entity_positions,
        hero.id: {'x': 6, 'y': 7, 'z': 20}, decoy.id: {'x': 10, 'y': 10, 'z': 20},
        identity: {'x': 5, 'y': 7, 'z': 20}}
    if counter_chain:
        decoy.char_class, decoy.level = 'Wizard', 5
        decoy.derived = {**calc_derived('Wizard', 5, decoy.ability_scores), 'hp_max': 30}
        decoy.known_spells = decoy.prepared_spells = ['Counterspell']
        decoy.spell_slots = {'3rd': 1}
        world['enemies'].append({'id': COUNTER_GUARD, 'name': 'Counter guard', 'hp_current': 100,
            'char_class': 'Wizard', 'level': 5, 'equipment': {}, 'known_spells': ['Counterspell'],
            'prepared_spells': ['Counterspell'], 'spell_slots': {'3rd': 1}})
        combat.entity_positions = {**combat.entity_positions, COUNTER_GUARD: {'x': 8, 'y': 6, 'z': 20}}
        order = {row['character_id']: row for row in combat.turn_order}
        counter_guard = {'character_id': COUNTER_GUARD, 'name': 'Counter guard', 'initiative': 10,
            'is_player': False, 'is_enemy': True}
        combat.turn_order = [order[hero.id], order[observer.id], counter_guard,
            order[decoy.id], order[carrier.id], order[identity]]
    session.game_state = world
    # Keep the original damage dice, and allow the real parent to land both participants.
    queues[6].extend(value for _, value in ACTUAL_FALL_DICE * (2 if group else 1))
    original_rolls = list(rolls)
    await db.commit()
    url, _, damage, damage_result, move, opened = await start_reaction_move(client, fixture)
    return PaidBattle(session, combat, hero, carrier, observer, identity, host, guest, rolls,
        original_rolls, url, damage, damage_result, move, opened)


async def snapshot(db, battle):
    for row in (battle.session, battle.combat, battle.hero, battle.carrier, battle.observer):
        await db.refresh(row)
    return deepcopy((battle.session.game_state, battle.combat.entity_positions, battle.combat.turn_states,
        battle.hero.class_resources, battle.carrier.hp_current, battle.carrier.conditions,
        battle.observer.spell_slots, battle.rolls))


def assert_attack_paid(battle):
    assert battle.damage_result['total_damage'] == 15
    assert battle.damage_result['maneuver_damage']['rolls'] == [5]
    assert get_turn_state(battle.combat, battle.hero.id)['attacks_made'] == 1
    assert battle.hero.class_resources['superiority_dice_remaining'] == 2
    carrier_state = get_turn_state(battle.combat, battle.carrier.id)
    assert carrier_state['movement_used'] == 25 and carrier_state['reaction_used']


def assert_movement(battle, result, *, pending, carrier_fell=False):
    assert bool(result['pending_movement']) is pending
    height = 0 if carrier_fell else 20
    assert battle.combat.entity_positions[battle.carrier.id] == {**CARRIER_DROP, 'z': height}
    assert battle.carrier.hp_current == (23 if carrier_fell else 30)
    frame = movement_frame(battle.combat, battle.carrier.id, 0)
    if pending:
        assert frame['result']['path'] == [{'x': 4, 'y': 6}] and frame['result']['cost_ft'] == 5
    else:
        movement = result['reaction_effect']
        assert movement['path'] == [{'x': 4, 'y': 6}] and movement['cost_ft'] == 5
        assert movement['stop_reason'] == 'fall'
        assert frame is None
    assert_attack_paid(battle)


def assert_enemy(battle, *, paid, landed, protected, carrier_fell=False):
    enemy = battle.hostile
    height = 0 if landed else 20
    observed = (battle.combat.entity_positions[battle.hostile_id], enemy['hp_current'], enemy['spell_slots'])
    expected = ({**PASSENGER_DROP, 'z': height}, 78 if landed else 85,
        {'1st': 0, '2nd': int(paid)})
    assert observed == expected, (observed, battle.rolls[len(battle.original_rolls):])
    assert bool(get_turn_state(battle.combat, battle.hostile_id).get('reaction_used')) is paid
    assert is_falling_under_protection(battle.session, battle.combat, battle.hostile_id) is protected
    assert ('prone' in enemy['conditions']) is landed
    assert ('grappled' in enemy['conditions']) is (carrier_fell == landed)
    fall_dice = ACTUAL_FALL_DICE * (int(carrier_fell) + int(landed))
    assert battle.rolls == [*battle.original_rolls, *ATTACK_DICE, *fall_dice]


async def assert_replays(client, battle, *, pending):
    original_move = await native(client, battle.url, '/reaction', battle.guest, battle.move)
    original_damage = await native(client, battle.url, '/damage-roll', battle.host, battle.damage)
    assert bool(original_move['pending_movement']) is pending
    assert bool(original_damage.get('pending_movement')) is pending
    assert original_damage['total_damage'] == battle.damage_result['total_damage']
    assert original_damage['maneuver_damage'] == battle.damage_result['maneuver_damage']
    assert await native(client, battle.url, '/reaction', battle.guest, battle.move) == original_move
    assert await native(client, battle.url, '/damage-roll', battle.host, battle.damage) == original_damage
    return original_move


@pytest.mark.parametrize('slot', [False, True], ids=['exhausted', 'automatic'])
async def test_hostile_maneuver_passenger_uses_its_own_reaction(client, db_session, authored_reaction_drop, slot):
    battle = await start_battle(db_session, client, authored_reaction_drop, slot=slot)
    saved = await snapshot(db_session, battle)
    assert_movement(battle, battle.opened, pending=False)
    assert_enemy(battle, paid=slot, landed=not slot, protected=slot)
    assert not windows(battle.session)
    assert await assert_replays(client, battle, pending=False) == battle.opened
    assert await snapshot(db_session, battle) == saved


@pytest.mark.parametrize('decision,group', [('decline', False), ('counterspell', False), ('counterspell', True)],
    ids=['decline', 'counterspell', 'simultaneous-counterspell'])
async def test_hostile_maneuver_passenger_counter_choice_reuses_all_three_receipts(
        client, db_session, authored_reaction_drop, decision, group):
    battle = await start_battle(db_session, client, authored_reaction_drop, observes=True, group=group)
    saved = await snapshot(db_session, battle)
    assert battle.opened.get('pending_counterspell'), (
        'No hostile Feather Fall window on the paid Maneuvering Attack step',
        battle.combat.entity_positions[battle.hostile_id], battle.hostile['hp_current'],
        battle.hostile['spell_slots'], battle.rolls[len(battle.original_rolls):])
    assert_movement(battle, battle.opened, pending=True)
    assert_enemy(battle, paid=True, landed=False, protected=False)
    window, = windows(battle.session).values()
    assert (window.caster_id, window.reactor_id) == (battle.hostile_id, battle.observer.id)
    assert window.stack[0].side == 'enemy' and window.stack[0].spell_level == 1
    board = await native(client, battle.url, '', battle.host)
    prompt = board['turn_states'][battle.observer.id]['pending_spell_reaction']
    assert (prompt['spell_name'], prompt['caster_id'], prompt['pending_reaction_id']) == (
        '羽落术', battle.hostile_id, window.reaction_id)
    guest_board = await native(client, battle.url, '', battle.guest)
    assert not guest_board['turn_states'][battle.observer.id].get('pending_spell_reaction')
    counters = decision == 'counterspell'
    command = choice(battle.observer, battle.combat, prompt, decision, **({'spell_slot_level': 3} if counters else {}))
    await native(client, battle.url, '/reaction', battle.guest, command, status=403)
    await native(client, battle.url, '/reaction', battle.host, {**command, 'target_id': battle.carrier.id}, status=409)
    altered = {**battle.move, 'maneuver_move_path': battle.move['maneuver_move_path'][:1]}
    await native(client, battle.url, '/reaction', battle.guest, altered, status=409)
    assert await assert_replays(client, battle, pending=True) == battle.opened
    assert await snapshot(db_session, battle) == saved

    terminal = await native(client, battle.url, '/reaction', battle.host, command)
    final = await snapshot(db_session, battle)
    assert not terminal['pending_movement'] and not terminal.get('pending_counterspell')
    assert terminal['reaction_effect']['outcome'] == ('countered' if counters else 'resolved')
    assert_enemy(battle, paid=True, landed=counters, protected=not counters, carrier_fell=group)
    assert battle.observer.spell_slots == {'3rd': int(not counters)}
    assert bool(get_turn_state(battle.combat, battle.observer.id).get('reaction_used')) is counters
    assert not windows(battle.session)
    restored = await assert_replays(client, battle, pending=False)
    assert_movement(battle, restored, pending=False, carrier_fell=group)
    assert await native(client, battle.url, '/reaction', battle.host, command) == terminal
    assert await snapshot(db_session, battle) == final


async def test_simultaneous_maneuver_fall_keeps_only_automatic_hostile_protection(
        client, db_session, authored_reaction_drop):
    battle = await start_battle(db_session, client, authored_reaction_drop, group=True)
    final = await snapshot(db_session, battle)
    assert_movement(battle, battle.opened, pending=False, carrier_fell=True)
    assert_enemy(battle, paid=True, landed=False, protected=True, carrier_fell=True)
    assert await assert_replays(client, battle, pending=False) == battle.opened
    assert await snapshot(db_session, battle) == final


async def test_enemy_and_party_nested_counters_keep_paid_maneuver_replay(
        client, db_session, authored_reaction_drop):
    helper = authored_reaction_drop[6]
    battle = await start_battle(db_session, client, authored_reaction_drop, observes=True, counter_chain=True)
    await snapshot(db_session, battle)
    assert battle.opened.get('pending_counterspell'), (
        'No hostile Feather Fall window on the paid Maneuvering Attack step',
        battle.combat.entity_positions[battle.hostile_id], battle.hostile['hp_current'], battle.hostile['spell_slots'])
    assert_movement(battle, battle.opened, pending=True)
    assert_enemy(battle, paid=True, landed=False, protected=False)
    original = (await native(client, battle.url, '', battle.host))['turn_states'][battle.observer.id]['pending_spell_reaction']
    parent_choice = choice(battle.observer, battle.combat, original, 'counterspell', spell_slot_level=3)
    intermediate = await native(client, battle.url, '/reaction', battle.host, parent_choice)
    assert intermediate.get('pending_counterspell') and intermediate['pending_movement']
    assert await native(client, battle.url, '/reaction', battle.host, parent_choice) == intermediate
    await snapshot(db_session, battle)
    assert_enemy(battle, paid=True, landed=False, protected=False)
    assert battle.observer.spell_slots == {'3rd': 0}
    guard = next(enemy for enemy in battle.session.game_state['enemies'] if enemy['id'] == COUNTER_GUARD)
    assert guard['spell_slots'] == {'3rd': 0} and get_turn_state(battle.combat, COUNTER_GUARD)['reaction_used']
    pending = (await native(client, battle.url, '', battle.host))['turn_states'][helper.id]['pending_spell_reaction']
    assert (pending['spell_name'], pending['caster_id']) == ('反制法术', COUNTER_GUARD)
    await assert_replays(client, battle, pending=True)

    final_choice = choice(helper, battle.combat, pending, 'counterspell', spell_slot_level=3)
    complete = await native(client, battle.url, '/reaction', battle.host, final_choice)
    saved = await snapshot(db_session, battle)
    assert not complete['pending_movement'] and complete['reaction_effect']['outcome'] == 'countered'
    assert_enemy(battle, paid=True, landed=True, protected=False)
    terminal = await assert_replays(client, battle, pending=False)
    assert_movement(battle, terminal, pending=False)
    assert not windows(battle.session)
    await db_session.refresh(helper)
    assert helper.spell_slots == {'3rd': 0} and get_turn_state(battle.combat, helper.id)['reaction_used']
    assert await native(client, battle.url, '/reaction', battle.host, final_choice) == complete
    first_terminal = await native(client, battle.url, '/reaction', battle.host, parent_choice)
    assert not first_terminal['pending_movement'] and not first_terminal.get('pending_counterspell')
    assert await native(client, battle.url, '/reaction', battle.host, parent_choice) == first_terminal
    assert await snapshot(db_session, battle) == saved
