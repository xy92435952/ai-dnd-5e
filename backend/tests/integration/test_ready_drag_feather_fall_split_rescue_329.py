"""Resolve each passenger in the covering Feather Fall without widening its range."""
import pytest

from services.combat_fall_move_service import is_falling_under_protection
from services.instant_counterspell_service import windows
from tests.integration import test_enemy_ready_dragged_feather_fall_264 as ready
from tests.integration.test_enemy_ally_reaction_dragged_feather_fall_276 import _add_rescuers
from tests.integration.test_enemy_ally_thunderwave_feather_fall_272 import assert_ally, slots
from tests.integration.test_enemy_reaction_move_group_feather_fall_326 import SECOND, place_second_passenger
from tests.integration.test_enemy_ready_move_group_feather_fall_327 import SECOND_EDGE, _prompt
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401


pytestmark = [pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)]


async def _encounter(client, db, fixture, monkeypatch, *, observed):
    native = ready.native
    monkeypatch.setattr(ready, 'PARENT_PAUSE', {'x': 4, 'y': 4, 'z': 20})
    monkeypatch.setattr(ready, 'PARENT_END', {'x': 3, 'y': 4, 'z': 20})
    rescuers = []

    async def native_with_passengers(client, url, path, headers, payload=None, **kwargs):
        if path == '/ready-action' and not rescuers:
            _, _, combat, mover, *_ = fixture
            combat.entity_positions = {**combat.entity_positions, mover.id: {'x': 5, 'y': 4, 'z': 20}}
            # (17,7) is 60 ft from SECOND and 65 ft from the original guard.
            # The wall blocks (0,9) to SECOND, leaving the original guard visible.
            rescuers.extend(await _add_rescuers(db, fixture, (
                {'slots': (1, 0), 'offset': (13, 0)},
                {'slots': (0, 1), 'offset': (-4, 2)},
            ), ready.PASSENGER_DROP))
            await place_second_passenger(db, fixture, SECOND_EDGE)
            combat.grid_data = {**combat.grid_data, '2_7': 'wall'}
            await db.commit()
        if path == '/move' and payload is not None and payload.get('to_y') == 5:
            payload['to_y'] = 4
        return await native(client, url, path, headers, payload, **kwargs)

    monkeypatch.setattr(ready, 'native', native_with_passengers)
    battle = await ready.start_encounter(db, client, fixture, slots=(0, 0), observes=observed)
    return battle, rescuers


@pytest.mark.parametrize('decision', ['automatic', 'decline', 'counterspell'])
async def test_ready_drag_splits_rescue_by_legal_coverage(
        client, db_session, authored_reaction_drop, monkeypatch, decision):
    battle, (first_rescuer, second_rescuer) = await _encounter(
        client, db_session, authored_reaction_drop, monkeypatch, observed=decision != 'automatic')
    await ready.snapshot(db_session, battle)
    targets = {battle.hostile_id: ready.PASSENGER_DROP, SECOND: SECOND_EDGE}

    if decision != 'automatic':
        first, = windows(battle.session).values()
        assert (first.caster_id, first.reactor_id) == (first_rescuer, battle.observer.id)
        assert first.cast_state['payment']['target_ids'] == [SECOND]
        assert first.cast_state['fall_snapshot']['version'] == 2
        assert {event['target_id'] for event in first.cast_state['fall_snapshot']['events']} == set(targets)
        prompt = await _prompt(client, battle, battle.observer, battle.observer_auth,
            (battle.mover_auth, battle.carrier_auth))
        first_choice = choice(battle.observer, battle.combat, prompt, 'decline')
        first_result = await ready.native(client, battle.url, '/reaction', battle.observer_auth, first_choice)
        await ready.snapshot(db_session, battle)
        assert first_result['reaction_effect']['outcome'] == 'resolved'
        assert first_result['reaction_effect']['target_ids'] == [SECOND]
        assert first_result['pending_counterspell']
        assert battle.observer.spell_slots == {'3rd': 1}
        assert is_falling_under_protection(battle.session, battle.combat, SECOND)
        assert not is_falling_under_protection(battle.session, battle.combat, battle.hostile_id)
        assert battle.rolls == battle.original_rolls
        assert {identity: battle.combat.entity_positions[identity] for identity in targets} == targets

        successor, = windows(battle.session).values()
        assert (successor.caster_id, successor.reactor_id) == (second_rescuer, battle.observer.id)
        assert successor.reaction_id != first.reaction_id
        assert successor.cast_state['payment']['target_ids'] == [battle.hostile_id]
        assert successor.cast_state['fall_snapshot']['event']['target_id'] == battle.hostile_id
        prompt = await _prompt(client, battle, battle.observer, battle.observer_auth,
            (battle.mover_auth, battle.carrier_auth))
        second_choice = choice(battle.observer, battle.combat, prompt, decision,
            **({'spell_slot_level': 3} if decision == 'counterspell' else {}))
        waiting = await ready.snapshot(db_session, battle)
        root, _ = await ready.replays(client, battle, waiting=True)
        ready.assert_route(battle, root, waiting=True)
        assert await ready.snapshot(db_session, battle) == waiting
        second_result = await ready.native(client, battle.url, '/reaction', battle.observer_auth, second_choice)
        assert second_result['reaction_effect']['target_ids'] == [battle.hostile_id]
        assert second_result['reaction_effect']['outcome'] == (
            'countered' if decision == 'counterspell' else 'resolved')
        assert not second_result['pending_movement']

    final = await ready.snapshot(db_session, battle)
    protected = {SECOND} if decision == 'counterspell' else set(targets)
    assert not windows(battle.session)
    assert_ally(battle, first_rescuer, slots(0, 0), reacted=True)
    assert_ally(battle, second_rescuer, slots(0, 0), reacted=True)
    if decision != 'automatic':
        assert battle.observer.spell_slots == {'3rd': int(decision != 'counterspell')}
    for identity, point in targets.items():
        enemy = next(row for row in battle.session.game_state['enemies'] if row['id'] == identity)
        saved = identity in protected
        assert (battle.combat.entity_positions[identity], enemy['hp_current']) == (
            ({**point, 'z': 20}, 100) if saved else ({**point, 'z': 0}, 93))
        assert is_falling_under_protection(battle.session, battle.combat, identity) is saved

    root, release = await ready.replays(client, battle, waiting=False)
    ready.assert_route(battle, root, waiting=False)
    assert release['entity_positions'] == root['entity_positions']
    movement, = root['ready_action_results']
    hazards = {row['target_id']: row for row in movement['hazards'] if row.get('target_id') in targets}
    assert set(hazards) == set(targets)
    for identity, caster in ((SECOND, first_rescuer), (battle.hostile_id, second_rescuer)):
        hazard = hazards[identity]
        assert hazard['feather_fall']['caster_id'] == caster
        assert hazard['feather_fall']['target_ids'] == [identity]
        if identity in protected:
            assert hazard['protected'] and not hazard.get('final_damage')
        else:
            assert hazard['final_damage'] == 7
    if decision != 'automatic':
        first_replay = await ready.native(client, battle.url, '/reaction', battle.observer_auth, first_choice)
        assert first_replay['reaction_effect'] == first_result['reaction_effect']
        assert not first_replay['pending_movement']
        assert await ready.native(client, battle.url, '/reaction', battle.observer_auth, second_choice) == second_result
    assert await ready.snapshot(db_session, battle) == final
    assert battle.rolls == battle.original_rolls + ready.ACTUAL_FALL_DICE * (len(targets) - len(protected))
