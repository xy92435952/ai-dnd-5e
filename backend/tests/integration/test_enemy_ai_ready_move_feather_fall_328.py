"""An enemy's paid AI turn can trigger a player's dragging Ready movement."""
from copy import deepcopy
from dataclasses import dataclass
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from models import Character, CombatState, Session
from services import ai_combat_agent
from services.combat_death_save_service import turn_token
from services.combat_fall_move_service import is_falling_under_protection
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.instant_counterspell_service import windows
from tests.integration import test_enemy_ready_dragged_feather_fall_264 as ready
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401


pytestmark = [pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)]


@dataclass
class EnemyReady:
    session: Session
    combat: CombatState
    carrier: Character
    observer: Character
    mover: str
    passenger: str
    backup: str | None
    host: dict
    guest: dict
    ai: dict
    declaration: dict
    declared: dict
    release: dict
    released: dict
    rolls: list
    before: list
    plan: AsyncMock

    @property
    def url(self):
        return f'/game/combat/{self.session.id}'


async def _begin_enemy_ready(db, client, fixture, monkeypatch, *, has_slot, sees_cast, has_backup):
    _, session, combat, hero, carrier, observer, decoy, host, guest, queues, rolls = fixture
    decoy.conditions, decoy.condition_durations = [], {}
    observer.known_spells = observer.prepared_spells = ['Counterspell'] if sees_cast else []
    observer.spell_slots = {'3rd': 1} if sees_cast else {}
    if sees_cast:
        observer.level = 5
        observer.derived = {**calc_derived('Wizard', 5, observer.ability_scores), 'hp_max': 30}
    world = deepcopy(session.game_state)
    passenger, = world['enemies']
    passenger_id = str(passenger['id'])
    mover = str(uuid4())
    trigger = {**deepcopy(passenger), 'id': mover, 'name': 'Moving guard', 'spell_slots': {},
        'known_spells': [], 'prepared_spells': [], 'conditions': [], 'condition_durations': {}}
    passenger.update(level=5, char_class='Wizard', known_spells=['Feather Fall'], prepared_spells=['Feather Fall'],
        equipment={'gear': ['Small Feather']}, spell_slots={'1st': int(has_slot)},
        conditions=['grappled'], condition_durations={'grappled': {'source_id': carrier.id}})
    world['enemies'].append(trigger)
    session.game_state = world
    combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 10, 'y': 9, 'z': 20},
        decoy.id: {'x': 10, 'y': 10, 'z': 20}, passenger_id: {'x': 5, 'y': 7, 'z': 20},
        mover: {'x': 5, 'y': 5, 'z': 20}}
    other = [row for row in combat.turn_order if str(row['character_id']) != carrier.id]
    carrier_row = next(row for row in combat.turn_order if str(row['character_id']) == carrier.id)
    passenger_row = next(row for row in other if str(row['character_id']) == passenger_id)
    combat.turn_order = [carrier_row, {**passenger_row, 'character_id': mover, 'name': trigger['name']}, *other]
    backup = None
    if has_backup:
        backup = str(uuid4())
        name = 'Feather Fall backup'
        world['enemies'].append({**deepcopy(passenger), 'id': backup, 'name': name, 'conditions': [],
            'condition_durations': {}, 'spell_slots': {'2nd': 1}})
        session.game_state = deepcopy(world)
        combat.entity_positions = {**combat.entity_positions, backup: {'x': 6, 'y': 8, 'z': 20}}
        combat.turn_order = [*combat.turn_order, {**passenger_row, 'character_id': backup, 'name': name}]
    combat.current_turn_index = 0
    combat.turn_states = {**combat.turn_states, carrier.id: {
        **get_turn_state(combat, carrier.id), 'action_used': False}}
    queues[6].clear()
    queues[6].extend(value for _, value in ready.ACTUAL_FALL_DICE)
    before = list(rolls)
    await db.commit()

    plan = AsyncMock(return_value={'action_type': 'disengage', 'target_id': carrier.id, 'reason': 'Follow the ledge',
        '_planned': True, '_destination': {'x': 3, 'y': 5}})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', plan)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    url = f'/game/combat/{session.id}'
    declaration = {'entity_id': carrier.id, 'action_type': 'move', 'target_id': mover, 'move_to_x': 3,
        'move_to_y': 6, 'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    declared = await ready.native(client, url, '/ready-action', guest, declaration)
    await db.refresh(combat)
    await ready.native(client, url, '/end-turn', guest, {'combat_id': combat.id,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
    await db.refresh(combat)
    assert combat.turn_order[combat.current_turn_index]['character_id'] == mover
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    first = await ready.native(client, url, '/ai-turn', host, ai)
    assert first['pending_movement'] and first['entity_positions'][mover] == ready.PARENT_PAUSE
    assert first['movement_used'] == 1 and plan.await_count == 1
    await db.refresh(combat)
    root = movement_frame(combat, mover, 0)
    assert root['phase'] == 'ready'
    assert await ready.native(client, url, '/ai-turn', host, ai) == first
    board = await ready.native(client, url, '', guest)
    prompt = board['turn_states'][carrier.id]['pending_ready_trigger']
    assert (prompt['trigger'], prompt['target_id']) == ('readied_move', mover)
    release = {'character_id': carrier.id, 'combat_id': combat.id, 'target_id': mover,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'ready_move'}
    released = await ready.native(client, url, '/reaction', guest, release)
    return EnemyReady(session, combat, carrier, observer, mover, passenger_id, backup, host, guest, ai,
        declaration, declared, release, released, rolls, before, plan)


@pytest.mark.parametrize('mode', ['self-cast', 'no-slots', 'allow', 'counter', 'counter-rescue'])
async def test_enemy_ai_trigger_can_release_the_carriers_ready_drag_on_the_real_ledge(
        client, db_session, authored_reaction_drop, monkeypatch, mode):
    has_slot = mode != 'no-slots'
    sees_cast = mode in {'allow', 'counter', 'counter-rescue'}
    counters = mode in {'counter', 'counter-rescue'}
    protected = mode in {'self-cast', 'allow', 'counter-rescue'}
    battle = await _begin_enemy_ready(db_session, client, authored_reaction_drop, monkeypatch,
        has_slot=has_slot, sees_cast=sees_cast, has_backup=mode == 'counter-rescue')
    for row in (battle.session, battle.combat, battle.observer):
        await db_session.refresh(row)
    answer, closed = None, None
    if sees_cast:
        assert battle.released['pending_movement'] and battle.released['pending_counterspell']
        assert not battle.released['reaction_prompt']
        assert battle.combat.entity_positions[battle.passenger] == ready.PASSENGER_DROP
        window, = windows(battle.session).values()
        assert (window.caster_id, window.reactor_id, window.stack[0].spell_level) == (
            battle.passenger, battle.observer.id, 1)
        player = await ready.native(client, battle.url, '', battle.host)
        other = await ready.native(client, battle.url, '', battle.guest)
        prompt = player['turn_states'][battle.observer.id]['pending_spell_reaction']
        assert prompt['pending_reaction_id'] == window.reaction_id
        assert not other['turn_states'][battle.observer.id].get('pending_spell_reaction')
        ai_wait = await ready.native(client, battle.url, '/ai-turn', battle.host, battle.ai)
        assert ai_wait['reaction_prompt']['pending_reaction_id'] == window.reaction_id
        assert ai_wait['pending_movement'] and ai_wait['pending_counterspell']
        assert await ready.native(client, battle.url, '/ai-turn', battle.host, battle.ai) == ai_wait
        assert await ready.native(client, battle.url, '/reaction', battle.guest, battle.release) == battle.released
        answer = choice(battle.observer, battle.combat, prompt, 'counterspell' if counters else 'decline',
            **({'spell_slot_level': 3} if counters else {}))
        await ready.native(client, battle.url, '/reaction', battle.guest, answer, status=403)
        closed = await ready.native(client, battle.url, '/reaction', battle.host, answer)
        assert closed['reaction_effect']['outcome'] == ('countered' if counters else 'resolved')

    for row in (battle.session, battle.combat, battle.observer):
        await db_session.refresh(row)
    enemy = next(row for row in battle.session.game_state['enemies'] if row['id'] == battle.passenger)
    position = battle.combat.entity_positions[battle.passenger]
    expected = ready.PASSENGER_DROP if protected else {**ready.PASSENGER_DROP, 'z': 0}
    assert (position, enemy['hp_current'], enemy['spell_slots'], battle.rolls[len(battle.before):]) == (
        expected, 100 if protected else 93, {'1st': 0}, [] if protected else ready.ACTUAL_FALL_DICE)
    assert is_falling_under_protection(battle.session, battle.combat, battle.passenger) is protected
    assert get_turn_state(battle.combat, battle.passenger)['reaction_used'] is has_slot
    assert get_turn_state(battle.combat, battle.carrier.id)['reaction_used']
    assert ('prone' in enemy['conditions']) is (not protected)
    if sees_cast:
        assert battle.observer.spell_slots == {'3rd': int(not counters)}
    if battle.backup:
        rescue = next(row for row in battle.session.game_state['enemies'] if row['id'] == battle.backup)
        assert rescue['spell_slots'] == {'2nd': 0}
        assert get_turn_state(battle.combat, battle.backup)['reaction_used']
    assert not windows(battle.session)

    terminal = await ready.native(client, battle.url, '/ai-turn', battle.host, battle.ai)
    assert terminal['entity_positions'][battle.mover] == ready.PARENT_END and not terminal['pending_movement']
    entry, = [row for row in terminal['ready_action_results'] if row.get('action_type') == 'move']
    assert entry['distance_ft'] == 5 and entry['movement_stop']['reason'] == 'fall'
    for row in (battle.session, battle.combat):
        await db_session.refresh(row)
    assert get_turn_state(battle.combat, battle.mover)['movement_used'] == 2
    persisted = deepcopy((battle.session.game_state, battle.combat.turn_states, battle.combat.entity_positions))
    assert await ready.native(client, battle.url, '/ai-turn', battle.host, battle.ai) == terminal
    release = await ready.native(client, battle.url, '/reaction', battle.guest, battle.release)
    assert not release['pending_movement']
    assert await ready.native(client, battle.url, '/reaction', battle.guest, battle.release) == release
    assert await ready.native(client, battle.url, '/ready-action', battle.guest, battle.declaration) == battle.declared
    if answer:
        assert await ready.native(client, battle.url, '/reaction', battle.host, answer) == closed
    for row in (battle.session, battle.combat):
        await db_session.refresh(row)
    assert (battle.session.game_state, battle.combat.turn_states, battle.combat.entity_positions) == persisted
    battle.plan.assert_awaited_once()
