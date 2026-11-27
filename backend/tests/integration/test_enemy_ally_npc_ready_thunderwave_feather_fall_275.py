"""Native NPC Ready Thunderwave keeps the original move through an allied rescue."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_fall_move_service import is_falling_under_protection
from services.feather_fall_motion_service import _ledger
from services.gameplay_domain import read_gameplay_state
from services.long_casting_clock_service import leave_combat_clock
from tests.integration.test_enemy_ally_thunderwave_feather_fall_272 import (
    assert_ally, assert_feather_effect, observer_prompt, slots,
)
from tests.integration.test_enemy_npc_ready_thunderwave_feather_fall_259 import (
    FALL_DICE, FIRST_EDGE, MOVE_ENTRY, SECOND_EDGE, SECOND_ORIGIN, WAVE_DICE,
    _assert_fallen, _assert_push, _give_feather_fall, _pull_apart_resources,
    _request, _stage_ready_wave, _trigger_move, _wave_results,
)
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_thunderwave_feather_fall_174 import (
    persisted, replay_exact, thunder_ledge, upload_env,  # noqa: F401
)
from tests.integration.test_thunderwave_sequential_falls_245 import second_authored_drop  # noqa: F401


pytestmark = [pytest.mark.integration, pytest.mark.parametrize('thunder_ledge', ['no_caster'], indirect=True)]


async def _stage_allied_rescue(db, battle, *configs, self_cast=False, observer=False,
        second_foe=False, prepared_caster_can_cast=False):
    before = await _stage_ready_wave(db, battle, slots(int(self_cast), 0),
        observer=observer, second_foe=second_foe)
    world = deepcopy(battle.session.game_state)
    combat = battle.combat
    positions = dict(combat.entity_positions)
    states = dict(combat.turn_states or {})
    initiative = list(combat.turn_order)
    by_id = {row['id']: row for row in world['enemies']}
    source = by_id[battle.enemies['later-guard']]
    if second_foe:
        by_id[battle.enemies['below-guard']]['spell_slots'] = slots(0, 0)
    if prepared_caster_can_cast:
        caster = by_id[battle.enemies['sentry']]
        caster.update(char_class='Wizard', known_spells=['雷鸣波', 'Feather Fall'],
            prepared_spells=['雷鸣波', 'Feather Fall'], equipment={'gear': ['Small Feather']})
    allies = []
    for index, config in enumerate(configs):
        name, identity = f'Bridge NPC ally {index + 1}', str(uuid4())
        enemy = {**deepcopy(source), 'id': identity, 'name': name}
        _give_feather_fall(enemy, slots(*config.get('slots', (1, 1))))
        if not config.get('material', True):
            enemy['equipment'] = {}
        dx, dy = config.get('offset', (0, 2 + index))
        point = {**FIRST_EDGE, 'x': FIRST_EDGE['x'] + dx, 'y': FIRST_EDGE['y'] + dy}
        assert point not in positions.values()
        positions[identity] = point
        states[identity] = {'reaction_used': config.get('spent', False)}
        initiative.append({'character_id': identity, 'name': name, 'initiative': 0,
            'is_enemy': True, 'is_player': False})
        allies.append(enemy)
    world['enemies'].extend(reversed(allies))
    battle.session.game_state = world
    combat.entity_positions, combat.turn_states, combat.turn_order = positions, states, initiative
    await db.commit()
    return before, [enemy['id'] for enemy in allies]


def _assert_protection(battle, caster, target, *, level):
    cast, = _ledger(battle.session)['casts'].values()
    paid = cast['combat_spell_result']
    assert cast['caster_id'] == paid['caster_id'] == caster
    assert paid['target_ids'] == [target]
    assert paid['slot_level_number'] == level and paid['reaction_spent']


@pytest.mark.parametrize('offset,initial,remaining,level', [
    ((0, 2), (1, 1), (0, 1), 1), ((12, 0), (0, 1), (0, 0), 2),
], ids=['first-slot-at-ten-feet', 'second-slot-at-sixty-feet'])
async def test_npc_ready_wave_ally_keeps_the_original_push_and_move(
        client, db_session, thunder_ledge, offset, initial, remaining, level):
    battle = thunder_ledge
    before, (ally,) = await _stage_allied_rescue(db_session, battle, {'offset': offset, 'slots': initial})
    move, opened = await _trigger_move(client, battle)
    settled = await persisted(db_session, battle)
    target = battle.enemies['later-guard']
    _assert_fallen(battle, slots(0, 0), hp=88, height=20, reacted=False, protected=True)
    assert_ally(battle, ally, slots(*remaining), reacted=True)
    _assert_protection(battle, ally, target, level=level)
    _pull_apart_resources(battle)
    _assert_push(_wave_results(battle, opened, waiting=False)[target])
    assert await replay_exact(client, battle, 'npc-ally-ready-terminal', '/move', battle.host, move) == opened
    assert await persisted(db_session, battle) == settled
    assert battle.rolls[before:] == WAVE_DICE and list(battle.queues[6]) == [3, 4]


@pytest.mark.parametrize('config', [
    {'slots': (0, 0)}, {'offset': (13, 0)}, {'spent': True}, {'material': False},
], ids=['no-slot', 'sixty-five-feet', 'spent-reaction', 'missing-material'])
async def test_npc_ready_wave_lands_when_the_other_enemy_cannot_rescue(
        client, db_session, thunder_ledge, config):
    battle = thunder_ledge
    before, (ally,) = await _stage_allied_rescue(db_session, battle, config, observer=True)
    move, opened = await _trigger_move(client, battle)
    settled = await persisted(db_session, battle)
    _assert_fallen(battle, slots(0, 0), hp=81, height=0, reacted=False, protected=False)
    assert_ally(battle, ally, slots(*config.get('slots', (1, 1))), reacted=config.get('spent', False))
    _pull_apart_resources(battle)
    _assert_push(_wave_results(battle, opened, waiting=False)[battle.enemies['later-guard']], lands=True)
    assert battle.rescuer.spell_slots == {'3rd': 1}
    assert await replay_exact(client, battle, 'npc-unrescued-ready-terminal', '/move', battle.host, move) == opened
    assert await persisted(db_session, battle) == settled
    assert battle.rolls[before:] == WAVE_DICE + FALL_DICE and not battle.queues[6]


async def test_npc_ready_caster_cannot_use_its_releasing_reaction_to_rescue(
        client, db_session, thunder_ledge):
    battle = thunder_ledge
    before, _ = await _stage_allied_rescue(db_session, battle, prepared_caster_can_cast=True, observer=True)
    move, opened = await _trigger_move(client, battle)
    settled = await persisted(db_session, battle)
    original = next(row for row in battle.session.game_state['enemies'] if row['id'] == battle.enemies['sentry'])
    assert 'Feather Fall' in original['prepared_spells']
    _pull_apart_resources(battle)
    _assert_fallen(battle, slots(0, 0), hp=81, height=0, reacted=False, protected=False)
    _assert_push(_wave_results(battle, opened, waiting=False)[battle.enemies['later-guard']], lands=True)
    assert battle.rescuer.spell_slots == {'3rd': 1}
    assert not _ledger(battle.session)['casts']
    assert await replay_exact(client, battle, 'npc-creator-reaction-already-spent', '/move',
        battle.host, move) == opened
    assert await persisted(db_session, battle) == settled
    assert battle.rolls[before:] == WAVE_DICE + FALL_DICE


async def test_npc_ready_wave_prefers_self_cast_to_an_eligible_ally(client, db_session, thunder_ledge):
    battle = thunder_ledge
    before, (ally,) = await _stage_allied_rescue(db_session, battle, {}, self_cast=True)
    move, opened = await _trigger_move(client, battle)
    settled = await persisted(db_session, battle)
    target = battle.enemies['later-guard']
    _assert_fallen(battle, slots(0, 0), hp=88, height=20, reacted=True, protected=True)
    assert_ally(battle, ally, slots(1, 1), reacted=False)
    _assert_protection(battle, target, target, level=1)
    _pull_apart_resources(battle)
    _assert_push(_wave_results(battle, opened, waiting=False)[target])
    assert await replay_exact(client, battle, 'npc-ready-self-first-terminal', '/move', battle.host, move) == opened
    assert await persisted(db_session, battle) == settled
    assert battle.rolls[before:] == WAVE_DICE


async def test_npc_ready_wave_uses_first_eligible_ally_in_saved_initiative(client, db_session, thunder_ledge):
    battle = thunder_ledge
    before, (spent, first, later) = await _stage_allied_rescue(db_session, battle, {'spent': True}, {}, {})
    move, opened = await _trigger_move(client, battle)
    settled = await persisted(db_session, battle)
    target = battle.enemies['later-guard']
    _assert_fallen(battle, slots(0, 0), hp=88, height=20, reacted=False, protected=True)
    assert_ally(battle, spent, slots(1, 1), reacted=True)
    assert_ally(battle, first, slots(0, 1), reacted=True)
    assert_ally(battle, later, slots(1, 1), reacted=False)
    _assert_protection(battle, first, target, level=1)
    _pull_apart_resources(battle)
    _assert_push(_wave_results(battle, opened, waiting=False)[target])
    assert await replay_exact(client, battle, 'npc-initiative-rescue-terminal', '/move', battle.host, move) == opened
    assert await persisted(db_session, battle) == settled
    assert battle.rolls[before:] == WAVE_DICE


@pytest.mark.parametrize('kind', ['decline', 'counterspell'])
async def test_npc_ready_wave_observer_targets_the_actual_ally_and_resumes_the_move(
        client, db_session, thunder_ledge, kind):
    battle = thunder_ledge
    before, (ally,) = await _stage_allied_rescue(db_session, battle, {}, observer=True)
    move, opened = await _trigger_move(client, battle)
    waiting = await persisted(db_session, battle)
    target = battle.enemies['later-guard']
    _assert_push(_wave_results(battle, opened, waiting=True)[target])
    _assert_fallen(battle, slots(0, 0), hp=88, height=20, reacted=False, protected=False)
    assert_ally(battle, ally, slots(0, 1), reacted=True)
    _pull_apart_resources(battle)
    assert battle.rescuer.spell_slots == {'3rd': 1} and battle.rolls[before:] == WAVE_DICE
    prompt = await observer_prompt(client, battle, ally)
    countered = kind == 'counterspell'
    answer = choice(battle.rescuer, battle.combat, prompt, kind, **({'spell_slot_level': 3} if countered else {}))
    await _request(client, battle, '/reaction', battle.host, answer, status=403)
    await _request(client, battle, '/move', battle.guest, move, status=403)
    await _request(client, battle, '/reaction', battle.guest, {**answer, 'target_id': target}, status=409)
    assert await replay_exact(client, battle, 'npc-ally-ready-wait', '/move', battle.host, move) == opened
    assert await persisted(db_session, battle) == waiting

    decision = await _request(client, battle, '/reaction', battle.guest, answer)
    settled = await persisted(db_session, battle)
    assert_feather_effect(decision['reaction_effect'], ally, target, level=1,
        outcome='countered' if countered else 'resolved')
    terminal = await replay_exact(client, battle, 'npc-ally-ready-settled', '/move', battle.host, move)
    _assert_push(_wave_results(battle, terminal, waiting=False)[target], lands=countered)
    _assert_fallen(battle, slots(0, 0), hp=81 if countered else 88, height=0 if countered else 20,
        reacted=False, protected=not countered)
    assert_ally(battle, ally, slots(0, 1), reacted=True)
    assert battle.rescuer.spell_slots == {'3rd': int(not countered)}
    _pull_apart_resources(battle)
    assert await replay_exact(client, battle, 'npc-ally-ready-observer-replay', '/reaction',
        battle.guest, answer) == decision
    assert await persisted(db_session, battle) == settled
    assert battle.rolls[before:] == WAVE_DICE + (FALL_DICE if countered else [])


async def test_npc_ready_wave_two_drops_bind_two_rescuers_and_one_move(client, db_session, thunder_ledge):
    battle = thunder_ledge
    before, (first_ally, second_ally) = await _stage_allied_rescue(db_session, battle, {}, {},
        observer=True, second_foe=True)
    first, second = battle.enemies['later-guard'], battle.enemies['below-guard']
    move, opened = await _trigger_move(client, battle)
    await persisted(db_session, battle)
    rows = _wave_results(battle, opened, waiting=True, second_foe=True)
    _assert_push(rows[first])
    assert battle.combat.entity_positions[second] == SECOND_ORIGIN
    assert_ally(battle, first_ally, slots(0, 1), reacted=True)
    assert_ally(battle, second_ally, slots(1, 1), reacted=False)
    first_prompt = await observer_prompt(client, battle, first_ally)
    decline = choice(battle.rescuer, battle.combat, first_prompt, 'decline')
    next_wait = await _request(client, battle, '/reaction', battle.guest, decline)
    extending = await persisted(db_session, battle)
    assert is_falling_under_protection(battle.session, battle.combat, first)
    assert not is_falling_under_protection(battle.session, battle.combat, second)
    assert_ally(battle, second_ally, slots(0, 1), reacted=True)
    second_prompt = await observer_prompt(client, battle, second_ally)
    assert second_prompt['pending_reaction_id'] != first_prompt['pending_reaction_id']
    reopened = await replay_exact(client, battle, 'npc-ally-ready-second-wait', '/move', battle.host, move)
    _assert_push(_wave_results(battle, reopened, waiting=True, second_foe=True)[second], edge=SECOND_EDGE)
    assert await replay_exact(client, battle, 'npc-ally-ready-first-choice-waiting', '/reaction',
        battle.guest, decline) == next_wait
    assert await persisted(db_session, battle) == extending

    counter = choice(battle.rescuer, battle.combat, second_prompt, 'counterspell', spell_slot_level=3)
    decision = await _request(client, battle, '/reaction', battle.guest, counter)
    settled = await persisted(db_session, battle)
    assert_feather_effect(decision['reaction_effect'], second_ally, second, level=1, outcome='countered')
    terminal = await replay_exact(client, battle, 'npc-ally-ready-after-two-falls', '/move', battle.host, move)
    rows = _wave_results(battle, terminal, waiting=False, second_foe=True)
    _assert_push(rows[first])
    _assert_push(rows[second], edge=SECOND_EDGE, lands=True)
    earlier = await replay_exact(client, battle, 'npc-ally-ready-first-choice-terminal', '/reaction',
        battle.guest, decline)
    assert not earlier.get('pending_movement') and not earlier.get('pending_counterspell')
    assert await replay_exact(client, battle, 'npc-ally-ready-second-choice-terminal', '/reaction',
        battle.guest, counter) == decision
    _assert_fallen(battle, slots(0, 0), hp=88, height=20, reacted=False, protected=True)
    _assert_fallen(battle, slots(0, 0), hp=81, height=0, reacted=False, protected=False,
        name='below-guard', edge=SECOND_EDGE)
    _pull_apart_resources(battle)
    assert battle.rescuer.spell_slots == {'3rd': 0}
    assert await persisted(db_session, battle) == settled
    assert battle.rolls[before:] == [(20, 2), (20, 3), (8, 5), (8, 7), *FALL_DICE]
    assert list(battle.queues[6]) == [1, 2]


async def test_npc_ready_ally_wait_closes_without_refunding_paid_slots_or_moving_twice(
        client, db_session, thunder_ledge):
    battle = thunder_ledge
    before, (ally,) = await _stage_allied_rescue(db_session, battle, {}, observer=True)
    move, opened = await _trigger_move(client, battle)
    _wave_results(battle, opened, waiting=True)
    await persisted(db_session, battle)
    await leave_combat_clock(db_session, battle.session, battle.combat)
    await db_session.commit()
    settled = await persisted(db_session, battle)
    closed = await replay_exact(client, battle, 'npc-ready-ally-closed', '/move', battle.host, move)
    assert not read_gameplay_state(battle.session).adjudication.instant_counter_windows
    assert closed['combat_over'] and not closed.get('reaction_prompt')
    assert not closed['pending_movement'] and not closed.get('pending_counterspell')
    assert closed['movement_used'] == 1 and closed['entity_positions'][battle.hero.id] == MOVE_ENTRY
    wave, = closed['ready_action_results']
    row, = wave['target_results']
    assert row['save']['d20'] == 2 and row['damage'] == 12
    assert row['forced_movement']['to'] == FIRST_EDGE and not row['forced_movement']['pending_movement']
    _assert_fallen(battle, slots(0, 0), hp=88, height=20, reacted=False, protected=False)
    _pull_apart_resources(battle)
    assert_ally(battle, ally, slots(0, 1), reacted=True)
    assert battle.rescuer.spell_slots == {'3rd': 1}
    assert await persisted(db_session, battle) == settled
    assert battle.rolls[before:] == WAVE_DICE and list(battle.queues[6]) == [3, 4]
