"""Verify self-cast Feather Fall inside a paid Thunderwave displacement."""
from copy import deepcopy

import pytest

from services.combat_fall_move_service import is_falling_under_protection
from services.combat_turn_state_service import get_turn_state
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_thunderwave_feather_fall_174 import (
    assert_public_response, cast, persisted, replay_exact, rows_by_id, thunder_ledge, upload_env,
)
from tests.integration.test_thunderwave_sequential_falls_245 import (
    SECOND_EDGE, SECOND_ORIGIN, second_authored_drop,
)


pytestmark = [pytest.mark.integration, pytest.mark.parametrize('thunder_ledge', ['no_caster'], indirect=True)]
FALL_ENTRY = {'x': 5, 'y': 5, 'z': 20}
WAVE_DICE = [(20, 19), (20, 2), (8, 5), (8, 7)]
FALL_DICE = [(6, 3), (6, 4)]


def _enemy(battle, name='later-guard'):
    return next(row for row in battle.session.game_state['enemies'] if row['id'] == battle.enemies[name])


async def _prepare(db, battle, slots, *, observer=False):
    world = deepcopy(battle.session.game_state)
    enemy = next(row for row in world['enemies'] if row['id'] == battle.enemies['later-guard'])
    enemy.update(char_class='Wizard', level=5, known_spells=['Feather Fall'], prepared_spells=['Feather Fall'],
        spell_slots=slots.copy(), equipment={'gear': ['Small Feather']})
    battle.session.game_state = world
    battle.combat.entity_positions = {**battle.combat.entity_positions,
        battle.victim.id: {'x': 2, 'y': 4, 'z': 20}, enemy['id']: {'x': 4, 'y': 5, 'z': 20}}
    if observer:
        # The guest can see the ledge but is outside Counterspell range of the wave's caster.
        battle.combat.entity_positions[battle.rescuer.id] = {'x': 16, 'y': 5, 'z': 20}
        battle.rescuer.level = 5
        battle.rescuer.known_spells = battle.rescuer.prepared_spells = ['Counterspell']
        battle.rescuer.spell_slots = {'3rd': 1}
    battle.queues[20].clear()
    battle.queues[20].extend([19, 2])
    await db.commit()
    return len(battle.rolls)


def _original_wave(battle, result):
    rows = rows_by_id(result)
    sentry, caster = battle.enemies['sentry'], battle.enemies['later-guard']
    assert list(rows) == [sentry, caster]
    assert [(row['save']['ability'], row['save']['d20'], row['save']['success'], row['damage'])
        for row in rows.values()] == [('con', 19, True, 6), ('con', 2, False, 12)]
    return rows[caster]


def _state(battle, *, hp, height, slots, reaction_spent, protected):
    identity = battle.enemies['later-guard']
    assert _enemy(battle)['hp_current'] == hp
    assert _enemy(battle)['spell_slots'] == slots
    assert battle.combat.entity_positions[identity] == {**FALL_ENTRY, 'z': height}
    assert ('prone' in (_enemy(battle).get('conditions') or [])) == (height == 0)
    assert bool(get_turn_state(battle.combat, identity).get('reaction_used')) is reaction_spent
    assert is_falling_under_protection(battle.session, battle.combat, identity) is protected
    assert battle.hero.spell_slots == {'1st': 2} and get_turn_state(battle.combat, battle.hero.id)['action_used']
    assert _enemy(battle, 'sentry')['hp_current'] == 94
    assert battle.combat.entity_positions[battle.enemies['sentry']] == {'x': 4, 'y': 6, 'z': 20}
    assert battle.victim.hp_current == 30 and _enemy(battle, 'below-guard')['hp_current'] == 100


def _assert_terminal_wave(battle, result, *, falls):
    assert not result['pending_movement'] and not result.get('pending_counterspell')
    movement = _original_wave(battle, result)['forced_movement']
    assert movement['path'] == [FALL_ENTRY]
    assert movement['distance_ft'] == 5 and movement['requested_distance_ft'] == 10
    assert movement['to'] == {**FALL_ENTRY, 'z': 0 if falls else 20}
    if falls:
        hazard, = movement['hazards']
        assert hazard['trigger'] == 'fall_damage' and hazard['rolled_damage'] == 7


@pytest.mark.parametrize('first,second', [(0, 0), (1, 1), (0, 1)],
    ids=['empty-control', 'lowest-first-level', 'second-level-fallback'])
async def test_enemy_thunderwave_fall_uses_only_lowest_legal_slot(client, db_session, thunder_ledge, first, second):
    battle = thunder_ledge
    slots = {'1st': first, '2nd': second}
    before = await _prepare(db_session, battle, slots)
    path, command, result = await cast(client, battle)
    settled = await persisted(db_session, battle)
    pays = bool(first or second)
    if pays:
        slots['1st' if first else '2nd'] -= 1
    _state(battle, hp=88 if pays else 81, height=20 if pays else 0, slots=slots,
        reaction_spent=pays, protected=pays)
    _assert_terminal_wave(battle, result, falls=not pays)
    assert path == '/spell'
    assert await replay_exact(client, battle, 'terminal-wave', path, battle.host, command) == result
    assert await persisted(db_session, battle) == settled
    assert sorted(battle.rolls[before:]) == sorted(WAVE_DICE + ([] if pays else FALL_DICE))
    assert list(battle.queues[6]) == ([3, 4] if pays else [])


@pytest.mark.parametrize('kind', ['decline', 'counterspell'])
async def test_enemy_thunderwave_fall_counter_preserves_paid_wave_and_fall(client, db_session, thunder_ledge, kind):
    battle = thunder_ledge
    before = await _prepare(db_session, battle, {'1st': 1, '2nd': 1}, observer=True)
    path, command, opening = await cast(client, battle)
    waiting = await persisted(db_session, battle)
    assert path == '/spell'
    assert opening['pending_movement'] and opening.get('pending_counterspell'), opening
    movement = _original_wave(battle, opening)['forced_movement']
    assert movement['path'] == [FALL_ENTRY] and movement['to'] == movement['path'][-1]
    _state(battle, hp=88, height=20, slots={'1st': 0, '2nd': 1}, reaction_spent=True, protected=False)
    assert sorted(battle.rolls[before:]) == sorted(WAVE_DICE)
    assert battle.rescuer.spell_slots == {'3rd': 1}

    host = await client.get(battle.url, headers=battle.host)
    guest = await client.get(battle.url, headers=battle.guest)
    assert host.status_code == guest.status_code == 200
    for response in (host, guest):
        assert_public_response(response.json())
    assert not host.json()['turn_states'][battle.rescuer.id].get('pending_spell_reaction')
    prompt = guest.json()['turn_states'][battle.rescuer.id]['pending_spell_reaction']
    assert prompt['trigger'] == 'spell_cast' and prompt['spell_name'] == '羽落术'
    assert prompt['caster_id'] == battle.enemies['later-guard']
    assert any(item['type'] == 'counterspell' and item['target_id'] == prompt['caster_id']
        for item in prompt['options'])

    countered = kind == 'counterspell'
    counter = choice(battle.rescuer, battle.combat, prompt, kind, **({'spell_slot_level': 3} if countered else {}))
    denied = await client.post(battle.url + '/reaction', headers=battle.host, json=counter)
    assert denied.status_code == 403, denied.text
    wrong_target = await client.post(battle.url + '/reaction', headers=battle.guest,
        json={**counter, 'target_id': battle.enemies['sentry']})
    assert wrong_target.status_code == 409, wrong_target.text
    assert await replay_exact(client, battle, 'waiting-wave', path, battle.host, command) == opening
    assert await persisted(db_session, battle) == waiting

    reply = await client.post(battle.url + '/reaction', headers=battle.guest, json=counter)
    assert reply.status_code == 200, reply.text
    decision = reply.json()
    assert_public_response(decision)
    assert not decision['pending_movement'] and not decision.get('pending_counterspell')
    settled = await persisted(db_session, battle)
    _state(battle, hp=81 if countered else 88, height=0 if countered else 20, slots={'1st': 0, '2nd': 1},
        reaction_spent=True, protected=not countered)
    assert battle.rescuer.spell_slots == {'3rd': int(not countered)}
    assert bool(get_turn_state(battle.combat, battle.rescuer.id).get('reaction_used')) is countered
    assert await replay_exact(client, battle, 'exact-counter', '/reaction', battle.guest, counter) == decision
    terminal = await replay_exact(client, battle, 'terminal-wave', path, battle.host, command)
    _assert_terminal_wave(battle, terminal, falls=countered)
    assert await persisted(db_session, battle) == settled
    assert sorted(battle.rolls[before:]) == sorted(WAVE_DICE + (FALL_DICE if countered else []))


async def test_paid_thunderwave_opens_separate_enemy_falls_in_saved_order(client, db_session, thunder_ledge):
    battle = thunder_ledge
    before = await _prepare(db_session, battle, {'1st': 1}, observer=True)
    world = deepcopy(battle.session.game_state)
    first, second = battle.enemies['sentry'], battle.enemies['later-guard']
    sentry = next(row for row in world['enemies'] if row['id'] == first)
    sentry.update(char_class='Wizard', level=5, known_spells=['Feather Fall'], prepared_spells=['Feather Fall'],
        spell_slots={'1st': 1}, equipment={'gear': ['Small Feather']})
    battle.session.game_state = world
    battle.combat.entity_positions = {**battle.combat.entity_positions, first: SECOND_ORIGIN.copy()}
    assert battle.combat.grid_data['_authored_fall_cells']['6_4']['fall_from_z_ft'] == 20
    battle.queues[20].clear()
    battle.queues[20].extend([3, 2])
    battle.queues[6].extend([1, 2])
    await db_session.commit()

    path, command, opened = await cast(client, battle)
    assert opened['pending_movement'] and opened.get('pending_counterspell')
    await persisted(db_session, battle)
    assert [row['target_id'] for row in opened['target_results']] == [first, second]
    assert [(row['save']['d20'], row['damage']) for row in opened['target_results']] == [(3, 12), (2, 12)]
    assert battle.combat.entity_positions[first] == SECOND_EDGE
    assert battle.combat.entity_positions[second] == {'x': 4, 'y': 5, 'z': 20}
    assert [_enemy(battle, target)['hp_current'] for target in ('sentry', 'later-guard')] == [88, 88]
    assert [_enemy(battle, target)['spell_slots']['1st'] for target in ('sentry', 'later-guard')] == [0, 1]

    guest = await client.get(battle.url, headers=battle.guest)
    assert guest.status_code == 200, guest.text
    first_window = guest.json()['turn_states'][battle.rescuer.id]['pending_spell_reaction']
    assert first_window['caster_id'] == first
    decline = choice(battle.rescuer, battle.combat, first_window, 'decline')
    response = await client.post(battle.url + '/reaction', headers=battle.guest, json=decline)
    assert response.status_code == 200, response.text
    resumed = response.json()
    assert resumed['pending_movement'] and resumed['pending_counterspell']
    await persisted(db_session, battle)
    assert battle.combat.entity_positions[second] == FALL_ENTRY
    assert [_enemy(battle, target)['spell_slots']['1st'] for target in ('sentry', 'later-guard')] == [0, 0]
    assert battle.rescuer.spell_slots == {'3rd': 1}
    assert is_falling_under_protection(battle.session, battle.combat, first)
    assert not is_falling_under_protection(battle.session, battle.combat, second)
    waiting = await replay_exact(client, battle, 'second-window-wave', path, battle.host, command)
    assert waiting['pending_movement'] and waiting['pending_counterspell']
    second_window = resumed['reaction_prompt']
    assert second_window['caster_id'] == second
    assert second_window['pending_reaction_id'] != first_window['pending_reaction_id']
    counter = choice(battle.rescuer, battle.combat, second_window, 'counterspell', spell_slot_level=3)
    response = await client.post(battle.url + '/reaction', headers=battle.guest, json=counter)
    assert response.status_code == 200, response.text
    terminal = await persisted(db_session, battle)
    assert response.json() == await replay_exact(client, battle, 'exact-second-counter', '/reaction', battle.guest, counter)
    assert not (await replay_exact(client, battle, 'exact-first-decline', '/reaction', battle.guest, decline))['pending_movement']
    waveform = await replay_exact(client, battle, 'both-falls-settled-wave', path, battle.host, command)
    assert not waveform['pending_movement'] and not waveform['pending_counterspell']
    rows = rows_by_id(waveform)
    assert rows[first]['forced_movement']['path'] == [SECOND_EDGE]
    assert rows[second]['forced_movement']['path'] == [FALL_ENTRY]
    assert battle.combat.entity_positions[first] == SECOND_EDGE
    assert battle.combat.entity_positions[second] == {**FALL_ENTRY, 'z': 0}
    assert [_enemy(battle, target)['hp_current'] for target in ('sentry', 'later-guard')] == [88, 81]
    assert battle.rescuer.spell_slots == {'3rd': 0} and battle.hero.spell_slots == {'1st': 2}
    assert sorted(battle.rolls[before:]) == sorted([(20, 3), (20, 2), (8, 5), (8, 7), *FALL_DICE])
    assert list(battle.queues[6]) == [1, 2]
    assert await persisted(db_session, battle) == terminal
