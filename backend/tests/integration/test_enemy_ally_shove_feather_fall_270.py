"""Native ordinary Shove keeps enemy ally Feather Fall on the paid contest."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_fall_move_service import is_falling_under_protection
from services.combat_turn_state_service import get_turn_state
from services.instant_counterspell_service import windows
from tests.integration.test_enemy_shove_feather_fall_252 import (
    LEDGE, SHOVE, _assert_shove, _command, _enemy, _prepare, _same_contest,
)
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_pushing_feather_fall_171 import persisted
from tests.integration.test_shove_feather_fall_172 import authored_shove_drop, upload_env  # noqa: F401
from tests.integration.test_voluntary_drag_feather_fall_247 import ACTUAL_FALL_DICE, native


pytestmark = [pytest.mark.integration, pytest.mark.parametrize('authored_shove_drop', ['no_caster'], indirect=True)]


def slots(first, second):
    return {'1st': first, '2nd': second}


async def prepare_rescuers(db, battle, *configs, self_cast=False, counter=False):
    target_id, _ = await _prepare(db, battle, limit=None if self_cast else 'exhausted', counter=counter)
    _, session, combat, _, _, _, _, _, _, _, _ = battle
    world = deepcopy(session.game_state)
    positions, states = dict(combat.entity_positions), dict(combat.turn_states)
    order = list(combat.turn_order)
    actors = []
    for index, config in enumerate(configs):
        identity = str(uuid4())
        actor = {**deepcopy(world['enemies'][0]), 'id': identity, 'name': f'Ledge rescuer {index + 1}',
            'spell_slots': slots(*config.get('slots', (1, 1))),
            'equipment': {'gear': ['Small Feather']} if config.get('material', True) else {}}
        actor.pop('tactical_role', None)
        dx, dy = config.get('offset', (1 if index % 2 == 0 else -1, index // 2))
        point = {**LEDGE, 'x': LEDGE['x'] + dx, 'y': LEDGE['y'] + dy}
        assert 0 <= point['x'] < int(combat.grid_data.get('width') or 20)
        positions[identity] = point
        states[identity] = {'reaction_used': config.get('spent', False)}
        order.append({'character_id': identity, 'name': actor['name'], 'initiative': 0,
            'is_enemy': True, 'is_player': False})
        actors.append(actor)
    world['enemies'].extend(reversed(actors))
    session.game_state, combat.entity_positions = world, positions
    combat.turn_order, combat.turn_states = order, states
    await db.commit()
    return target_id, [actor['id'] for actor in actors]


def assert_rescuer(session, combat, identity, *, expected_slots, reacted):
    assert _enemy(session, identity)['spell_slots'] == slots(*expected_slots)
    assert bool(get_turn_state(combat, identity).get('reaction_used')) is reacted
    assert combat.entity_positions[identity]['z'] == LEDGE['z']
    assert not is_falling_under_protection(session, combat, identity)


def assert_cast(result, caster_id, target_id, outcome):
    effect = result['reaction_effect']
    assert effect['caster_id'] == caster_id and effect['target_ids'] == [target_id]
    assert effect['outcome'] == outcome
    assert result['target_id'] == target_id


@pytest.mark.parametrize('seed_slots,paid_slots,offset', [
    ((1, 1), (0, 1), (1, 0)), ((0, 1), (0, 0), (12, 0)),
], ids=['first-slot-at-five-feet', 'second-slot-at-sixty-feet'])
async def test_normal_shove_allows_an_enemy_ally_to_protect_the_falling_target(
        client, db_session, authored_shove_drop, seed_slots, paid_slots, offset):
    battle = authored_shove_drop
    _, session, combat, hero, ward, host, guest, queues, rolls, contest, _ = battle
    target_id, (caster_id,) = await prepare_rescuers(db_session, battle, {'slots': seed_slots, 'offset': offset})
    url, command = f'/game/combat/{session.id}', _command(combat, target_id)
    original_dice = list(rolls) + [(20, value) for value in contest]
    result = await native(client, url, SHOVE, host, command)
    terminal = await _assert_shove(db_session, battle, target_id, protected=True, slots=slots(0, 0), reaction_used=False)
    assert_cast(result, caster_id, target_id, 'resolved')
    assert result['reaction_effect']['slot_level_number'] == (1 if seed_slots[0] else 2)
    assert result['target_state']['position'] == result['entity_positions'][target_id] == LEDGE
    assert_rescuer(session, combat, caster_id, expected_slots=paid_slots, reacted=True)
    assert await native(client, url, SHOVE, host, command) == result
    await native(client, url, SHOVE, guest, command, status=403)
    assert await persisted(db_session, session, combat, hero, ward) == terminal
    assert rolls == original_dice and list(queues[6]) == [3, 4]


async def test_normal_shove_feather_fall_prefers_the_falling_enemy_when_it_can_cast(
        client, db_session, authored_shove_drop):
    battle = authored_shove_drop
    _, session, combat, hero, ward, host, _, queues, rolls, contest, _ = battle
    target_id, (caster_id,) = await prepare_rescuers(db_session, battle, {}, self_cast=True)
    url, command = f'/game/combat/{session.id}', _command(combat, target_id)
    original_dice = list(rolls) + [(20, value) for value in contest]
    result = await native(client, url, SHOVE, host, command)
    terminal = await _assert_shove(db_session, battle, target_id, protected=True, slots=slots(0, 1), reaction_used=True)
    assert_cast(result, target_id, target_id, 'resolved')
    assert_rescuer(session, combat, caster_id, expected_slots=(1, 1), reacted=False)
    assert await native(client, url, SHOVE, host, command) == result
    assert await persisted(db_session, session, combat, hero, ward) == terminal
    assert rolls == original_dice and list(queues[6]) == [3, 4]


async def test_normal_shove_enemy_allies_follow_saved_initiative_after_a_spent_reaction(
        client, db_session, authored_shove_drop):
    battle = authored_shove_drop
    _, session, combat, _, _, host, _, queues, rolls, contest, _ = battle
    target_id, (spent, first, later) = await prepare_rescuers(
        db_session, battle, {'spent': True}, {'slots': (0, 1)}, {})
    url, command = f'/game/combat/{session.id}', _command(combat, target_id)
    original_dice = list(rolls) + [(20, value) for value in contest]
    result = await native(client, url, SHOVE, host, command)
    await _assert_shove(db_session, battle, target_id, protected=True, slots=slots(0, 0), reaction_used=False)
    assert_cast(result, first, target_id, 'resolved')
    assert_rescuer(session, combat, spent, expected_slots=(1, 1), reacted=True)
    assert_rescuer(session, combat, first, expected_slots=(0, 0), reacted=True)
    assert_rescuer(session, combat, later, expected_slots=(1, 1), reacted=False)
    assert await native(client, url, SHOVE, host, command) == result
    assert rolls == original_dice and list(queues[6]) == [3, 4]


@pytest.mark.parametrize('config', [
    {'slots': (0, 0)}, {'offset': (13, 0)}, {'spent': True}, {'material': False},
], ids=['no-slot', 'sixty-five-feet', 'reaction-spent', 'missing-material'])
async def test_normal_shove_ignores_ineligible_enemy_allies_without_charging_or_offering_counterspell(
        client, db_session, authored_shove_drop, config):
    battle = authored_shove_drop
    _, session, combat, hero, ward, host, _, queues, rolls, contest, _ = battle
    target_id, (caster_id,) = await prepare_rescuers(db_session, battle, config, counter=True)
    url, command = f'/game/combat/{session.id}', _command(combat, target_id)
    original_dice = list(rolls) + [(20, value) for value in contest]
    result = await native(client, url, SHOVE, host, command)
    terminal = await _assert_shove(db_session, battle, target_id, protected=False, slots=slots(0, 0), reaction_used=False)
    assert not result.get('pending_counterspell') and not result.get('reaction_prompt') and not windows(session)
    assert_rescuer(session, combat, caster_id, expected_slots=config.get('slots', (1, 1)),
        reacted=config.get('spent', False))
    assert ward.spell_slots == {'3rd': 1}
    assert not get_turn_state(combat, ward.id).get('reaction_used')
    assert await native(client, url, SHOVE, host, command) == result
    assert await persisted(db_session, session, combat, hero, ward) == terminal
    assert rolls == original_dice + ACTUAL_FALL_DICE and not queues[6]


@pytest.mark.parametrize('answer', ['decline', 'counterspell'])
async def test_normal_shove_counterspell_targets_the_enemy_ally_and_replays_both_receipts(
        client, db_session, authored_shove_drop, answer):
    battle = authored_shove_drop
    _, session, combat, hero, ward, host, guest, queues, rolls, contest, _ = battle
    target_id, (caster_id,) = await prepare_rescuers(db_session, battle, {'slots': (0, 1)}, counter=True)
    url, command = f'/game/combat/{session.id}', _command(combat, target_id)
    original_dice = list(rolls) + [(20, value) for value in contest]
    initial = await native(client, url, SHOVE, host, command)
    assert initial['pending_movement'] and initial['pending_damage'] and initial['pending_counterspell']
    assert initial['target_id'] == target_id and initial['entity_positions'][target_id] == LEDGE
    assert not initial.get('reaction_prompt')
    opening = await _assert_shove(db_session, battle, target_id, protected=True, slots=slots(0, 0),
        reaction_used=False, pending=True)
    assert_rescuer(session, combat, caster_id, expected_slots=(0, 0), reacted=True)
    assert ward.spell_slots == {'3rd': 1} and rolls == original_dice
    window, = windows(session).values()
    assert (window.caster_id, window.pending_snapshot['target_id'], window.reactor_id) == (caster_id, target_id, ward.id)
    assert window.cast_state['payment']['caster_id'] == caster_id
    assert window.cast_state['payment']['target_ids'] == [target_id]
    assert not (await native(client, url, '', host))['turn_states'].get(ward.id, {}).get('pending_spell_reaction')
    prompt = (await native(client, url, '', guest))['turn_states'][ward.id]['pending_spell_reaction']
    assert (prompt['caster_id'], prompt['spell_name'], prompt['spell_level']) == (caster_id, '羽落术', 2)
    assert prompt['options'][0]['target_id'] == caster_id and prompt['shove_feather_fall_counterspell']
    countered = answer == 'counterspell'
    selected = choice(ward, combat, prompt, answer, **({'spell_slot_level': 3} if countered else {}))
    await native(client, url, '/reaction', host, selected, status=403)
    await native(client, url, '/reaction', guest, {**selected, 'target_id': target_id}, status=409)
    await native(client, url, SHOVE, host, {**command, 'request_id': str(uuid4())}, status=409)
    assert await native(client, url, SHOVE, host, command) == initial
    assert await persisted(db_session, session, combat, hero, ward) == opening and rolls == original_dice

    decided = await native(client, url, '/reaction', guest, selected)
    final = await native(client, url, SHOVE, host, command)
    outcome = 'countered' if countered else 'resolved'
    assert_cast(decided, caster_id, target_id, outcome)
    assert_cast(final, caster_id, target_id, outcome)
    assert decided['actor_id'] == caster_id and final['actor_id'] == hero.id
    _same_contest(initial, final)
    terminal = await _assert_shove(db_session, battle, target_id, protected=not countered, slots=slots(0, 0),
        reaction_used=False)
    assert_rescuer(session, combat, caster_id, expected_slots=(0, 0), reacted=True)
    assert ward.spell_slots == {'3rd': int(not countered)}
    for result in (final, decided):
        assert not result.get('pending_movement') and not result.get('pending_counterspell')
        assert not result.get('pending_damage') and not result.get('reaction_prompt')
    assert await native(client, url, '/reaction', guest, selected) == decided
    assert await native(client, url, SHOVE, host, command) == final
    assert await persisted(db_session, session, combat, hero, ward) == terminal
    assert rolls == original_dice + (ACTUAL_FALL_DICE if countered else [])
    assert list(queues[6]) == ([] if countered else [3, 4])
