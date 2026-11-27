"""A hostile passenger may use its own Feather Fall on a Ready movement step."""
from copy import deepcopy
from dataclasses import dataclass
from uuid import uuid4

import pytest

from models import Character, CombatState, Session, SessionMember, User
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
PARENT_PAUSE = {'x': 4, 'y': 5, 'z': 20}
PARENT_END = {'x': 3, 'y': 5, 'z': 20}


@dataclass
class ReadyEncounter:
    session: Session
    combat: CombatState
    mover: Character
    carrier: Character
    observer: Character
    hostile_id: str
    mover_auth: dict
    carrier_auth: dict
    observer_auth: dict
    rolls: list
    original_rolls: list
    declaration: dict
    declared: dict
    root: dict
    release: dict
    released: dict

    @property
    def url(self):
        return f'/game/combat/{self.session.id}'

    @property
    def hostile(self):
        return next(row for row in self.session.game_state['enemies'] if row['id'] == self.hostile_id)


async def start_encounter(db, client, fixture, *, slots=(1, 1), observes=False, group=False):
    _, session, combat, mover, carrier, observer, decoy, mover_auth, carrier_auth, queues, rolls = fixture
    if group:
        await add_carrier_ledge(db, fixture)
    decoy.conditions, decoy.condition_durations = [], {}
    observer.known_spells = observer.prepared_spells = ['Counterspell'] if observes else []
    observer.spell_slots = {'3rd': 1} if observes else {}
    observer_auth = mover_auth
    if observes:
        user = User(id=str(uuid4()), username='ready264_observer', password_hash='unused')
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

    world = deepcopy(session.game_state)
    enemy, = world['enemies']
    identity = enemy['id']
    enemy.update(char_class='Wizard', level=5, known_spells=['Feather Fall'],
        prepared_spells=['Feather Fall'], equipment={'gear': ['Small Feather']},
        spell_slots=dict(zip(('1st', '2nd'), slots, strict=True)), conditions=['grappled'],
        condition_durations={'grappled': {'source_id': carrier.id}})
    session.game_state = world
    combat.entity_positions = {**combat.entity_positions, decoy.id: {'x': 10, 'y': 10, 'z': 20},
        identity: {'x': 5, 'y': 7, 'z': 20}}
    mover_turn = combat.current_turn_index
    combat.current_turn_index = next(i for i, row in enumerate(combat.turn_order) if row['character_id'] == carrier.id)
    combat.turn_states = {**combat.turn_states,
        carrier.id: {**combat.turn_states[carrier.id], 'action_used': False},
        identity: {**combat.turn_states.get(identity, {}), 'reaction_used': False}}
    queues[6].clear()
    queues[6].extend(value for _, value in ACTUAL_FALL_DICE * (2 if group else 1))
    original_rolls = list(rolls)
    await db.commit()

    url = f'/game/combat/{session.id}'
    declaration = {'entity_id': carrier.id, 'action_type': 'move', 'target_id': mover.id,
        'move_to_x': 3, 'move_to_y': 6, 'combat_id': combat.id,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    declared = await native(client, url, '/ready-action', carrier_auth, declaration)
    await db.refresh(combat)
    assert get_turn_state(combat, carrier.id)['action_used']
    combat.current_turn_index = mover_turn
    await db.commit()

    root = {'entity_id': mover.id, 'combat_id': combat.id, 'expected_turn_token': turn_token(combat),
        'request_id': str(uuid4()), 'to_x': 3, 'to_y': 5}
    first = await native(client, url, '/move', mover_auth, root)
    assert first['pending_movement'] and first['movement_used'] == 1
    assert first['entity_positions'][mover.id] == PARENT_PAUSE
    board = await native(client, url, '', carrier_auth)
    prompt = board['turn_states'][carrier.id]['pending_ready_trigger']
    assert prompt['trigger'] == 'readied_move' and prompt['target_id'] == mover.id
    release = {'character_id': carrier.id, 'combat_id': combat.id, 'target_id': mover.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'ready_move'}
    released = await native(client, url, '/reaction', carrier_auth, release)
    return ReadyEncounter(session, combat, mover, carrier, observer, identity, mover_auth, carrier_auth,
        observer_auth, rolls, original_rolls, declaration, declared, root, release, released)


async def snapshot(db, encounter):
    for row in (encounter.session, encounter.combat, encounter.mover, encounter.carrier, encounter.observer):
        await db.refresh(row)
    return deepcopy((encounter.session.game_state, encounter.combat.entity_positions, encounter.combat.turn_states,
        encounter.carrier.hp_current, encounter.carrier.conditions, encounter.observer.spell_slots, encounter.rolls))


def assert_route(encounter, original, *, waiting, carrier_fell=False):
    combat, mover, carrier = encounter.combat, encounter.mover, encounter.carrier
    parent = movement_frame(combat, mover.id, 0)
    child = movement_frame(combat, carrier.id, 1)
    assert original['pending_movement'] is waiting and original['movement_used'] == (1 if waiting else 2)
    assert combat.entity_positions[mover.id] == (PARENT_PAUSE if waiting else PARENT_END)
    assert combat.entity_positions[carrier.id] == {**CARRIER_DROP, 'z': 0 if carrier_fell else 20}
    assert carrier.hp_current == (23 if carrier_fell else 30)
    state = get_turn_state(combat, carrier.id)
    assert state['movement_used'] == 25 and state['reaction_used'] and state['action_used']
    if waiting:
        assert parent['request']['request_id'] == encounter.root['request_id'] and parent['phase'] == 'ready'
        assert child['source']['kind'] == 'ready' and child['source']['parent_owner_id'] == mover.id
        movement = child['result']
    else:
        assert parent is None and child is None
        movement, = original['ready_action_results']
        assert movement['actor_id'] == carrier.id and movement['movement_stop']['reason'] == 'fall'
        assert not movement['pending_movement']
    assert movement['path'] == [{'x': 4, 'y': 6}]
    assert movement['distance_ft'] == movement['cost_ft'] == 5


def assert_enemy(encounter, *, slots, paid, landed, protected, carrier_fell=False):
    enemy = encounter.hostile
    seen = (encounter.combat.entity_positions[encounter.hostile_id], enemy['hp_current'], enemy['spell_slots'])
    assert seen == ({**PASSENGER_DROP, 'z': 0 if landed else 20}, 93 if landed else 100, slots), (
        'Ready movement entered the real ledge without applying the expected hostile Feather Fall',
        seen, encounter.rolls[len(encounter.original_rolls):])
    assert bool(get_turn_state(encounter.combat, encounter.hostile_id).get('reaction_used')) is paid
    assert is_falling_under_protection(encounter.session, encounter.combat, encounter.hostile_id) is protected
    assert ('prone' in enemy['conditions']) is landed
    assert ('grappled' in enemy['conditions']) is (landed == carrier_fell)
    assert encounter.rolls == [*encounter.original_rolls, *ACTUAL_FALL_DICE * (int(landed) + int(carrier_fell))]


async def replays(client, encounter, *, waiting):
    declare = await native(client, encounter.url, '/ready-action', encounter.carrier_auth, encounter.declaration)
    assert declare == encounter.declared
    root = await native(client, encounter.url, '/move', encounter.mover_auth, encounter.root)
    release = await native(client, encounter.url, '/reaction', encounter.carrier_auth, encounter.release)
    assert root['pending_movement'] is waiting and release['pending_movement'] is waiting
    assert await native(client, encounter.url, '/move', encounter.mover_auth, encounter.root) == root
    assert await native(client, encounter.url, '/reaction', encounter.carrier_auth, encounter.release) == release
    return root, release


@pytest.mark.parametrize('slots,group', [((0, 0), False), ((1, 1), False), ((0, 1), False), ((1, 1), True)],
    ids=['exhausted', 'automatic-lowest', 'automatic-next-slot', 'automatic-simultaneous'])
async def test_hostile_ready_drag_spends_its_own_slot_on_the_actual_entered_step(
        client, db_session, authored_reaction_drop, slots, group):
    encounter = await start_encounter(db_session, client, authored_reaction_drop, slots=slots, group=group)
    saved = await snapshot(db_session, encounter)
    assert not encounter.released['pending_movement']
    pays = bool(any(slots))
    assert_enemy(encounter, slots={'1st': 0, '2nd': int(all(slots))},
        paid=pays, landed=not pays, protected=pays, carrier_fell=group)
    assert not windows(encounter.session)
    root, release = await replays(client, encounter, waiting=False)
    assert release == encounter.released
    assert_route(encounter, root, waiting=False, carrier_fell=group)
    assert await snapshot(db_session, encounter) == saved


@pytest.mark.parametrize('decision,group', [('decline', False), ('counterspell', False), ('counterspell', True)],
    ids=['decline', 'counterspell', 'simultaneous-counterspell'])
async def test_hostile_ready_drag_counterspell_replays_three_owners_and_both_moves(
        client, db_session, authored_reaction_drop, decision, group):
    encounter = await start_encounter(db_session, client, authored_reaction_drop, observes=True, group=group)
    waiting = await snapshot(db_session, encounter)
    assert encounter.released['pending_movement'] and windows(encounter.session), (
        'No hostile Feather Fall window on the paid Ready step',
        encounter.combat.entity_positions[encounter.hostile_id], encounter.hostile['hp_current'],
        encounter.hostile['spell_slots'], encounter.rolls[len(encounter.original_rolls):])
    assert_enemy(encounter, slots={'1st': 0, '2nd': 1}, paid=True, landed=False, protected=False)
    window, = windows(encounter.session).values()
    assert (window.caster_id, window.reactor_id) == (encounter.hostile_id, encounter.observer.id)
    assert window.stack[0].side == 'enemy' and window.stack[0].spell_level == 1
    board = await native(client, encounter.url, '', encounter.observer_auth)
    prompt = board['turn_states'][encounter.observer.id]['pending_spell_reaction']
    assert (prompt['spell_name'], prompt['caster_id'], prompt['pending_reaction_id']) == (
        '羽落术', encounter.hostile_id, window.reaction_id)
    for owner in (encounter.mover_auth, encounter.carrier_auth):
        public = await native(client, encounter.url, '', owner)
        assert not public['turn_states'][encounter.observer.id].get('pending_spell_reaction')

    counters = decision == 'counterspell'
    counter = choice(encounter.observer, encounter.combat, prompt, decision, **({'spell_slot_level': 3} if counters else {}))
    await native(client, encounter.url, '/reaction', encounter.carrier_auth, counter, status=403)
    await native(client, encounter.url, '/reaction', encounter.mover_auth, counter, status=403)
    await native(client, encounter.url, '/reaction', encounter.observer_auth,
        {**counter, 'target_id': encounter.carrier.id}, status=409)
    await native(client, encounter.url, '/move', encounter.mover_auth, {**encounter.root, 'to_x': 4}, status=409)
    await native(client, encounter.url, '/reaction', encounter.carrier_auth,
        {**encounter.release, 'target_id': encounter.observer.id}, status=409)
    root, opened = await replays(client, encounter, waiting=True)
    assert opened == encounter.released
    assert_route(encounter, root, waiting=True)
    assert await snapshot(db_session, encounter) == waiting

    terminal = await native(client, encounter.url, '/reaction', encounter.observer_auth, counter)
    final = await snapshot(db_session, encounter)
    assert not terminal['pending_movement'] and not terminal.get('pending_counterspell')
    assert terminal['reaction_effect']['outcome'] == ('countered' if counters else 'resolved')
    assert_enemy(encounter, slots={'1st': 0, '2nd': 1}, paid=True,
        landed=counters, protected=not counters, carrier_fell=group)
    assert encounter.observer.spell_slots == {'3rd': int(not counters)}
    assert bool(get_turn_state(encounter.combat, encounter.observer.id).get('reaction_used')) is counters
    assert not windows(encounter.session)
    root, released = await replays(client, encounter, waiting=False)
    assert released['entity_positions'] == terminal['entity_positions'] == root['entity_positions']
    assert_route(encounter, root, waiting=False, carrier_fell=group)
    assert await native(client, encounter.url, '/reaction', encounter.observer_auth, counter) == terminal
    assert await snapshot(db_session, encounter) == final
