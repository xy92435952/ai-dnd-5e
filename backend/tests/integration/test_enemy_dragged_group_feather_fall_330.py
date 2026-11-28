"""Same-step hostile passengers share one ordinary-movement Feather Fall."""

from copy import deepcopy

import pytest

from services.combat_fall_move_service import is_falling_under_protection
from services.combat_turn_state_service import get_turn_state
from services.instant_counterspell_service import windows
from tests.integration.test_enemy_ally_reaction_dragged_feather_fall_276 import _add_rescuers
from tests.integration.test_enemy_ally_thunderwave_feather_fall_272 import assert_ally, slots
from tests.integration.test_enemy_dragged_backup_feather_fall_326 import enemy
from tests.integration.test_enemy_dragged_feather_fall_262 import (
    assert_paid_steps,
    prepare_enemy_drag,
    request,
    snapshot,
)
from tests.integration.test_enemy_reaction_move_group_feather_fall_326 import SECOND, place_second_passenger
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401
from tests.integration.test_voluntary_drag_feather_fall_247 import ACTUAL_FALL_DICE, CARRIER_DROP, PASSENGER_DROP


pytestmark = [
    pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True),
]
SECOND_DROP = {'x': 5, 'y': 5, 'z': 20}


async def prepare_group(db, fixture, mode, *, split=False, layout='passenger'):
    observed = mode in {'decline', 'counterspell'}
    battle = await prepare_enemy_drag(db, fixture, 'counterspell' if observed else 'exhausted', layout=layout)
    world = deepcopy(battle.session.game_state)
    world['enemies'][0]['spell_slots'] = slots(0, 0)
    battle.session.game_state = world
    rule = {'slots': (0, int(mode != 'exhausted'))}
    if mode == 'range' or split:
        # From (17,7,20), the rear passenger is within 60 feet and the front is 65 feet away.
        rule['offset'] = (13, 0)
    rules = (rule, {'slots': (0, 1), 'offset': (-4, 2)}) if split else (rule,)
    allies = await _add_rescuers(db, fixture, rules, PASSENGER_DROP)
    hero = fixture[3]
    battle.combat.entity_positions = {**battle.combat.entity_positions, hero.id: {'x': 9, 'y': 9, 'z': 20}}
    await place_second_passenger(db, fixture, SECOND_DROP)
    if split:
        battle.combat.grid_data = {**battle.combat.grid_data, '2_7': 'wall'}
        await db.commit()
    return battle, allies


@pytest.mark.parametrize('mode', ['automatic', 'exhausted', 'range', 'decline', 'counterspell'])
async def test_one_hostile_feather_fall_resolves_both_passengers_in_the_same_ordinary_step(
        client, db_session, authored_reaction_drop, mode):
    battle, (ally,) = await prepare_group(db_session, authored_reaction_drop, mode)
    targets = {battle.target_id: PASSENGER_DROP, SECOND: SECOND_DROP}
    opened = await request(client, battle, '/move', battle.guest, battle.move)
    await snapshot(db_session, battle)
    response = None
    observed = mode in {'decline', 'counterspell'}
    assert_paid_steps(battle, opened, pending=observed)
    if observed:
        assert opened['pending_counterspell'] and not opened.get('reaction_prompt')
        assert {identity: opened['entity_positions'][identity] for identity in targets} == targets
        assert battle.rolls == battle.original_rolls
        window, = windows(battle.session).values()
        assert (window.caster_id, window.reactor_id, window.stack[0].spell_level) == (ally, battle.observer.id, 2)
        assert set(window.cast_state['payment'].get('target_ids', [window.pending_snapshot['target_id']])) == set(targets)
        assert_ally(battle, ally, slots(0, 0), reacted=True)

        host_view = await request(client, battle, '', battle.host)
        guest_view = await request(client, battle, '', battle.guest)
        prompt = host_view['turn_states'][battle.observer.id]['pending_spell_reaction']
        assert prompt['pending_reaction_id'] == window.reaction_id and prompt['caster_id'] == ally
        assert not guest_view['turn_states'][battle.observer.id].get('pending_spell_reaction')
        counters = mode == 'counterspell'
        answer = choice(battle.observer, battle.combat, prompt, mode, **({'spell_slot_level': 3} if counters else {}))
        waiting = await snapshot(db_session, battle)
        await request(client, battle, '/reaction', battle.guest, answer, status=403)
        assert await request(client, battle, '/move', battle.guest, battle.move) == opened
        assert await snapshot(db_session, battle) == waiting
        response = await request(client, battle, '/reaction', battle.host, answer)
        assert response['reaction_effect']['outcome'] == ('countered' if counters else 'resolved')
        assert set(response['reaction_effect']['target_ids']) == set(targets)
        assert not response['pending_movement'] and not response.get('pending_counterspell')
        await snapshot(db_session, battle)
        assert battle.observer.spell_slots == {'3rd': int(not counters)}

    protected = set(targets) if mode in {'automatic', 'decline'} else {SECOND} if mode == 'range' else set()
    for identity, position in targets.items():
        safe = identity in protected
        passenger = enemy(battle, identity)
        assert (battle.combat.entity_positions[identity], passenger['hp_current']) == (
            ({**position, 'z': 20}, 100) if safe else ({**position, 'z': 0}, 93))
        assert is_falling_under_protection(battle.session, battle.combat, identity) is safe
        assert ('prone' in passenger['conditions']) is not safe
        assert ('grappled' in passenger['conditions']) is safe
        assert passenger['spell_slots'] == slots(0, 0)
    assert_ally(battle, ally, slots(0, 0), reacted=mode != 'exhausted')
    assert not windows(battle.session)
    assert battle.rolls[len(battle.original_rolls):] == ACTUAL_FALL_DICE * (2 - len(protected))

    settled = await snapshot(db_session, battle)
    terminal = await request(client, battle, '/move', battle.guest, battle.move)
    assert_paid_steps(battle, terminal, pending=False)
    dragged = {row['target_id']: row for row in terminal['grapple_drag']['targets']}
    assert set(dragged) == set(targets)
    for identity, row in dragged.items():
        assert row['steps'] == 1 and row['distance_ft'] == 5
        hazard = row['hazard_result']
        if identity in protected:
            assert hazard['protected'] and hazard.get('final_damage', 0) == 0
            assert (hazard['feather_fall']['caster_id'], set(hazard['feather_fall']['target_ids'])) == (ally, protected)
        else:
            assert hazard['final_damage'] == 7
    if response is not None:
        assert await request(client, battle, '/reaction', battle.host, answer) == response
    assert await request(client, battle, '/move', battle.guest, battle.move) == terminal
    assert await snapshot(db_session, battle) == settled


async def test_ordinary_move_keeps_the_first_protection_when_only_the_other_passenger_is_countered(
        client, db_session, authored_reaction_drop):
    battle, (eastern, western) = await prepare_group(db_session, authored_reaction_drop, 'counterspell', split=True)
    targets = {battle.target_id: PASSENGER_DROP, SECOND: SECOND_DROP}
    opened = await request(client, battle, '/move', battle.guest, battle.move)
    await snapshot(db_session, battle)
    assert_paid_steps(battle, opened, pending=True)
    first, = windows(battle.session).values()
    assert (first.caster_id, first.cast_state['payment']['target_ids']) == (eastern, [SECOND])
    assert {event['target_id'] for event in first.cast_state['fall_snapshot']['events']} == set(targets)
    first_view = await request(client, battle, '', battle.host)
    prompt = first_view['turn_states'][battle.observer.id]['pending_spell_reaction']
    allow = choice(battle.observer, battle.combat, prompt, 'decline')
    permitted = await request(client, battle, '/reaction', battle.host, allow)
    await snapshot(db_session, battle)
    assert permitted['reaction_effect']['outcome'] == 'resolved'
    assert permitted['reaction_effect']['target_ids'] == [SECOND]
    assert permitted['pending_counterspell']
    assert is_falling_under_protection(battle.session, battle.combat, SECOND)
    assert not is_falling_under_protection(battle.session, battle.combat, battle.target_id)
    assert battle.rolls == battle.original_rolls

    second, = windows(battle.session).values()
    assert second.reaction_id != first.reaction_id
    assert (second.caster_id, second.cast_state['fall_snapshot']['event']['target_id']) == (western, battle.target_id)
    followup = await request(client, battle, '/move', battle.guest, battle.move)
    assert_paid_steps(battle, followup, pending=True)
    assert {identity: followup['entity_positions'][identity] for identity in targets} == targets
    state = await snapshot(db_session, battle)
    assert await request(client, battle, '/reaction', battle.host, allow) == permitted
    assert await request(client, battle, '/move', battle.guest, battle.move) == followup
    assert await snapshot(db_session, battle) == state
    second_view = await request(client, battle, '', battle.host)
    prompt = second_view['turn_states'][battle.observer.id]['pending_spell_reaction']
    counter = choice(battle.observer, battle.combat, prompt, 'counterspell', spell_slot_level=3)
    resolution = await request(client, battle, '/reaction', battle.host, counter)
    assert resolution['reaction_effect']['outcome'] == 'countered'
    assert resolution['reaction_effect']['target_ids'] == [battle.target_id]
    assert not resolution['pending_movement']

    settled = await snapshot(db_session, battle)
    terminal = await request(client, battle, '/move', battle.guest, battle.move)
    assert_paid_steps(battle, terminal, pending=False)
    dragged = {row['target_id']: row['hazard_result'] for row in terminal['grapple_drag']['targets']}
    assert set(dragged) == set(targets)
    assert dragged[SECOND]['protected'] and dragged[SECOND]['feather_fall']['caster_id'] == eastern
    assert dragged[battle.target_id]['final_damage'] == 7
    assert dragged[battle.target_id]['feather_fall']['caster_id'] == western
    assert battle.combat.entity_positions[SECOND] == SECOND_DROP and enemy(battle, SECOND)['hp_current'] == 100
    assert battle.combat.entity_positions[battle.target_id] == {**PASSENGER_DROP, 'z': 0}
    assert enemy(battle, battle.target_id)['hp_current'] == 93
    for rescuer in (eastern, western):
        assert_ally(battle, rescuer, slots(0, 0), reacted=True)
    assert not windows(battle.session)
    assert battle.observer.spell_slots == {'3rd': 0}
    assert battle.rolls[len(battle.original_rolls):] == ACTUAL_FALL_DICE

    first_replayed = await request(client, battle, '/reaction', battle.host, allow)
    assert first_replayed['reaction_effect'] == permitted['reaction_effect']
    assert not first_replayed['pending_movement']
    assert await request(client, battle, '/reaction', battle.host, counter) == resolution
    assert await request(client, battle, '/move', battle.guest, battle.move) == terminal
    assert await snapshot(db_session, battle) == settled


async def test_two_hostile_passengers_share_protection_when_their_carrier_also_falls(
        client, db_session, authored_reaction_drop):
    battle, (ally,) = await prepare_group(db_session, authored_reaction_drop, 'automatic', layout='both')
    result = await request(client, battle, '/move', battle.guest, battle.move)
    settled = await snapshot(db_session, battle)
    assert not result['pending_movement'] and result['movement_stop']['reason'] == 'fall'
    assert result['movement_cost'] == result['movement_used'] == 2
    assert [(cell['x'], cell['y']) for cell in result['movement_path']] == [(4, 6)]
    assert result['entity_positions'][battle.carrier.id] == {**CARRIER_DROP, 'z': 0}
    assert battle.carrier.hp_current == 23
    assert not is_falling_under_protection(battle.session, battle.combat, battle.carrier.id)
    assert not get_turn_state(battle.combat, battle.carrier.id).get('reaction_used')
    assert battle.rolls[len(battle.original_rolls):] == ACTUAL_FALL_DICE

    targets = {battle.target_id: PASSENGER_DROP, SECOND: SECOND_DROP}
    dragged = {row['target_id']: row['hazard_result'] for row in result['grapple_drag']['targets']}
    assert set(dragged) == set(targets)
    for identity, point in targets.items():
        passenger = enemy(battle, identity)
        assert result['entity_positions'][identity] == point and passenger['hp_current'] == 100
        assert is_falling_under_protection(battle.session, battle.combat, identity)
        assert 'grappled' not in passenger['conditions']
        assert dragged[identity]['feather_fall']['caster_id'] == ally
        assert set(dragged[identity]['feather_fall']['target_ids']) == set(targets)
    assert_ally(battle, ally, slots(0, 0), reacted=True)
    assert not windows(battle.session)
    assert await request(client, battle, '/move', battle.guest, battle.move) == result
    assert await snapshot(db_session, battle) == settled
