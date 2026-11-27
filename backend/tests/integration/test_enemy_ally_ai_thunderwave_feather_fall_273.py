"""Native delegated Thunderwave resumes the original turn after allied hostile Feather Fall."""
import pytest

from services.combat_fall_move_service import is_falling_under_protection
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state
from services.long_casting_clock_service import leave_combat_clock
from tests.integration.test_enemy_ally_thunderwave_feather_fall_272 import (
    allied_ledge, assert_ally, assert_feather_effect, assert_protected_wave, observer_prompt, slots,
)
from tests.integration.test_enemy_thunderwave_feather_fall_256 import (
    FALL_DICE, FALL_ENTRY, WAVE_DICE, _assert_terminal_wave, _enemy, _original_wave, _state,
)
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_thunderwave_feather_fall_174 import (
    assert_public_response, persisted, replay_exact, rows_by_id, thunder_ledge, upload_env,  # noqa: F401
)
from tests.integration.test_thunderwave_sequential_falls_245 import (
    SECOND_EDGE, SECOND_ORIGIN, delegated_cast, second_authored_drop,  # noqa: F401
)


pytestmark = [pytest.mark.integration, pytest.mark.parametrize('thunder_ledge', ['no_caster'], indirect=True)]


@pytest.mark.parametrize('offset,initial,remaining,level', [
    ((0, 2), (1, 1), (0, 1), 1), ((12, 0), (0, 1), (0, 0), 2),
], ids=['first-level-at-ten-feet', 'second-level-at-sixty-feet'])
async def test_ai_thunderwave_auto_rescue_finishes_the_original_turn(
        client, db_session, thunder_ledge, monkeypatch, offset, initial, remaining, level):
    battle = thunder_ledge
    start, (ally,) = await allied_ledge(db_session, battle, {'offset': offset, 'slots': initial})
    path, body, result, planner = await delegated_cast(client, db_session, battle, monkeypatch)
    settled = await persisted(db_session, battle)
    assert path == '/ai-turn'
    _state(battle, hp=88, height=20, slots=slots(0, 0), reaction_spent=False, protected=True)
    assert_ally(battle, ally, slots(*remaining), reacted=True)
    assert_protected_wave(battle, result, ally, level=level)
    assert await replay_exact(client, battle, 'auto-ally-ai-wave', path, battle.host, body) == result
    assert await persisted(db_session, battle) == settled
    assert battle.rolls[start:] == WAVE_DICE and list(battle.queues[6]) == [3, 4]
    planner.assert_awaited_once()


@pytest.mark.parametrize('config', [
    {'slots': (0, 0)}, {'offset': (13, 0)}, {'spent': True}, {'material': False},
], ids=['no-slot', 'sixty-five-feet', 'spent-reaction', 'missing-material'])
async def test_ai_thunderwave_keeps_the_original_fall_if_no_ally_can_cast(
        client, db_session, thunder_ledge, monkeypatch, config):
    battle = thunder_ledge
    start, (ally,) = await allied_ledge(db_session, battle, config, observer=True)
    path, body, result, planner = await delegated_cast(client, db_session, battle, monkeypatch)
    settled = await persisted(db_session, battle)
    _state(battle, hp=81, height=0, slots=slots(0, 0), reaction_spent=False, protected=False)
    _assert_terminal_wave(battle, result, falls=True)
    assert_ally(battle, ally, slots(*config.get('slots', (1, 1))), reacted=config.get('spent', False))
    assert battle.rescuer.spell_slots == {'3rd': 1}
    retry = await client.post(battle.url + path, headers=battle.host, json=body)
    if retry.status_code == 200:
        assert retry.json() == result
    else:
        assert retry.status_code == 409 and 'AI turn token is stale' in retry.json()['detail']
    assert await persisted(db_session, battle) == settled
    assert battle.rolls[start:] == WAVE_DICE + FALL_DICE and not battle.queues[6]
    planner.assert_awaited_once()


async def test_ai_thunderwave_targets_self_casts_before_an_eligible_ally(
        client, db_session, thunder_ledge, monkeypatch):
    battle = thunder_ledge
    start, (ally,) = await allied_ledge(db_session, battle, {}, self_cast=True)
    path, body, result, planner = await delegated_cast(client, db_session, battle, monkeypatch)
    settled = await persisted(db_session, battle)
    _state(battle, hp=88, height=20, slots=slots(0, 0), reaction_spent=True, protected=True)
    assert_ally(battle, ally, slots(1, 1), reacted=False)
    assert_protected_wave(battle, result, battle.enemies['later-guard'], level=1)
    assert await replay_exact(client, battle, 'self-rescue-ai-wave', path, battle.host, body) == result
    assert await persisted(db_session, battle) == settled and battle.rolls[start:] == WAVE_DICE
    planner.assert_awaited_once()


async def test_ai_thunderwave_picks_the_first_eligible_ally_in_saved_initiative(
        client, db_session, thunder_ledge, monkeypatch):
    battle = thunder_ledge
    start, (unavailable, first, later) = await allied_ledge(db_session, battle, {'spent': True}, {}, {})
    path, body, result, planner = await delegated_cast(client, db_session, battle, monkeypatch)
    settled = await persisted(db_session, battle)
    _state(battle, hp=88, height=20, slots=slots(0, 0), reaction_spent=False, protected=True)
    assert_protected_wave(battle, result, first, level=1)
    assert_ally(battle, unavailable, slots(1, 1), reacted=True)
    assert_ally(battle, first, slots(0, 1), reacted=True)
    assert_ally(battle, later, slots(1, 1), reacted=False)
    assert await replay_exact(client, battle, 'first-eligible-ai-wave', path, battle.host, body) == result
    assert await persisted(db_session, battle) == settled and battle.rolls[start:] == WAVE_DICE
    planner.assert_awaited_once()


@pytest.mark.parametrize('kind', ['decline', 'counterspell'])
async def test_ai_thunderwave_observer_targets_the_real_ally_and_resumes_the_paid_turn(
        client, db_session, thunder_ledge, monkeypatch, kind):
    battle = thunder_ledge
    start, (ally,) = await allied_ledge(db_session, battle, {}, observer=True)
    path, body, opening, planner = await delegated_cast(client, db_session, battle, monkeypatch)
    waiting = await persisted(db_session, battle)
    target = battle.enemies['later-guard']
    assert opening['pending_movement'] and opening['pending_counterspell'], opening
    assert not opening.get('reaction_prompt')
    pushed = _original_wave(battle, opening)['forced_movement']
    assert pushed['path'] == [FALL_ENTRY] and pushed['to'] == FALL_ENTRY
    _state(battle, hp=88, height=20, slots=slots(0, 0), reaction_spent=False, protected=False)
    assert_ally(battle, ally, slots(0, 1), reacted=True)
    assert battle.rolls[start:] == WAVE_DICE and battle.rescuer.spell_slots == {'3rd': 1}
    prompt = await observer_prompt(client, battle, ally)
    countered = kind == 'counterspell'
    answer = choice(battle.rescuer, battle.combat, prompt, kind,
        **({'spell_slot_level': 3} if countered else {}))

    denied = await client.post(battle.url + path, headers=battle.guest, json=body)
    assert denied.status_code == 403, denied.text
    denied = await client.post(battle.url + '/reaction', headers=battle.host, json=answer)
    assert denied.status_code == 403, denied.text
    wrong = await client.post(battle.url + '/reaction', headers=battle.guest, json={**answer, 'target_id': target})
    assert wrong.status_code == 409, wrong.text
    assert await replay_exact(client, battle, 'waiting-ally-ai-wave', path, battle.host, body) == opening
    assert await persisted(db_session, battle) == waiting

    reply = await client.post(battle.url + '/reaction', headers=battle.guest, json=answer)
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
    terminal = await replay_exact(client, battle, 'completed-ally-ai-wave', path, battle.host, body)
    _assert_terminal_wave(battle, terminal, falls=countered)
    assert terminal['target_results'] == decision['target_results']
    assert await replay_exact(client, battle, 'completed-ally-ai-counter', '/reaction',
        battle.guest, answer) == decision
    assert await persisted(db_session, battle) == settled
    assert battle.rolls[start:] == WAVE_DICE + (FALL_DICE if countered else [])
    planner.assert_awaited_once()


async def test_ai_thunderwave_two_sequential_drops_bind_independent_allies_and_receipts(
        client, db_session, thunder_ledge, monkeypatch):
    battle = thunder_ledge
    start, (first_ally, second_ally) = await allied_ledge(db_session, battle, {}, {}, observer=True)
    first, second = battle.enemies['sentry'], battle.enemies['later-guard']
    battle.combat.entity_positions = {**battle.combat.entity_positions, first: SECOND_ORIGIN.copy()}
    assert battle.combat.grid_data['_authored_fall_cells']['6_4']['fall_from_z_ft'] == 20
    battle.queues[20].clear()
    battle.queues[20].extend([3, 2])
    battle.queues[6].extend([1, 2])
    await db_session.commit()

    path, body, opening, planner = await delegated_cast(client, db_session, battle, monkeypatch)
    assert opening['pending_movement'] and opening['pending_counterspell']
    await persisted(db_session, battle)
    wave_dice = [(20, 3), (20, 2), (8, 5), (8, 7)]
    assert battle.rolls[start:] == wave_dice
    assert [(row['target_id'], row['save']['d20'], row['damage']) for row in opening['target_results']] == [
        (first, 3, 12), (second, 2, 12)]
    assert battle.combat.entity_positions[first] == SECOND_EDGE
    assert battle.combat.entity_positions[second] == {'x': 4, 'y': 5, 'z': 20}
    assert_ally(battle, first_ally, slots(0, 1), reacted=True)
    assert_ally(battle, second_ally, slots(1, 1), reacted=False)
    first_window = await observer_prompt(client, battle, first_ally)
    decline = choice(battle.rescuer, battle.combat, first_window, 'decline')
    reply = await client.post(battle.url + '/reaction', headers=battle.guest, json=decline)
    assert reply.status_code == 200, reply.text
    second_wait = reply.json()
    assert second_wait['pending_movement'] and second_wait['pending_counterspell']
    await persisted(db_session, battle)
    assert is_falling_under_protection(battle.session, battle.combat, first)
    assert not is_falling_under_protection(battle.session, battle.combat, second)
    assert battle.combat.entity_positions[second] == FALL_ENTRY
    assert_ally(battle, second_ally, slots(0, 1), reacted=True)
    assert battle.rescuer.spell_slots == {'3rd': 1} and battle.rolls[start:] == wave_dice
    second_window = await observer_prompt(client, battle, second_ally)
    assert second_window['pending_reaction_id'] != first_window['pending_reaction_id']
    ai_wait = await replay_exact(client, battle, 'second-ally-ai-wave-wait', path, battle.host, body)
    assert ai_wait['pending_movement'] and ai_wait['target_results'] == second_wait['target_results']
    assert await replay_exact(client, battle, 'first-ally-ai-decline-wait', '/reaction',
        battle.guest, decline) == second_wait

    counter = choice(battle.rescuer, battle.combat, second_window, 'counterspell', spell_slot_level=3)
    reply = await client.post(battle.url + '/reaction', headers=battle.guest, json=counter)
    assert reply.status_code == 200, reply.text
    terminal = reply.json()
    settled = await persisted(db_session, battle)
    assert_feather_effect(terminal['reaction_effect'], second_ally, second, level=1, outcome='countered')
    result = await replay_exact(client, battle, 'two-ally-ai-wave-terminal', path, battle.host, body)
    assert not result.get('pending_movement') and not result.get('pending_counterspell')
    assert result['target_results'] == terminal['target_results']
    rows = rows_by_id(result)
    assert rows[first]['forced_movement']['path'] == [SECOND_EDGE]
    assert rows[second]['forced_movement']['path'] == [FALL_ENTRY]
    assert battle.combat.entity_positions[first] == SECOND_EDGE
    assert battle.combat.entity_positions[second] == {**FALL_ENTRY, 'z': 0}
    assert [_enemy(battle, name)['hp_current'] for name in ('sentry', 'later-guard')] == [88, 81]
    assert battle.hero.spell_slots == {'1st': 2} and battle.rescuer.spell_slots == {'3rd': 0}
    for ally in (first_ally, second_ally):
        assert_ally(battle, ally, slots(0, 1), reacted=True)
    first_replay = await replay_exact(client, battle, 'first-ally-ai-decline-terminal', '/reaction',
        battle.guest, decline)
    assert not first_replay.get('pending_movement') and first_replay['target_results'] == result['target_results']
    assert await replay_exact(client, battle, 'second-ally-ai-counter-terminal', '/reaction',
        battle.guest, counter) == terminal
    assert await persisted(db_session, battle) == settled
    assert battle.rolls[start:] == wave_dice + FALL_DICE and list(battle.queues[6]) == [1, 2]
    planner.assert_awaited_once()


async def test_closing_combat_during_ally_feather_fall_preserves_the_paid_ai_wave(
        client, db_session, thunder_ledge, monkeypatch):
    battle = thunder_ledge
    start, (ally,) = await allied_ledge(db_session, battle, {}, observer=True)
    path, body, opening, planner = await delegated_cast(client, db_session, battle, monkeypatch)
    assert opening['pending_movement'] and opening['pending_counterspell']
    await persisted(db_session, battle)
    assert_ally(battle, ally, slots(0, 1), reacted=True)
    target = battle.enemies['later-guard']
    await leave_combat_clock(db_session, battle.session, battle.combat)
    await db_session.commit()
    settled = await persisted(db_session, battle)
    assert not read_gameplay_state(battle.session).adjudication.instant_counter_windows
    assert battle.combat.entity_positions[target] == FALL_ENTRY and _enemy(battle)['hp_current'] == 88
    assert battle.hero.spell_slots == {'1st': 2} and battle.rescuer.spell_slots == {'3rd': 1}
    assert _enemy(battle)['spell_slots'] == slots(0, 0)
    assert_ally(battle, ally, slots(0, 1), reacted=True)
    assert not is_falling_under_protection(battle.session, battle.combat, target)
    terminal = await replay_exact(client, battle, 'closed-ally-ai-wave', path, battle.host, body)
    assert terminal['combat_over'] and not terminal.get('reaction_prompt')
    assert not terminal['pending_movement'] and not terminal['pending_counterspell']
    pushed = _original_wave(battle, terminal)['forced_movement']
    assert pushed['to'] == FALL_ENTRY and not pushed['pending_movement']
    assert await persisted(db_session, battle) == settled and battle.rolls[start:] == WAVE_DICE
    planner.assert_awaited_once()
