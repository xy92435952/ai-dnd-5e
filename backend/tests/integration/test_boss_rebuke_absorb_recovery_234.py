"""A boss Absorb child may only finish the original paid weapon action."""
from copy import deepcopy

import pytest

from services.combat_banishment_return_boss_service import FRAME as RETURN_FRAME
from services.combat_banishment_service import LEDGER_KEY
from services.combat_legendary_continuation_service import FRAME
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_legendary_defense_counterspell import (  # noqa: F401
    assert_boss_paid, battle, boss_kind, prepare_banished_traveler,
)
from tests.integration.test_boss_rebuke_enemy_absorb_234 import prepare_boss
from tests.integration.test_legendary_rebuke_counterspell import incoming_battle, legendary_battle, protection_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt, react
from tests.integration.test_movement_incoming_reactions import choice as hit_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_boss_absorb_rejects_changed_attack_and_rolls_back_injury_before_retry(
        client, db_session, battle, boss_window_intent, recorded_dice, monkeypatch):
    session, _, combat, headers, decision, ward = battle
    queue, rolls = recorded_dice
    root, rebuke, peer = await prepare_boss(client, db_session, battle, boss_window_intent, recorded_dice,
        queued_counter=True)
    url = f'/game/combat/{session.id}'
    boss_url = url + f'/{boss_kind(session)}-action'
    reaction_url = url + '/reaction'
    queue(d20=[1], damage=[3, 4])
    cast = await request(client, 'boss-absorb-fault-cast', reaction_url, headers, rebuke)
    assert cast['pending_counterspell']
    original_counter = choice(peer, combat, await prompt(client, session, peer, headers), 'decline')
    waiting = await request(client, 'boss-absorb-fault-waiting', reaction_url, headers, original_counter)
    assert waiting['pending_counterspell']
    reply = choice(peer, combat, await prompt(client, session, peer, headers), 'counterspell', spell_slot_level=3)
    for obj in (session, combat, ward, peer):
        await db_session.refresh(obj)
    state = read_gameplay_state(session)
    child, = state.adjudication.instant_counter_windows.values()
    boss_key = child.cast_state['rebuke']['boss_receipt']['key']
    receipt = state.adjudication.combat_commands[boss_key]
    original = deepcopy(receipt.response)
    receipt.response['dice_result']['attack']['d20'] = 2
    write_gameplay_state(session, state)
    await db_session.commit()
    await request(client, 'boss-absorb-fault-changed-attack', reaction_url, headers, reply, status=409)
    await db_session.refresh(session)
    await db_session.refresh(peer)
    assert peer.spell_slots == {'3rd': 1}
    assert session.game_state['enemies'][0]['hp_current'] == 100
    state = read_gameplay_state(session)
    state.adjudication.combat_commands[boss_key].response = original
    write_gameplay_state(session, state)
    await db_session.commit()

    from services import hellish_rebuke_service

    apply = hellish_rebuke_service.apply_paid_enemy_rebuke

    async def fail_after_injury(*args, **kwargs):
        await apply(*args, **kwargs)
        raise RuntimeError('boss absorb injury fault')

    with monkeypatch.context() as fault:
        fault.setattr(hellish_rebuke_service, 'apply_paid_enemy_rebuke', fail_after_injury)
        with pytest.raises(RuntimeError, match='boss absorb injury fault'):
            await client.post(reaction_url, headers=headers, json=reply)
    for obj in (session, combat, ward, peer):
        await db_session.refresh(obj)
    state = read_gameplay_state(session)
    assert state.adjudication.combat_commands[boss_key].response == original
    assert len(state.adjudication.instant_counter_windows) == 1
    assert not state.adjudication.combat_commands.get(f"reaction:{reply['pending_reaction_id']}")
    assert FRAME in combat.turn_states['enemy']
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 0}
    assert ward.hp_current == 24 and ward.spell_slots == {'1st': 1, '4th': 1}
    assert peer.spell_slots == {'3rd': 1}
    assert_boss_paid(session)

    answer = await request(client, 'boss-absorb-fault-retry', reaction_url, headers, reply)
    final = await request(client, 'boss-absorb-fault-root', boss_url, headers, root)
    saved = await request(client, 'boss-absorb-fault-rebuke', reaction_url, headers, rebuke)
    assert await request(client, 'boss-absorb-fault-reply-replay', reaction_url, headers, reply) == answer
    assert not final['pending_counterspell'] and not final['pending_save']
    assert final['total_damage'] == 6 and final['dice_result']['attack'] == original['dice_result']['attack']
    assert saved['reaction_effect']['damage_dealt'] == 7
    assert saved['reaction_effect']['enemy_absorption']['counterspelled']
    for obj in (session, combat, ward, peer):
        await db_session.refresh(obj)
    assert FRAME not in combat.turn_states['enemy']
    assert session.game_state['enemies'][0]['hp_current'] == 93 and peer.spell_slots == {'3rd': 0}
    assert ward.hp_current == 24 and ward.spell_slots == {'1st': 1, '4th': 1}
    assert_boss_paid(session)
    assert rolls == [(20, 18), (6, 6), (10, 3), (10, 4), (20, 1)] and decision.await_count == 0


@pytest.mark.integration
async def test_paid_boss_absorption_loss_of_concentration_resumes_return(client, db_session, battle,
        boss_window_intent, recorded_dice):
    session, _, combat, headers, decision, ward = battle
    queue, rolls = recorded_dice
    traveler = await prepare_banished_traveler(db_session, battle, caster_id='enemy')
    root, cast, peer = await prepare_boss(client, db_session, battle, boss_window_intent, recorded_dice,
        queued_counter=True)
    incoming = await react(client, session, headers, cast)
    assert incoming['pending_counterspell'] and rolls == [(20, 18), (6, 6)]
    earlier = choice(peer, combat, await prompt(client, session, peer, headers), 'decline')
    queue(d20=[1], damage=[3, 4])
    absorbed = await react(client, session, headers, earlier)
    assert absorbed['pending_counterspell']
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert combat.grid_data[RETURN_FRAME]['children'] == [absorbed['reaction_prompt']['pending_reaction_id']]
    assert traveler.id not in combat.entity_positions

    final_absorb = choice(peer, combat, await prompt(client, session, peer, headers), 'decline')
    queue(d20=[1, 1], damage=[4])
    waiting = await react(client, session, headers, final_absorb)
    assert waiting['pending_save'] and not waiting['pending_counterspell'], waiting
    assert waiting['reaction_effect']['damage_dealt'] == 3
    assert waiting['reaction_effect']['enemy_absorption']['counterspelled'] is False
    assert waiting['reaction_prompt']['reactor_character_id'] == traveler.id
    assert waiting['reaction_prompt']['trigger'] == 'failed_saving_throw'
    for body in (cast, earlier, final_absorb):
        replay = await react(client, session, headers, body)
        assert replay['reaction_prompt']['pending_reaction_id'] == waiting['reaction_prompt']['pending_reaction_id']

    hazard = hit_choice(traveler, combat, waiting['reaction_prompt'], 'decline')
    terminal = await react(client, session, headers, hazard)
    assert not terminal['pending_save']
    for body in (cast, earlier, final_absorb, hazard):
        replay = await react(client, session, headers, body)
        assert not replay['pending_save'] and not replay['pending_counterspell'] and replay['reaction_prompt'] is None
    for row in (session, combat, ward, traveler, peer):
        await db_session.refresh(row)
    assert ward.hp_current == 24 and ward.spell_slots == {'1st': 1, '4th': 1}
    assert traveler.hp_current == 56 and peer.spell_slots == {'3rd': 1}
    assert session.game_state['enemies'][0]['hp_current'] == 97
    assert combat.grid_data[LEDGER_KEY]['casts']['legendary-counter-return']['targets'][traveler.id]['return_event']['status'] == 'complete'
    assert not combat.grid_data.get(RETURN_FRAME) and not combat.turn_states['enemy'].get(FRAME)
    settled = await client.post(f'/game/combat/{session.id}/{boss_kind(session)}-action', headers=headers, json=root)
    assert settled.status_code == 200, settled.text
    output = settled.json()
    assert output['total_damage'] == 6 and output['dice_result']['attack']['d20'] == 18
    assert not output['pending_save'] and len(output['banishment_return']['hazards']) == 1
    assert rolls == [(20, 18), (6, 6), (10, 3), (10, 4), (20, 1), (20, 1), (6, 4), (20, 1)]
    assert_boss_paid(session)
    assert decision.await_count == 0
