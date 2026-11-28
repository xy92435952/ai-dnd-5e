"""Encounter closure preserves both paid Ready-drag passengers and their receipts."""

from copy import deepcopy

import pytest

from services import ai_combat_agent
from services.combat_fall_move_service import is_falling_under_protection
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state
from services.instant_counterspell_service import windows
from services.long_casting_clock_service import finish_combat_clock, world_tick
from tests.integration import test_enemy_ready_dragged_feather_fall_264 as ready
from tests.integration.test_enemy_ai_ready_move_feather_fall_328 import _begin_enemy_ready
from tests.integration.test_enemy_reaction_move_group_feather_fall_326 import SECOND, place_second_passenger
from tests.integration.test_enemy_ready_move_group_feather_fall_327 import (
    SECOND_EDGE, _encounter, _prompt, _rear_observer,
)
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401


pytestmark = [pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)]


async def _run_enemy_root(client, db, fixture, monkeypatch, *, backup):
    native = ready.native
    rear = None
    placed = False
    monkeypatch.setattr(ready, 'PARENT_PAUSE', {'x': 4, 'y': 4, 'z': 20})

    async def with_second_passenger(client, url, path, headers, payload=None, **kwargs):
        nonlocal rear, placed
        if path == '/ready-action' and not placed:
            placed = True
            _, _, combat, *_ = fixture
            combat.entity_positions = {**combat.entity_positions, payload['target_id']: {'x': 5, 'y': 4, 'z': 20}}
            ai_combat_agent.get_ai_decision.return_value['_destination']['y'] = 4
            await place_second_passenger(db, fixture, SECOND_EDGE)
            if backup:
                rear = await _rear_observer(db, fixture)
        return await native(client, url, path, headers, payload, **kwargs)

    monkeypatch.setattr(ready, 'native', with_second_passenger)
    battle = await _begin_enemy_ready(db, client, fixture, monkeypatch,
        has_slot=True, sees_cast=True, has_backup=backup)
    return battle, rear


def _closed(response, positions):
    assert response['combat_over'] is True
    assert response['pending_movement'] is False
    assert not response.get('pending_counterspell') and not response.get('reaction_prompt')
    assert response['entity_positions'] == positions


def _close_ready_entry(response, carrier):
    child, = [entry for entry in response['ready_action_results'] if entry['actor_id'] == carrier.id]
    assert child['distance_ft'] == child['cost_ft'] == 5 and child['movement_stop']['reason'] == 'combat_ended'
    assert child['pending_movement'] is False and not child.get('reaction_prompt')
    return child


@pytest.mark.parametrize(('origin', 'backup'), [('human', False), ('human', True), ('enemy-ai', False), ('enemy-ai', True)],
    ids=['human-first', 'human-backup', 'enemy-first', 'enemy-backup'])
async def test_close_grouped_ready_drag_replays_completed_movement_and_paid_choices(
        client, db_session, authored_reaction_drop, monkeypatch, origin, backup):
    if origin == 'human':
        battle, ally, rear_pair = await _encounter(client, db_session, authored_reaction_drop, monkeypatch, 'decline')
        opener = ('/move', battle.mover_auth, battle.root)
        mover, passenger = battle.mover.id, battle.hostile_id
        carrier_auth, observer_auth, before = battle.carrier_auth, battle.observer_auth, battle.original_rolls
    else:
        battle, rear_pair = await _run_enemy_root(client, db_session, authored_reaction_drop, monkeypatch, backup=backup)
        ally = battle.backup
        opener = ('/ai-turn', battle.host, battle.ai)
        mover, passenger = battle.mover, battle.passenger
        carrier_auth, observer_auth, before = battle.guest, battle.host, battle.before
    session, combat = battle.session, battle.combat
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(battle.observer)
    targets = {passenger: ready.PASSENGER_DROP, SECOND: SECOND_EDGE}
    first, = windows(session).values()
    assert battle.released['pending_movement'] and battle.released['pending_counterspell']
    assert (first.caster_id, first.reactor_id, first.stack[0].spell_level) == (passenger, battle.observer.id, 1)
    assert set(first.cast_state['payment']['target_ids']) == set(targets)
    answer = None
    if backup:
        rear, rear_auth = rear_pair
        first_prompt = await _prompt(client, battle, battle.observer, observer_auth, (carrier_auth, rear_auth))
        answer = choice(battle.observer, combat, first_prompt, 'counterspell', spell_slot_level=3)
        result = await ready.native(client, battle.url, '/reaction', observer_auth, answer)
        await db_session.refresh(session)
        await db_session.refresh(combat)
        await db_session.refresh(battle.observer)
        successor, = windows(session).values()
        assert result['pending_counterspell'] and result['reaction_effect']['outcome'] == 'countered'
        assert (successor.caster_id, successor.reactor_id, successor.stack[0].spell_level) == (ally, rear.id, 2)
        assert set(successor.cast_state['payment']['target_ids']) == set(targets)
        assert (await _prompt(client, battle, rear, rear_auth, (observer_auth, carrier_auth)))['pending_reaction_id'] == successor.reaction_id

    assert get_turn_state(combat, mover)['movement_used'] == 1
    assert {target: combat.entity_positions[target] for target in targets} == targets
    positions = deepcopy(combat.entity_positions)
    tick = world_tick(session)
    await finish_combat_clock(db_session, session, combat)
    stored_ready = get_turn_state(combat, battle.carrier.id)['ready_action_resolved']
    assert movement_frame(combat, mover, 0) is None
    assert movement_frame(combat, battle.carrier.id, 1) is None
    assert combat.entity_positions == positions
    assert get_turn_state(combat, mover)['movement_used'] == 1
    assert get_turn_state(combat, battle.carrier.id)['reaction_used']
    assert get_turn_state(combat, passenger)['reaction_used']
    if backup:
        assert get_turn_state(combat, ally)['reaction_used']
    for target in targets:
        assert not is_falling_under_protection(session, combat, target)
    await db_session.delete(combat)
    await db_session.commit()
    await db_session.refresh(session)

    assert not session.combat_active and not windows(session) and world_tick(session) == tick + 1
    enemies = {row['id']: row for row in session.game_state['enemies']}
    assert enemies[passenger]['spell_slots']['1st'] == 0
    assert all(enemies[identity]['hp_current'] == 100 for identity in targets)
    assert battle.observer.spell_slots == {'3rd': 0 if backup else 1}
    if backup:
        await db_session.refresh(rear)
        assert rear.spell_slots == {'3rd': 1}
        assert enemies[ally]['spell_slots']['2nd'] == 0
    assert battle.rolls == before
    saved = deepcopy(session.game_state)
    root = await ready.native(client, battle.url, *opener)
    release = await ready.native(client, battle.url, '/reaction', carrier_auth, battle.release)
    for response in (root, release, release['movement_result']):
        _closed(response, positions)
    closed_movements = {'root': root, 'release.movement_result': release['movement_result']}
    assert await ready.native(client, battle.url, *opener) == root
    assert await ready.native(client, battle.url, '/reaction', carrier_auth, battle.release) == release
    assert await ready.native(client, battle.url, '/ready-action', carrier_auth, battle.declaration) == battle.declared
    if answer:
        countered = await ready.native(client, battle.url, '/reaction', observer_auth, answer)
        _closed(countered, positions)
        assert countered['reaction_effect']['outcome'] == 'countered'
        _closed(countered['movement_result'], positions)
        closed_movements['first_counter.movement_result'] = countered['movement_result']
        assert await ready.native(client, battle.url, '/reaction', observer_auth, answer) == countered
    if origin == 'enemy-ai':
        battle.plan.assert_awaited_once()
    await db_session.refresh(session)
    assert session.game_state == saved and battle.rolls == before

    stale = []
    resolved_states = {'stored.turn_state': {'ready_action_resolved': stored_ready},
        'release.turn_state': release.get('turn_state')}
    if answer:
        resolved_states['first_counter.turn_state'] = countered.get('turn_state')
    for label, response in closed_movements.items():
        child = _close_ready_entry(response, battle.carrier)
        resolved_states[f'{label}.ready.turn_state'] = child.get('turn_state')
        for field in ('movement', 'dice_result', 'special_action'):
            if (response.get(field) or {}).get('pending'):
                stale.append(f'{label}.{field}.pending')
    for label, state in resolved_states.items():
        resolved = (state or {}).get('ready_action_resolved') or {}
        if resolved.get('pending_movement') or resolved.get('reaction_prompt'):
            stale.append(f'{label}.ready_action_resolved')
    assert not stale, ', '.join(stale)
