"""Closing the real combat clock leaves an exact paid Thunderwave receipt."""
from copy import deepcopy

import pytest

from services.gameplay_domain import read_gameplay_state
from services.long_casting_clock_service import leave_combat_clock
from tests.integration.test_thunderwave_sequential_falls_245 import (
    FALL_DICE, command, delegated_cast, fall_choice, fall_prompt, ledger,
    second_authored_drop, thunder_ledge, upload_env,  # noqa: F401
)


@pytest.mark.integration
@pytest.mark.parametrize('thunder_ledge', ['counter_counter'], indirect=True)
async def test_ai_thunderwave_close_keeps_paid_injury_and_cancels_nested_feather_fall(
        client, db_session, thunder_ledge, monkeypatch):
    battle = thunder_ledge
    battle.queues[6].extend(roll for _, roll in FALL_DICE)
    path, parent, first, plan = await delegated_cast(client, db_session, battle, monkeypatch)
    assert first['pending_movement']
    offered = await fall_prompt(client, battle, battle.victim.id)
    declined = fall_choice(battle, offered, 'decline')
    await command(client, battle, '/reaction', battle.guest, declined)

    later = battle.enemies['later-guard']
    offered = await fall_prompt(client, battle, later)
    cast = fall_choice(battle, offered, 'feather_fall')
    paid = await command(client, battle, '/reaction', battle.guest, cast)
    assert paid['pending_counterspell'] and paid['pending_movement']
    await ledger.persisted(db_session, battle)
    paid_rolls, positions = list(battle.rolls), deepcopy(battle.combat.entity_positions)
    assert battle.victim.hp_current == 11 and 'prone' in battle.victim.conditions
    before_close = await ledger.replay_exact(client, battle, 'paid-ai-fall-before-clock-close', path,
        battle.host, parent)
    assert before_close['pending_counterspell']

    await leave_combat_clock(db_session, battle.session, battle.combat)
    await db_session.commit()
    closed = await ledger.persisted(db_session, battle)
    assert not read_gameplay_state(battle.session).adjudication.instant_counter_windows
    assert battle.combat.entity_positions == positions and battle.rolls == paid_rolls
    assert battle.victim.hp_current == 11 and battle.hero.spell_slots == {'1st': 2}
    assert battle.rescuer.spell_slots == {'1st': 1}
    for enemy in battle.session.game_state['enemies']:
        if enemy['id'] == later:
            assert enemy['hp_current'] == 88
        if enemy['id'] == battle.enemies['counter-mage']:
            assert enemy['spell_slots'].get('3rd', 0) == 0
    await db_session.refresh(battle.counterwizard)
    assert battle.counterwizard.spell_slots['3rd'] == 1

    terminal = await ledger.replay_exact(client, battle, 'paid-ai-fall-after-clock-close', path,
        battle.host, parent)
    assert terminal['combat_over'] and not terminal.get('reaction_prompt')
    assert not any(terminal.get(flag) for flag in ('pending_movement', 'pending_damage',
        'pending_defense', 'pending_counterspell', 'pending_save'))
    assert {key: value for key, value in terminal['dice_detail'].items() if key != 'target_results'} == {
        key: value for key, value in before_close['dice_detail'].items() if key != 'target_results'}
    ledger.assert_area_results(battle, terminal)
    assert terminal['entity_positions'] == before_close['entity_positions']
    closed_cast = await ledger.replay_exact(client, battle, 'paid-feather-fall-clock-close',
        '/reaction', battle.guest, cast)
    assert closed_cast['combat_over'] and not closed_cast.get('pending_counterspell')
    assert closed_cast['reaction_effect']['outcome'] == 'cancelled'
    assert closed_cast['reaction_effect']['feather_fall_descents'] == []
    earlier = await ledger.replay_exact(client, battle, 'prior-decline-clock-close',
        '/reaction', battle.guest, declined)
    assert earlier['combat_over'] and not earlier.get('pending_movement')
    assert await ledger.persisted(db_session, battle) == closed
    plan.assert_awaited_once()
