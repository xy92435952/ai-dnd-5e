"""Keep the complete paid area when Absorb Elements cannot finish yet."""
from copy import deepcopy

import pytest

from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_ai_paid_spell_rebuke_absorb_236 import prepare
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import guest_prompt, refresh
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


async def start_area_absorb(client, db_session, shield_battle, recorded_dice, monkeypatch):
    url, root, cast, observer, initial = await prepare(
        'area', client, db_session, shield_battle, recorded_dice, monkeypatch, mode='counter-absorb')
    session, combat, hero, ward = (initial[k] for k in ('session', 'combat', 'hero', 'ward'))
    host, guest = initial['host'], initial['guest_headers']
    queue, _ = recorded_dice
    queue(d20=[1], damage=[3, 4])
    reaction_url = url + '/reaction'
    await request(client, 'area-absorb-recovery-cast', reaction_url, host, cast)
    first = await guest_prompt(client, 'area-absorb-recovery-first', url, guest, observer, cast['character_id'])
    earlier = choice(observer, combat, first, 'decline')
    await request(client, 'area-absorb-recovery-first-choice', reaction_url, guest, earlier)
    pending = await guest_prompt(client, 'area-absorb-recovery-second', url, guest, observer, initial['source'])
    answer = choice(observer, combat, pending, 'counterspell', spell_slot_level=3)
    await refresh(db_session, session, combat, hero, ward, observer)
    return url, root, cast, observer, initial, answer


@pytest.mark.integration
async def test_paid_area_absorb_rejects_changed_receipt_and_retries_injury_once(
        client, db_session, shield_battle, recorded_dice, monkeypatch):
    from services import hellish_rebuke_service

    url, root, _, observer, initial, answer = await start_area_absorb(
        client, db_session, shield_battle, recorded_dice, monkeypatch)
    session, combat, hero, ward = (initial[k] for k in ('session', 'combat', 'hero', 'ward'))
    host, guest = initial['host'], initial['guest_headers']
    rolls = recorded_dice[1]
    reaction_url = url + '/reaction'

    state = read_gameplay_state(session)
    window, = state.adjudication.instant_counter_windows.values()
    root_key = window.cast_state['rebuke']['parent_receipt']['key']
    record = state.adjudication.combat_commands[root_key]
    original = deepcopy(record.response)
    # Change a public projection outside the older ray-only identity.
    record.response['object_results'] = [{'target_id': 'replacement', 'damage': 9}]
    write_gameplay_state(session, state)
    await db_session.commit()
    await request(client, 'area-absorb-fault-replaced-root', reaction_url, guest, answer, status=409)
    await refresh(db_session, session, combat, hero, ward, observer)
    assert observer.spell_slots == {'3rd': 1}
    assert session.game_state['enemies'][0]['hp_current'] == 100
    state = read_gameplay_state(session)
    state.adjudication.combat_commands[root_key].response = original
    write_gameplay_state(session, state)
    await db_session.commit()

    paid_gameplay = deepcopy(session.game_state)
    paid_turns = deepcopy(combat.turn_states)
    paid_hp = (hero.hp_current, ward.hp_current)
    paid_rolls = list(rolls)
    real_injury = hellish_rebuke_service.apply_paid_enemy_rebuke

    async def fail_after_injury(*args, **kwargs):
        await real_injury(*args, **kwargs)
        raise RuntimeError('area absorb injury fault')

    with monkeypatch.context() as fault:
        fault.setattr(hellish_rebuke_service, 'apply_paid_enemy_rebuke', fail_after_injury)
        with pytest.raises(RuntimeError, match='area absorb injury fault'):
            await client.post(reaction_url, headers=guest, json=answer)
    await refresh(db_session, session, combat, hero, ward, observer)
    assert session.game_state == paid_gameplay and combat.turn_states == paid_turns
    assert (hero.hp_current, ward.hp_current) == paid_hp and observer.spell_slots == {'3rd': 1}
    assert rolls == paid_rolls

    settled = await request(client, 'area-absorb-fault-retry', reaction_url, guest, answer)
    effect = settled['reaction_effect']
    assert effect['enemy_absorption']['counterspelled'] and effect['damage_dealt'] == 7
    assert await request(client, 'area-absorb-fault-exact', reaction_url, guest, answer) == settled
    terminal = await request(client, 'area-absorb-fault-root', url + '/ai-turn', host, root)
    assert not terminal.get('pending_counterspell') and not terminal.get('reaction_prompt')
    assert await request(client, 'area-absorb-fault-root-exact', url + '/ai-turn', host, root) == terminal
    await refresh(db_session, session, combat, hero, ward, observer)
    assert (hero.hp_current, ward.hp_current) == paid_hp and rolls == paid_rolls
    assert observer.spell_slots == {'3rd': 0} and session.game_state['enemies'][0]['hp_current'] == 93
    assert not read_gameplay_state(session).adjudication.instant_counter_windows


@pytest.mark.integration
async def test_closing_battle_keeps_paid_area_results_and_closes_absorb(
        client, db_session, shield_battle, recorded_dice, monkeypatch):
    from services.combat_turn_state_service import get_turn_state
    from services.long_casting_clock_service import leave_combat_clock

    url, root, cast, observer, initial, _ = await start_area_absorb(
        client, db_session, shield_battle, recorded_dice, monkeypatch)
    session, combat, hero, ward = (initial[k] for k in ('session', 'combat', 'hero', 'ward'))
    rolls = recorded_dice[1]
    paid_rolls = list(rolls)
    await leave_combat_clock(db_session, session, combat)
    await db_session.commit()
    await refresh(db_session, session, combat, hero, ward, observer)
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert not get_turn_state(combat, initial['source']).get('ai_spell_continuation')
    assert (hero.hp_current, ward.hp_current) == initial['paid_hp']
    assert observer.spell_slots == {'3rd': 1}
    assert (session.game_state['enemies'][0]['hp_current'], session.game_state['enemies'][0]['spell_slots']) == (
        100, {'1st': 0, '3rd': 0})
    terminal = await request(client, 'area-close-root', url + '/ai-turn', initial['host'], root)
    assert not terminal.get('pending_counterspell') and not terminal.get('reaction_prompt')
    assert [result['damage'] for result in terminal['target_results']] == [24, 12]
    assert [result['save']['d20'] for result in terminal['target_results']] == [4, 17]
    final = await request(client, 'area-close-rebuke', url + '/reaction', initial['host'], cast)
    assert final['reaction_effect']['enemy_absorption']['cancelled']
    assert rolls == paid_rolls
