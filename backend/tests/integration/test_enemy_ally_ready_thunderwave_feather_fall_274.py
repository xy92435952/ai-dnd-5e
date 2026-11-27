"""Native player Ready Thunderwave resumes movement after a distinct hostile rescue."""
import pytest

from services.combat_fall_move_service import is_falling_under_protection
from services.combat_turn_state_service import get_turn_state
from services.feather_fall_motion_service import _ledger
from services.gameplay_domain import read_gameplay_state
from services.long_casting_clock_service import leave_combat_clock
from tests.integration.test_enemy_ally_thunderwave_feather_fall_272 import (
    allied_ledge, assert_ally, assert_feather_effect, observer_prompt, slots,
)
from tests.integration.test_enemy_ready_thunderwave_feather_fall_257 import (
    MOVE_END, MOVE_ENTRY, _assert_terminal, _ready_wave, _request,
)
from tests.integration.test_enemy_thunderwave_feather_fall_256 import (
    FALL_DICE, FALL_ENTRY, WAVE_DICE, _enemy, _original_wave, _state,
)
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_thunderwave_feather_fall_174 import (
    persisted, replay_exact, rows_by_id, thunder_ledge, upload_env,  # noqa: F401
)
from tests.integration.test_thunderwave_sequential_falls_245 import (
    SECOND_EDGE, SECOND_ORIGIN, second_authored_drop,  # noqa: F401
)


pytestmark = [pytest.mark.integration, pytest.mark.parametrize('thunder_ledge', ['no_caster'], indirect=True)]


async def _assert_protected_move(client, db, battle, commands, caster, *, level):
    cast, = _ledger(battle.session)['casts'].values()
    effect = cast['combat_spell_result']
    assert cast['caster_id'] == effect['caster_id'] == caster
    assert effect['target_ids'] == [battle.enemies['later-guard']]
    assert effect['slot_level_number'] == level and effect['reaction_spent']
    await _assert_terminal(client, db, battle, commands, falls=False)


@pytest.mark.parametrize('offset,initial,remaining,level', [
    ((0, 2), (1, 1), (0, 1), 1), ((12, 0), (0, 1), (0, 0), 2),
], ids=['first-level-at-ten-feet', 'second-level-at-sixty-feet'])
async def test_ready_thunderwave_admits_an_ally_and_finishes_the_original_move(
        client, db_session, thunder_ledge, combat_turn_intent, offset, initial, remaining, level):
    battle = thunder_ledge
    start, (ally,) = await allied_ledge(db_session, battle, {'offset': offset, 'slots': initial})
    commands = await _ready_wave(client, db_session, battle, combat_turn_intent)
    await persisted(db_session, battle)
    _state(battle, hp=88, height=20, slots=slots(0, 0), reaction_spent=False, protected=True)
    assert_ally(battle, ally, slots(*remaining), reacted=True)
    await _assert_protected_move(client, db_session, battle, commands, ally, level=level)
    assert sorted(battle.rolls[start:]) == sorted(WAVE_DICE) and list(battle.queues[6]) == [3, 4]


@pytest.mark.parametrize('config', [
    {'slots': (0, 0)}, {'offset': (13, 0)}, {'spent': True}, {'material': False},
], ids=['no-slot', 'sixty-five-feet', 'spent-reaction', 'missing-material'])
async def test_ready_thunderwave_keeps_the_original_fall_if_no_ally_can_cast(
        client, db_session, thunder_ledge, combat_turn_intent, config):
    battle = thunder_ledge
    start, (ally,) = await allied_ledge(db_session, battle, config, observer=True)
    commands = await _ready_wave(client, db_session, battle, combat_turn_intent)
    await persisted(db_session, battle)
    _state(battle, hp=81, height=0, slots=slots(0, 0), reaction_spent=False, protected=False)
    assert_ally(battle, ally, slots(*config.get('slots', (1, 1))), reacted=config.get('spent', False))
    assert battle.rescuer.spell_slots == {'3rd': 1}
    await _assert_terminal(client, db_session, battle, commands, falls=True)
    assert sorted(battle.rolls[start:]) == sorted(WAVE_DICE + FALL_DICE) and not battle.queues[6]


async def test_ready_thunderwave_target_self_casts_before_an_eligible_ally(
        client, db_session, thunder_ledge, combat_turn_intent):
    battle = thunder_ledge
    start, (ally,) = await allied_ledge(db_session, battle, {}, self_cast=True)
    commands = await _ready_wave(client, db_session, battle, combat_turn_intent)
    await persisted(db_session, battle)
    _state(battle, hp=88, height=20, slots=slots(0, 0), reaction_spent=True, protected=True)
    assert_ally(battle, ally, slots(1, 1), reacted=False)
    await _assert_protected_move(client, db_session, battle, commands, battle.enemies['later-guard'], level=1)
    assert sorted(battle.rolls[start:]) == sorted(WAVE_DICE)


async def test_ready_thunderwave_uses_the_first_eligible_ally_in_saved_initiative(
        client, db_session, thunder_ledge, combat_turn_intent):
    battle = thunder_ledge
    start, (unavailable, first, later) = await allied_ledge(db_session, battle, {'spent': True}, {}, {})
    commands = await _ready_wave(client, db_session, battle, combat_turn_intent)
    await persisted(db_session, battle)
    _state(battle, hp=88, height=20, slots=slots(0, 0), reaction_spent=False, protected=True)
    assert_ally(battle, unavailable, slots(1, 1), reacted=True)
    assert_ally(battle, first, slots(0, 1), reacted=True)
    assert_ally(battle, later, slots(1, 1), reacted=False)
    await _assert_protected_move(client, db_session, battle, commands, first, level=1)
    assert sorted(battle.rolls[start:]) == sorted(WAVE_DICE)


@pytest.mark.parametrize('kind', ['decline', 'counterspell'])
async def test_ready_thunderwave_observer_targets_the_ally_and_resumes_another_players_move(
        client, db_session, thunder_ledge, combat_turn_intent, kind):
    battle = thunder_ledge
    start, (ally,) = await allied_ledge(db_session, battle, {}, observer=True)
    commands = await _ready_wave(client, db_session, battle, combat_turn_intent)
    mover_auth, _, _, move, release, opened = commands
    waiting = await persisted(db_session, battle)
    target = battle.enemies['later-guard']
    assert opened['pending_movement'] and opened['pending_counterspell'], opened
    assert opened['entity_positions'][battle.victim.id] == MOVE_ENTRY
    _state(battle, hp=88, height=20, slots=slots(0, 0), reaction_spent=False, protected=False)
    assert_ally(battle, ally, slots(0, 1), reacted=True)
    assert battle.hero.concentration is None and get_turn_state(battle.combat, battle.hero.id)['reaction_used']
    assert battle.rescuer.spell_slots == {'3rd': 1} and sorted(battle.rolls[start:]) == sorted(WAVE_DICE)
    prompt = await observer_prompt(client, battle, ally)
    mover_view = await _request(client, battle, '', mover_auth)
    assert not mover_view['turn_states'][battle.rescuer.id].get('pending_spell_reaction')
    countered = kind == 'counterspell'
    answer = choice(battle.rescuer, battle.combat, prompt, kind,
        **({'spell_slot_level': 3} if countered else {}))

    await _request(client, battle, '/reaction', mover_auth, answer, status=403)
    await _request(client, battle, '/move', battle.guest, move, status=403)
    await _request(client, battle, '/reaction', battle.guest, release, status=403)
    await _request(client, battle, '/reaction', battle.guest, {**answer, 'target_id': target}, status=409)
    resumed = await replay_exact(client, battle, 'ally-ready-wave-waiting-move', '/move', mover_auth, move)
    assert resumed['pending_movement'] and resumed['pending_counterspell'] and resumed['movement_used'] == 1
    wave, = resumed['ready_action_results']
    pushed = _original_wave(battle, wave)['forced_movement']
    assert pushed['path'] == [FALL_ENTRY] and pushed['to'] == FALL_ENTRY
    assert await replay_exact(client, battle, 'ally-ready-wave-waiting-release', '/reaction',
        battle.host, release) == opened
    assert await persisted(db_session, battle) == waiting

    result = await _request(client, battle, '/reaction', battle.guest, answer)
    assert_feather_effect(result['reaction_effect'], ally, target, level=1,
        outcome='countered' if countered else 'resolved')
    await persisted(db_session, battle)
    _state(battle, hp=81 if countered else 88, height=0 if countered else 20,
        slots=slots(0, 0), reaction_spent=False, protected=not countered)
    assert_ally(battle, ally, slots(0, 1), reacted=True)
    assert battle.rescuer.spell_slots == {'3rd': int(not countered)}
    assert bool(get_turn_state(battle.combat, battle.rescuer.id).get('reaction_used')) is countered
    assert await replay_exact(client, battle, 'ally-ready-wave-counter-terminal', '/reaction',
        battle.guest, answer) == result
    await _assert_terminal(client, db_session, battle, commands, falls=countered)
    assert sorted(battle.rolls[start:]) == sorted(WAVE_DICE + (FALL_DICE if countered else []))


async def test_ready_thunderwave_two_drops_bind_two_rescuers_and_one_original_move(
        client, db_session, thunder_ledge, combat_turn_intent):
    battle = thunder_ledge
    start, (first_ally, second_ally) = await allied_ledge(db_session, battle, {}, {}, observer=True)
    first, second = battle.enemies['sentry'], battle.enemies['later-guard']
    battle.combat.entity_positions = {**battle.combat.entity_positions, first: SECOND_ORIGIN.copy()}
    assert battle.combat.grid_data['_authored_fall_cells']['6_4']['fall_from_z_ft'] == 20
    battle.queues[20].clear()
    battle.queues[20].extend([3, 2])
    battle.queues[6].extend([1, 2])
    await db_session.commit()

    mover_auth, declaration, declared, move, release, opened = await _ready_wave(
        client, db_session, battle, combat_turn_intent)
    assert opened['pending_movement'] and opened['pending_counterspell']
    await persisted(db_session, battle)
    assert battle.combat.entity_positions[first] == SECOND_EDGE
    assert battle.combat.entity_positions[second] == {'x': 4, 'y': 5, 'z': 20}
    assert_ally(battle, first_ally, slots(0, 1), reacted=True)
    assert_ally(battle, second_ally, slots(1, 1), reacted=False)
    first_window = await observer_prompt(client, battle, first_ally)
    decline = choice(battle.rescuer, battle.combat, first_window, 'decline')
    next_wait = await _request(client, battle, '/reaction', battle.guest, decline)
    assert next_wait['pending_movement'] and next_wait['pending_counterspell']
    await persisted(db_session, battle)
    assert is_falling_under_protection(battle.session, battle.combat, first)
    assert not is_falling_under_protection(battle.session, battle.combat, second)
    assert battle.combat.entity_positions[second] == FALL_ENTRY
    assert_ally(battle, second_ally, slots(0, 1), reacted=True)
    second_window = await observer_prompt(client, battle, second_ally)
    assert second_window['pending_reaction_id'] != first_window['pending_reaction_id']
    waiting = await replay_exact(client, battle, 'second-ally-ready-wave-wait', '/move', mover_auth, move)
    assert waiting['pending_movement'] and waiting['pending_counterspell'] and waiting['movement_used'] == 1
    assert waiting['entity_positions'][battle.victim.id] == MOVE_ENTRY
    wave, = waiting['ready_action_results']
    rows = rows_by_id(wave)
    assert list(rows) == [first, second]
    assert [(row['save']['d20'], row['damage']) for row in rows.values()] == [(3, 12), (2, 12)]
    assert await replay_exact(client, battle, 'first-ally-ready-decline-wait', '/reaction',
        battle.guest, decline) == next_wait

    counter = choice(battle.rescuer, battle.combat, second_window, 'counterspell', spell_slot_level=3)
    terminal = await _request(client, battle, '/reaction', battle.guest, counter)
    settled = await persisted(db_session, battle)
    assert_feather_effect(terminal['reaction_effect'], second_ally, second, level=1, outcome='countered')
    completed = await replay_exact(client, battle, 'two-ally-ready-wave-move', '/move', mover_auth, move)
    released = await replay_exact(client, battle, 'two-ally-ready-wave-release', '/reaction', battle.host, release)
    earlier = await replay_exact(client, battle, 'first-ally-ready-decline-terminal', '/reaction',
        battle.guest, decline)
    for result in (completed, released, earlier):
        assert not result.get('pending_movement') and not result.get('pending_counterspell')
        assert result['entity_positions'][battle.victim.id] == MOVE_END
    assert completed['movement_used'] == 2
    wave, = completed['ready_action_results']
    rows = rows_by_id(wave)
    assert rows[first]['forced_movement']['path'] == [SECOND_EDGE]
    assert rows[second]['forced_movement']['path'] == [FALL_ENTRY]
    assert battle.combat.entity_positions[first] == SECOND_EDGE
    assert battle.combat.entity_positions[second] == {**FALL_ENTRY, 'z': 0}
    assert [_enemy(battle, name)['hp_current'] for name in ('sentry', 'later-guard')] == [88, 81]
    assert battle.hero.spell_slots == {'1st': 2} and battle.rescuer.spell_slots == {'3rd': 0}
    for ally in (first_ally, second_ally):
        assert_ally(battle, ally, slots(0, 1), reacted=True)
    assert await replay_exact(client, battle, 'two-ally-ready-wave-declaration', '/ready-action',
        battle.host, declaration) == declared
    assert await replay_exact(client, battle, 'second-ally-ready-counter-terminal', '/reaction',
        battle.guest, counter) == terminal
    assert await persisted(db_session, battle) == settled
    assert sorted(battle.rolls[start:]) == sorted([(20, 3), (20, 2), (8, 5), (8, 7), *FALL_DICE])
    assert list(battle.queues[6]) == [1, 2]


async def test_closing_combat_during_ally_feather_fall_keeps_the_paid_ready_wave_and_first_step(
        client, db_session, thunder_ledge, combat_turn_intent):
    battle = thunder_ledge
    start, (ally,) = await allied_ledge(db_session, battle, {}, observer=True)
    mover_auth, declaration, declared, move, release, opened = await _ready_wave(
        client, db_session, battle, combat_turn_intent)
    assert opened['pending_movement'] and opened['pending_counterspell']
    await persisted(db_session, battle)
    assert_ally(battle, ally, slots(0, 1), reacted=True)
    target = battle.enemies['later-guard']
    await leave_combat_clock(db_session, battle.session, battle.combat)
    await db_session.commit()
    settled = await persisted(db_session, battle)
    assert not read_gameplay_state(battle.session).adjudication.instant_counter_windows
    assert battle.combat.entity_positions[target] == FALL_ENTRY and _enemy(battle)['hp_current'] == 88
    assert battle.combat.entity_positions[battle.victim.id] == MOVE_ENTRY
    assert battle.hero.spell_slots == {'1st': 2} and battle.rescuer.spell_slots == {'3rd': 1}
    assert _enemy(battle)['spell_slots'] == slots(0, 0)
    assert_ally(battle, ally, slots(0, 1), reacted=True)
    assert not is_falling_under_protection(battle.session, battle.combat, target)
    closed_move = await replay_exact(client, battle, 'closed-ally-ready-wave-move', '/move', mover_auth, move)
    closed_release = await replay_exact(client, battle, 'closed-ally-ready-wave-release',
        '/reaction', battle.host, release)
    assert closed_move['movement_used'] == 1
    for result in (closed_move, closed_release):
        assert result['combat_over'] and not result.get('reaction_prompt')
        assert not result['pending_movement'] and not result.get('pending_counterspell')
        assert result['entity_positions'][battle.victim.id] == MOVE_ENTRY
    wave, = closed_move['ready_action_results']
    pushed = _original_wave(battle, wave)['forced_movement']
    assert pushed['to'] == FALL_ENTRY and not pushed['pending_movement']
    assert await replay_exact(client, battle, 'closed-ally-ready-wave-declaration', '/ready-action',
        battle.host, declaration) == declared
    assert await persisted(db_session, battle) == settled
    assert sorted(battle.rolls[start:]) == sorted(WAVE_DICE) and list(battle.queues[6]) == [3, 4]
