"""Native enemy AI movement keeps ally Feather Fall on the original paid drop."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.combat_fall_move_service import is_falling_under_protection
from services.combat_turn_state_service import get_turn_state
from services.instant_counterspell_service import windows
from tests.integration.test_enemy_move_feather_fall_251 import LEDGE, assert_paid_move, enemy, hostile_ledge
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401
from tests.integration.test_reaction_move_simultaneous_feather_fall_245 import fall_choice
from tests.integration.test_voluntary_drag_feather_fall_247 import ACTUAL_FALL_DICE, native


pytestmark = [
    pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True),
]


def slots(first, second):
    return {'1st': first, '2nd': second}


async def allied_ledge(db, battle, monkeypatch, *rescuer_configs, self_cast=False, observer=False):
    _, session, combat, _, _, ward, passenger, *_ = battle
    url, mover_id, command, plan = await hostile_ledge(db, battle, monkeypatch,
        restriction=None if self_cast else 'exhausted', observer=observer)
    world, positions, states = deepcopy(session.game_state), dict(combat.entity_positions), dict(combat.turn_states)
    originals = {row['character_id']: row for row in combat.turn_order}
    allies, allied_order = [], []
    for index, config in enumerate(rescuer_configs):
        identity = str(uuid4())
        spells = config.get('spells', ['Feather Fall'])
        caster = {**enemy(session, mover_id), 'id': identity, 'name': f'Ledge ally {index + 1}',
            'known_spells': spells, 'prepared_spells': list(spells),
            'spell_slots': config.get('slots', slots(1, 1)),
            'equipment': {'gear': ['Small Feather']} if config.get('material', True) else {}}
        dx, dy = config.get('offset', (1 + index, 0))
        positions[identity] = {**LEDGE, 'x': LEDGE['x'] + dx, 'y': LEDGE['y'] + dy}
        states[identity] = {'reaction_used': config.get('spent', False)}
        allies.append(caster)
        allied_order.append({'character_id': identity, 'name': caster['name'],
            'initiative': 25 - index, 'is_enemy': True, 'is_player': False})

    world['enemies'].extend(reversed(allies))
    session.game_state, combat.entity_positions = world, positions
    # Advancing to the passenger preserves the rescuer's spent reaction and does not tick the world clock.
    other_rows = [row for identity, row in originals.items() if identity not in {mover_id, passenger.id, ward.id}]
    combat.turn_order = [*allied_order, *other_rows, originals[mover_id], originals[passenger.id], originals[ward.id]]
    combat.current_turn_index, combat.turn_states = len(allied_order) + len(other_rows), states
    command['expected_turn_token'] = turn_token(combat)
    await db.commit()
    return url, mover_id, command, plan, [actor['id'] for actor in allies]


def assert_ally(session, combat, ally_id, remaining, *, reacted):
    assert enemy(session, ally_id)['spell_slots'] == remaining
    assert enemy(session, ally_id)['hp_current'] == 100
    assert bool(get_turn_state(combat, ally_id).get('reaction_used')) is reacted
    assert combat.entity_positions[ally_id]['z'] == LEDGE['z']
    assert not is_falling_under_protection(session, combat, ally_id)


async def assert_fallen_mover(db, session, combat, mover_id, *, protected, self_cast=False, waiting=False):
    await db.refresh(session)
    await assert_paid_move(db, combat, mover_id, reaction_used=self_cast, pending=waiting)
    actor = enemy(session, mover_id)
    assert actor['spell_slots'] == slots(0, int(self_cast))
    safe = protected or waiting
    assert combat.entity_positions[mover_id] == {**LEDGE, 'z': 20 if safe else 0}
    assert actor['hp_current'] == (100 if safe else 93)
    assert ('prone' in actor.get('conditions', [])) is not safe
    assert is_falling_under_protection(session, combat, mover_id) is protected


def assert_stopped_move(result, mover_id, z):
    assert result['actor_id'] == mover_id
    assert result['movement_stop']['reason'] == 'fall'
    assert result['entity_positions'][mover_id] == {**LEDGE, 'z': z}
    assert not result.get('pending_movement') and not result.get('pending_counterspell')
    assert not result.get('reaction_prompt')


@pytest.mark.parametrize('offset,initial_slots,remaining_slots', [
    ((1, 0), slots(1, 1), slots(0, 1)), ((12, 0), slots(0, 1), slots(0, 0)),
], ids=['first-slot-at-five-feet', 'second-slot-at-sixty-feet'])
async def test_enemy_ally_protects_a_falling_ai_mover_without_a_player_counter(
        client, db_session, authored_reaction_drop, monkeypatch, offset, initial_slots, remaining_slots):
    _, session, combat, _, _, _, _, host, guest, queues, rolls = authored_reaction_drop
    url, mover, command, plan, (ally,) = await allied_ledge(db_session, authored_reaction_drop, monkeypatch,
        {'offset': offset, 'slots': initial_slots})
    prior_rolls = list(rolls)
    queues[6].extend(value for _, value in ACTUAL_FALL_DICE)

    result = await native(client, url, '/ai-turn', host, command)
    await assert_fallen_mover(db_session, session, combat, mover, protected=True)
    assert_stopped_move(result, mover, 20)
    assert_ally(session, combat, ally, remaining_slots, reacted=True)
    assert result['entity_positions'][ally] == combat.entity_positions[ally]
    assert await native(client, url, '/ai-turn', host, command) == result
    await native(client, url, '/ai-turn', guest, command, status=403)
    assert not windows(session) and rolls == prior_rolls and list(queues[6]) == [3, 4]
    plan.assert_awaited_once()


async def test_enemy_ai_mover_can_self_cast_before_its_earlier_ally(
        client, db_session, authored_reaction_drop, monkeypatch):
    _, session, combat, _, _, _, _, host, _, queues, rolls = authored_reaction_drop
    url, mover, command, plan, (ally,) = await allied_ledge(db_session, authored_reaction_drop, monkeypatch,
        {}, self_cast=True)
    prior_rolls = list(rolls)
    queues[6].extend(value for _, value in ACTUAL_FALL_DICE)

    result = await native(client, url, '/ai-turn', host, command)
    await assert_fallen_mover(db_session, session, combat, mover, protected=True, self_cast=True)
    assert_stopped_move(result, mover, 20)
    assert_ally(session, combat, ally, slots(1, 1), reacted=False)
    assert await native(client, url, '/ai-turn', host, command) == result
    assert rolls == prior_rolls and list(queues[6]) == [3, 4]
    plan.assert_awaited_once()


async def test_enemy_ai_fall_uses_first_eligible_ally_in_saved_initiative(
        client, db_session, authored_reaction_drop, monkeypatch):
    _, session, combat, _, _, _, _, host, _, queues, rolls = authored_reaction_drop
    url, mover, command, plan, (spent, first, later) = await allied_ledge(db_session, authored_reaction_drop,
        monkeypatch, {'spent': True, 'offset': (2, 0)}, {'slots': slots(0, 1), 'offset': (1, 0)}, {})
    prior_rolls = list(rolls)
    queues[6].extend(value for _, value in ACTUAL_FALL_DICE)

    result = await native(client, url, '/ai-turn', host, command)
    await assert_fallen_mover(db_session, session, combat, mover, protected=True)
    assert_stopped_move(result, mover, 20)
    assert_ally(session, combat, spent, slots(1, 1), reacted=True)
    assert_ally(session, combat, first, slots(0, 0), reacted=True)
    assert_ally(session, combat, later, slots(1, 1), reacted=False)
    assert await native(client, url, '/ai-turn', host, command) == result
    assert rolls == prior_rolls and list(queues[6]) == [3, 4]
    plan.assert_awaited_once()


@pytest.mark.parametrize('config', [
    {'slots': slots(0, 0)}, {'offset': (13, 0)}, {'spent': True}, {'material': False},
], ids=['empty-slots', 'sixty-five-feet', 'reaction-spent', 'missing-material'])
async def test_enemy_ai_fall_ignores_an_ineligible_ally(
        client, db_session, authored_reaction_drop, monkeypatch, config):
    _, session, combat, _, _, ward, _, host, guest, queues, rolls = authored_reaction_drop
    url, mover, command, plan, (ally,) = await allied_ledge(db_session, authored_reaction_drop,
        monkeypatch, config, observer=True)
    prior_rolls = list(rolls)
    queues[6].extend(value for _, value in ACTUAL_FALL_DICE)

    result = await native(client, url, '/ai-turn', host, command)
    await assert_fallen_mover(db_session, session, combat, mover, protected=False)
    assert_stopped_move(result, mover, 0)
    assert_ally(session, combat, ally, config.get('slots', slots(1, 1)), reacted=config.get('spent', False))
    assert not (await native(client, url, '', guest))['turn_states'].get(ward.id, {}).get('pending_spell_reaction')
    await db_session.refresh(ward)
    assert ward.spell_slots == {'3rd': 1} and not windows(session)
    assert await native(client, url, '/ai-turn', host, command) == result
    assert rolls == prior_rolls + ACTUAL_FALL_DICE and not queues[6]
    plan.assert_awaited_once()


@pytest.mark.parametrize('answer', ['decline', 'counterspell'])
async def test_enemy_ai_fall_counterspell_targets_distinct_caster_and_replays_the_paid_movement(
        client, db_session, authored_reaction_drop, monkeypatch, answer):
    _, session, combat, _, _, ward, _, host, guest, queues, rolls = authored_reaction_drop
    url, mover, command, plan, (ally,) = await allied_ledge(db_session, authored_reaction_drop, monkeypatch,
        {'slots': slots(0, 1)}, observer=True)
    prior_rolls = list(rolls)
    queues[6].extend(value for _, value in ACTUAL_FALL_DICE)
    countered = answer == 'counterspell'

    initial = await native(client, url, '/ai-turn', host, command)
    assert initial['actor_id'] == mover and initial['entity_positions'][mover] == LEDGE
    assert initial['pending_movement'] and initial['pending_counterspell'] and not initial.get('reaction_prompt')
    await assert_fallen_mover(db_session, session, combat, mover, protected=False, waiting=True)
    assert_ally(session, combat, ally, slots(0, 0), reacted=True)
    window, = windows(session).values()
    assert window.caster_id == ally and window.reactor_id == ward.id
    assert window.pending_snapshot == {'movement_owner_id': mover, 'target_id': mover}
    assert window.cast_state['payment']['target_ids'] == [mover]
    assert not (await native(client, url, '', host))['turn_states'].get(ward.id, {}).get('pending_spell_reaction')
    prompt = (await native(client, url, '', guest))['turn_states'][ward.id]['pending_spell_reaction']
    assert (prompt['caster_id'], prompt['spell_name'], prompt['spell_level']) == (ally, '羽落术', 2)
    assert prompt['options'][0]['target_id'] == ally and prompt['move_feather_fall_counterspell']
    selected = choice(ward, combat, prompt, answer, **({'spell_slot_level': 3} if countered else {}))
    await native(client, url, '/reaction', host, selected, status=403)
    await native(client, url, '/reaction', guest, {**selected, 'target_id': mover}, status=409)
    assert await native(client, url, '/ai-turn', host, command) == initial
    assert rolls == prior_rolls and list(queues[6]) == [3, 4]
    await db_session.refresh(ward)
    assert ward.spell_slots == {'3rd': 1}

    result = await native(client, url, '/reaction', guest, selected)
    effect = result['reaction_effect']
    assert result['actor_id'] == effect['caster_id'] == ally
    assert result['target_id'] == mover and effect['target_ids'] == [mover]
    assert effect['outcome'] == ('countered' if countered else 'resolved')
    assert not result.get('pending_counterspell') and not result.get('pending_movement')
    finished = await native(client, url, '/ai-turn', host, command)
    assert_stopped_move(finished, mover, 0 if countered else 20)
    assert await native(client, url, '/reaction', guest, selected) == result
    assert await native(client, url, '/ai-turn', host, command) == finished
    await assert_fallen_mover(db_session, session, combat, mover, protected=not countered)
    assert_ally(session, combat, ally, slots(0, 0), reacted=True)
    await db_session.refresh(ward)
    assert ward.spell_slots == {'3rd': int(not countered)} and not windows(session)
    assert rolls == prior_rolls + (ACTUAL_FALL_DICE if countered else [])
    assert list(queues[6]) == ([] if countered else [3, 4])
    plan.assert_awaited_once()


async def test_party_feather_fall_after_countering_the_enemy_ally_still_protects_the_original_ai_mover(
        client, db_session, authored_reaction_drop, monkeypatch):
    _, session, combat, hero, _, ward, _, host, guest, queues, rolls = authored_reaction_drop
    url, mover, command, plan, (ally,) = await allied_ledge(db_session, authored_reaction_drop,
        monkeypatch, {}, observer=True)
    hero.char_class, hero.level, hero.equipment = 'Wizard', 5, {'gear': ['Small Feather']}
    hero.known_spells = hero.prepared_spells = ['Feather Fall']
    hero.spell_slots = {'1st': 1}
    await db_session.commit()
    prior_rolls = list(rolls)
    queues[6].extend(value for _, value in ACTUAL_FALL_DICE)

    initial = await native(client, url, '/ai-turn', host, command)
    assert initial.get('pending_counterspell') and initial['entity_positions'][mover] == LEDGE
    prompt = (await native(client, url, '', guest))['turn_states'][ward.id]['pending_spell_reaction']
    assert prompt['caster_id'] == ally
    counter = choice(ward, combat, prompt, 'counterspell', spell_slot_level=3)
    countered = await native(client, url, '/reaction', guest, counter)
    assert countered['pending_movement'] and not countered.get('pending_counterspell')
    assert await native(client, url, '/reaction', guest, counter) == countered
    waiting = await native(client, url, '/ai-turn', host, command)
    assert waiting['pending_movement'] and waiting['entity_positions'][mover] == LEDGE
    assert rolls == prior_rolls

    fall = (await native(client, url, '', host))['turn_states'][hero.id]['pending_attack_reaction']
    assert fall['trigger'] == 'fall_damage' and fall['target_id'] == mover
    rescue = fall_choice(hero, combat, fall)
    result = await native(client, url, '/reaction', host, rescue)
    assert not result.get('pending_movement') and result['entity_positions'][mover] == LEDGE
    assert await native(client, url, '/reaction', host, rescue) == result
    completed_counter = await native(client, url, '/reaction', guest, counter)
    assert not completed_counter.get('pending_movement') and not completed_counter.get('pending_counterspell')
    assert await native(client, url, '/reaction', guest, counter) == completed_counter
    finished = await native(client, url, '/ai-turn', host, command)
    assert_stopped_move(finished, mover, 20)
    assert await native(client, url, '/ai-turn', host, command) == finished
    await assert_fallen_mover(db_session, session, combat, mover, protected=True)
    assert_ally(session, combat, ally, slots(0, 1), reacted=True)
    await db_session.refresh(hero)
    await db_session.refresh(ward)
    assert hero.spell_slots == {'1st': 0} and ward.spell_slots == {'3rd': 0}
    assert not windows(session) and rolls == prior_rolls and list(queues[6]) == [3, 4]
    plan.assert_awaited_once()
