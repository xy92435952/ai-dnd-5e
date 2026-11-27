"""Native ordinary Thunderwave keeps a hostile rescue on the paid push."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_fall_move_service import is_falling_under_protection
from services.combat_turn_state_service import get_turn_state
from tests.integration.test_enemy_thunderwave_feather_fall_256 import (
    FALL_DICE, FALL_ENTRY, WAVE_DICE, _assert_terminal_wave, _enemy, _original_wave, _prepare, _state,
)
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_thunderwave_feather_fall_174 import (
    assert_public_response, cast, persisted, replay_exact, rows_by_id, thunder_ledge, upload_env,
)
from tests.integration.test_thunderwave_sequential_falls_245 import (
    SECOND_EDGE, SECOND_ORIGIN, second_authored_drop,
)


pytestmark = [pytest.mark.integration, pytest.mark.parametrize('thunder_ledge', ['no_caster'], indirect=True)]


def slots(first, second):
    return {'1st': first, '2nd': second}


async def allied_ledge(db, battle, *configs, self_cast=False, observer=False):
    rolls_before = await _prepare(db, battle, slots(int(self_cast), 0), observer=observer)
    world = deepcopy(battle.session.game_state)
    combat = battle.combat
    positions = dict(combat.entity_positions)
    states = dict(combat.turn_states or {})
    order = list(combat.turn_order)
    source = _enemy(battle)
    allies = []
    for index, config in enumerate(configs):
        identity = str(uuid4())
        enemy = {**deepcopy(source), 'id': identity, 'name': f'Bridge ally {index + 1}',
            'spell_slots': slots(*config.get('slots', (1, 1))),
            'equipment': {'gear': ['Small Feather']} if config.get('material', True) else {}}
        dx, dy = config.get('offset', (0, 2 + index))
        point = {**FALL_ENTRY, 'x': FALL_ENTRY['x'] + dx, 'y': FALL_ENTRY['y'] + dy}
        assert point not in positions.values()
        positions[identity] = point
        states[identity] = {'reaction_used': config.get('spent', False)}
        order.append({'character_id': identity, 'name': enemy['name'], 'initiative': 0,
            'is_enemy': True, 'is_player': False})
        allies.append(enemy)
    # The world list deliberately disagrees with the saved initiative order.
    world['enemies'].extend(reversed(allies))
    battle.session.game_state = world
    combat.entity_positions, combat.turn_states, combat.turn_order = positions, states, order
    await db.commit()
    return rolls_before, [enemy['id'] for enemy in allies]


def assert_ally(battle, identity, remaining, *, reacted):
    ally = next(row for row in battle.session.game_state['enemies'] if row['id'] == identity)
    assert ally['spell_slots'] == remaining and ally['hp_current'] == 100
    assert bool(get_turn_state(battle.combat, identity).get('reaction_used')) is reacted
    assert battle.combat.entity_positions[identity]['z'] == 20
    assert not is_falling_under_protection(battle.session, battle.combat, identity)


def assert_feather_effect(effect, caster, target, *, level, outcome):
    assert effect['caster_id'] == caster
    assert effect['target_ids'] == [target]
    assert effect['slot_level_number'] == level and effect['reaction_spent']
    assert effect['outcome'] == outcome


def assert_protected_wave(battle, result, caster, *, level):
    _assert_terminal_wave(battle, result, falls=False)
    moved = rows_by_id(result)[battle.enemies['later-guard']]
    hazard, = moved['forced_movement']['hazards']
    assert hazard['trigger'] == 'fall_damage' and hazard['protected'] and hazard['final_damage'] == 0
    assert_feather_effect(hazard['feather_fall'], caster, moved['target_id'], level=level, outcome='resolved')


@pytest.mark.parametrize('offset,initial,remaining,level', [
    ((0, 2), (1, 1), (0, 1), 1), ((12, 0), (0, 1), (0, 0), 2),
], ids=['first-slot-at-ten-feet', 'second-slot-at-sixty-feet'])
async def test_enemy_ally_saves_thunderwave_target_without_player_counter(
        client, db_session, thunder_ledge, offset, initial, remaining, level):
    battle = thunder_ledge
    before, (ally,) = await allied_ledge(db_session, battle, {'offset': offset, 'slots': initial})
    path, payload, result = await cast(client, battle)
    settled = await persisted(db_session, battle)
    assert path == '/spell'
    _state(battle, hp=88, height=20, slots=slots(0, 0), reaction_spent=False, protected=True)
    assert_ally(battle, ally, slots(*remaining), reacted=True)
    assert_protected_wave(battle, result, ally, level=level)
    assert await replay_exact(client, battle, 'paid-wave-terminal', path, battle.host, payload) == result
    assert await persisted(db_session, battle) == settled
    assert sorted(battle.rolls[before:]) == sorted(WAVE_DICE)
    assert list(battle.queues[6]) == [3, 4]


@pytest.mark.parametrize('config', [
    {'slots': (0, 0)}, {'offset': (13, 0)}, {'spent': True}, {'material': False},
], ids=['no-slot', 'sixty-five-feet', 'spent-reaction', 'missing-material'])
async def test_ineligible_ally_leaves_native_thunderwave_fall_unchanged(
        client, db_session, thunder_ledge, config):
    battle = thunder_ledge
    before, (ally,) = await allied_ledge(db_session, battle, config, observer=True)
    path, payload, result = await cast(client, battle)
    settled = await persisted(db_session, battle)
    _state(battle, hp=81, height=0, slots=slots(0, 0), reaction_spent=False, protected=False)
    _assert_terminal_wave(battle, result, falls=True)
    assert_ally(battle, ally, slots(*config.get('slots', (1, 1))), reacted=config.get('spent', False))
    assert battle.rescuer.spell_slots == {'3rd': 1}
    assert await replay_exact(client, battle, 'unrescued-wave-terminal', path, battle.host, payload) == result
    assert await persisted(db_session, battle) == settled
    assert sorted(battle.rolls[before:]) == sorted(WAVE_DICE + FALL_DICE)
    assert not battle.queues[6]


async def test_thunderwave_target_self_casts_before_an_eligible_ally(client, db_session, thunder_ledge):
    battle = thunder_ledge
    before, (ally,) = await allied_ledge(db_session, battle, {}, self_cast=True)
    path, payload, result = await cast(client, battle)
    settled = await persisted(db_session, battle)
    target = battle.enemies['later-guard']
    _state(battle, hp=88, height=20, slots=slots(0, 0), reaction_spent=True, protected=True)
    assert_ally(battle, ally, slots(1, 1), reacted=False)
    assert_protected_wave(battle, result, target, level=1)
    assert await replay_exact(client, battle, 'self-rescue-wave', path, battle.host, payload) == result
    assert await persisted(db_session, battle) == settled
    assert sorted(battle.rolls[before:]) == sorted(WAVE_DICE)


async def test_thunderwave_fall_prefers_first_eligible_ally_in_saved_initiative(
        client, db_session, thunder_ledge):
    battle = thunder_ledge
    before, (unavailable, first, later) = await allied_ledge(db_session, battle, {'spent': True}, {}, {})
    path, payload, result = await cast(client, battle)
    settled = await persisted(db_session, battle)
    _state(battle, hp=88, height=20, slots=slots(0, 0), reaction_spent=False, protected=True)
    assert_protected_wave(battle, result, first, level=1)
    assert_ally(battle, unavailable, slots(1, 1), reacted=True)
    assert_ally(battle, first, slots(0, 1), reacted=True)
    assert_ally(battle, later, slots(1, 1), reacted=False)
    assert await replay_exact(client, battle, 'initiative-rescue-wave', path, battle.host, payload) == result
    assert await persisted(db_session, battle) == settled
    assert sorted(battle.rolls[before:]) == sorted(WAVE_DICE)


async def observer_prompt(client, battle, caster):
    host = await client.get(battle.url, headers=battle.host)
    guest = await client.get(battle.url, headers=battle.guest)
    assert host.status_code == guest.status_code == 200
    assert_public_response(host.json())
    assert_public_response(guest.json())
    assert not host.json()['turn_states'].get(battle.rescuer.id, {}).get('pending_spell_reaction')
    prompt = guest.json()['turn_states'][battle.rescuer.id]['pending_spell_reaction']
    assert prompt['trigger'] == 'spell_cast' and prompt['spell_name'] == '羽落术'
    assert prompt['caster_id'] == caster
    assert any(option['type'] == 'counterspell' and option['target_id'] == caster for option in prompt['options'])
    return prompt


@pytest.mark.parametrize('kind', ['decline', 'counterspell'])
async def test_thunderwave_counterspell_targets_ally_and_resumes_original_paid_push(
        client, db_session, thunder_ledge, kind):
    battle = thunder_ledge
    before, (ally,) = await allied_ledge(db_session, battle, {}, observer=True)
    path, payload, opening = await cast(client, battle)
    waiting = await persisted(db_session, battle)
    assert opening['pending_movement'] and opening['pending_counterspell'], opening
    target = battle.enemies['later-guard']
    moved = _original_wave(battle, opening)['forced_movement']
    assert moved['path'] == [FALL_ENTRY] and moved['to'] == FALL_ENTRY
    _state(battle, hp=88, height=20, slots=slots(0, 0), reaction_spent=False, protected=False)
    assert_ally(battle, ally, slots(0, 1), reacted=True)
    assert sorted(battle.rolls[before:]) == sorted(WAVE_DICE)
    prompt = await observer_prompt(client, battle, ally)
    countered = kind == 'counterspell'
    body = choice(battle.rescuer, battle.combat, prompt, kind, **({'spell_slot_level': 3} if countered else {}))
    denied = await client.post(battle.url + '/reaction', headers=battle.host, json=body)
    assert denied.status_code == 403, denied.text
    wrong = await client.post(battle.url + '/reaction', headers=battle.guest, json={**body, 'target_id': target})
    assert wrong.status_code == 409, wrong.text
    assert await replay_exact(client, battle, 'waiting-ally-wave', path, battle.host, payload) == opening
    assert await persisted(db_session, battle) == waiting

    reply = await client.post(battle.url + '/reaction', headers=battle.guest, json=body)
    assert reply.status_code == 200, reply.text
    decision = reply.json()
    assert_public_response(decision)
    settled = await persisted(db_session, battle)
    assert_feather_effect(decision['reaction_effect'], ally, target, level=1,
        outcome='countered' if countered else 'resolved')
    _state(battle, hp=81 if countered else 88, height=0 if countered else 20,
        slots=slots(0, 0), reaction_spent=False, protected=not countered)
    assert_ally(battle, ally, slots(0, 1), reacted=True)
    assert battle.rescuer.spell_slots == {'3rd': int(not countered)}
    assert bool(get_turn_state(battle.combat, battle.rescuer.id).get('reaction_used')) is countered
    terminal = await replay_exact(client, battle, 'completed-ally-wave', path, battle.host, payload)
    _assert_terminal_wave(battle, terminal, falls=countered)
    assert await replay_exact(client, battle, 'completed-ally-counter', '/reaction', battle.guest, body) == decision
    assert await persisted(db_session, battle) == settled
    assert sorted(battle.rolls[before:]) == sorted(WAVE_DICE + (FALL_DICE if countered else []))


async def test_two_thunderwave_drops_each_bind_a_different_enemy_ally(
        client, db_session, thunder_ledge):
    battle = thunder_ledge
    before, (first_ally, second_ally) = await allied_ledge(db_session, battle, {}, {}, observer=True)
    first, second = battle.enemies['sentry'], battle.enemies['later-guard']
    battle.combat.entity_positions = {**battle.combat.entity_positions, first: SECOND_ORIGIN.copy()}
    assert battle.combat.grid_data['_authored_fall_cells']['6_4']['fall_from_z_ft'] == 20
    battle.queues[20].clear()
    battle.queues[20].extend([3, 2])
    battle.queues[6].extend([1, 2])
    await db_session.commit()

    path, payload, opened = await cast(client, battle)
    assert opened['pending_movement'] and opened['pending_counterspell']
    await persisted(db_session, battle)
    assert [(row['target_id'], row['save']['d20'], row['damage']) for row in opened['target_results']] == [
        (first, 3, 12), (second, 2, 12)]
    assert battle.combat.entity_positions[first] == SECOND_EDGE
    assert battle.combat.entity_positions[second] == {'x': 4, 'y': 5, 'z': 20}
    assert [_enemy(battle, name)['hp_current'] for name in ('sentry', 'later-guard')] == [88, 88]
    assert_ally(battle, first_ally, slots(0, 1), reacted=True)
    assert_ally(battle, second_ally, slots(1, 1), reacted=False)

    window = await observer_prompt(client, battle, first_ally)
    decline = choice(battle.rescuer, battle.combat, window, 'decline')
    reply = await client.post(battle.url + '/reaction', headers=battle.guest, json=decline)
    assert reply.status_code == 200, reply.text
    resumed = reply.json()
    assert resumed['pending_movement'] and resumed['pending_counterspell']
    await persisted(db_session, battle)
    assert is_falling_under_protection(battle.session, battle.combat, first)
    assert not is_falling_under_protection(battle.session, battle.combat, second)
    assert_ally(battle, first_ally, slots(0, 1), reacted=True)
    assert_ally(battle, second_ally, slots(0, 1), reacted=True)
    assert battle.rescuer.spell_slots == {'3rd': 1}
    second_window = await observer_prompt(client, battle, second_ally)
    assert second_window['pending_reaction_id'] != window['pending_reaction_id']
    assert (await replay_exact(client, battle, 'waiting-second-wave-fall', path, battle.host, payload))['pending_movement']

    counter = choice(battle.rescuer, battle.combat, second_window, 'counterspell', spell_slot_level=3)
    reply = await client.post(battle.url + '/reaction', headers=battle.guest, json=counter)
    assert reply.status_code == 200, reply.text
    decision = reply.json()
    settled = await persisted(db_session, battle)
    assert_feather_effect(decision['reaction_effect'], second_ally, second, level=1, outcome='countered')
    wave = await replay_exact(client, battle, 'terminal-two-ally-falls', path, battle.host, payload)
    assert not wave['pending_movement'] and not wave['pending_counterspell']
    rows = rows_by_id(wave)
    assert rows[first]['forced_movement']['path'] == [SECOND_EDGE]
    assert rows[second]['forced_movement']['path'] == [FALL_ENTRY]
    assert battle.combat.entity_positions[first] == SECOND_EDGE
    assert battle.combat.entity_positions[second] == {**FALL_ENTRY, 'z': 0}
    assert [_enemy(battle, name)['hp_current'] for name in ('sentry', 'later-guard')] == [88, 81]
    assert battle.hero.spell_slots == {'1st': 2} and battle.rescuer.spell_slots == {'3rd': 0}
    assert sorted(battle.rolls[before:]) == sorted([(20, 3), (20, 2), (8, 5), (8, 7), *FALL_DICE])
    assert list(battle.queues[6]) == [1, 2]
    assert not (await replay_exact(client, battle, 'first-ally-decline', '/reaction', battle.guest, decline))['pending_movement']
    assert await replay_exact(client, battle, 'second-ally-counter', '/reaction', battle.guest, counter) == decision
    assert await persisted(db_session, battle) == settled
