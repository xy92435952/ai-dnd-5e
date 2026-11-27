"""A failed absorption continuation preserves the already paid AI damage."""
from copy import deepcopy

import pytest

from services.gameplay_domain import read_gameplay_state
from tests.integration.test_ai_rebuke_enemy_absorb_235 import (
    incoming_battle, prepare_ray_chain, prepare_return_chain, recorded_dice,
    shield_battle, spell_battle,
)
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import guest_prompt, refresh
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request

pytestmark = pytest.mark.integration


async def test_return_weapon_absorb_fault_keeps_original_attack(
        client, db_session, recorded_dice, incoming_battle, monkeypatch):
    session, hero, combat, headers, _ = incoming_battle
    chain = await prepare_return_chain(client, db_session, incoming_battle, recorded_dice, observer=True)
    await check_recovery(client, db_session, session, hero, combat, headers, chain, recorded_dice,
        monkeypatch, family='return')


async def test_scorching_ray_absorb_fault_keeps_original_first_ray(
        client, db_session, recorded_dice, shield_battle, combat_turn_intent, monkeypatch):
    session, _, combat, headers, _, hero = shield_battle
    chain = await prepare_ray_chain(client, db_session, shield_battle, combat_turn_intent, recorded_dice,
        monkeypatch, observer=True)
    await check_recovery(client, db_session, session, hero, combat, headers, chain, recorded_dice,
        monkeypatch, family='ray')


async def start_held_absorb(client, session, hero, combat, headers, chain, recorded_dice, *, label):
    url, root, cast, peer, initial = chain
    reaction_url = url + '/reaction'
    source, guest = initial['source'], initial['guest_headers']
    queue, rolls = recorded_dice
    queue(d20=[1, 15, 15], damage=[3, 4, 5])
    await request(client, label + '-cast', reaction_url, headers, cast)
    first_prompt = await guest_prompt(client, label + '-first', url, guest, peer, hero.id)
    await request(client, label + '-decline', reaction_url, guest, choice(peer, combat, first_prompt, 'decline'))
    prompt = await guest_prompt(client, label + '-absorber', url, guest, peer, source)
    reply = choice(peer, combat, prompt, 'counterspell', spell_slot_level=3)
    assert rolls == [*initial['rolls'], (10, 3), (10, 4), (20, 1)]
    return url, root, cast, peer, initial, guest, reply


async def check_recovery(client, db, session, hero, combat, headers, chain, recorded_dice, monkeypatch, *, family):
    from services import hellish_rebuke_service

    label = f'{family}-rebuke-absorb-fault'
    url, root, cast, peer, initial, guest, reply = await start_held_absorb(
        client, session, hero, combat, headers, chain, recorded_dice, label=label)
    reaction_url = url + '/reaction'
    root_url = url + '/ai-turn'
    queue, rolls = recorded_dice
    await refresh(db, session, combat, hero, peer)
    before = deepcopy(session.game_state)
    before_states = deepcopy(combat.turn_states)
    before_hp = hero.hp_current
    before_rolls = list(rolls)
    apply = hellish_rebuke_service.apply_paid_enemy_rebuke

    async def fail_after_injury(*args, **kwargs):
        await apply(*args, **kwargs)
        raise RuntimeError('AI Rebuke damage rollback')

    with monkeypatch.context() as fail:
        fail.setattr(hellish_rebuke_service, 'apply_paid_enemy_rebuke', fail_after_injury)
        with pytest.raises(RuntimeError, match='AI Rebuke damage rollback'):
            await client.post(reaction_url, headers=guest, json=reply)
    await refresh(db, session, combat, hero, peer)
    assert session.game_state == before and combat.turn_states == before_states
    assert hero.hp_current == before_hp and peer.spell_slots == {'3rd': 1}
    assert rolls == before_rolls
    receipts = read_gameplay_state(session).adjudication.combat_commands
    assert not receipts.get(f"reaction:{reply['pending_reaction_id']}")

    answer = await request(client, label + '-retry', reaction_url, guest, reply)
    assert answer['reaction_effect']['damage_dealt'] == 7
    assert answer['reaction_effect']['enemy_absorption']['counterspelled']
    if family == 'return':
        assert rolls == before_rolls
        queue(d20=[15], damage=[4])
    final = await request(client, label + '-root', root_url, headers, root)
    assert not final.get('pending_counterspell')
    assert await request(client, label + '-root-replay', root_url, headers, root) == final
    a = await request(client, label + '-terminal-choice', reaction_url, guest, reply)
    assert await request(client, label + '-choice-replay', reaction_url, guest, reply) == a
    await refresh(db, session, combat, hero, peer)
    assert peer.spell_slots == {'3rd': 0}
    assert session.game_state['enemies'][0]['hp_current'] == 93
    assert hero.hp_current == (20 if family == 'return' else 70)
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert initial['decision'].await_count == 1


async def test_closing_combat_keeps_paid_first_ray_and_discards_unused_rays(
        client, db_session, recorded_dice, shield_battle, combat_turn_intent, monkeypatch):
    from services.long_casting_clock_service import leave_combat_clock

    session, _, combat, headers, _, hero = shield_battle
    chain = await prepare_ray_chain(client, db_session, shield_battle, combat_turn_intent, recorded_dice,
        monkeypatch, observer=True)
    url, root, cast, peer, initial, guest, reply = await start_held_absorb(
        client, session, hero, combat, headers, chain, recorded_dice, label='ray-rebuke-absorb-close')
    await refresh(db_session, session, combat, hero, peer)
    rolls = recorded_dice[1]
    paid_rolls = list(rolls)
    await leave_combat_clock(db_session, session, combat)
    await db_session.commit()
    await refresh(db_session, session, combat, hero, peer)
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert hero.hp_current == 90 and hero.spell_slots['1st'] == 2
    enemy, = session.game_state['enemies']
    assert enemy['hp_current'] == 100 and enemy['spell_slots'] == {'1st': 0, '2nd': 1}
    assert peer.spell_slots == {'3rd': 1} and rolls == paid_rolls
    terminal = await request(client, 'ray-close-root-replay', url + '/ai-turn', headers, root)
    assert not terminal.get('pending_counterspell') and not terminal.get('reaction_prompt')
    assert terminal['damage'] == 10
    rebuke = await request(client, 'ray-close-rebuke-replay', url + '/reaction', headers, cast)
    assert rebuke['reaction_effect']['enemy_absorption']['cancelled']
    assert paid_rolls == rolls and initial['decision'].await_count == 1
