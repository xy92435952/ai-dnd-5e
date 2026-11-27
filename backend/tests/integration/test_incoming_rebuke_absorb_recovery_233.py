"""Check recovery and transaction ownership for the ordinary Rebuke defense."""

from copy import deepcopy

import pytest

from services.ai_counterspell_service import identity
from services.combat_banishment_service import begin_banishment, is_banished
from services.combat_death_save_service import turn_token
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import add_counter_guest, refresh
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('mode', ['fault', 'departure'])
async def test_rebuke_absorb_retains_paid_injury_through_a_child_fault_or_departure(
        client, db_session, incoming_battle, recorded_dice, monkeypatch, mode):
    session, hero, combat, host, planner = incoming_battle
    hero.known_spells, hero.concentration, hero.equipment = ['Hellish Rebuke'], None, {}
    hero.spell_slots = {'1st': 2}
    enemy, = deepcopy(session.game_state['enemies'])
    enemy_id = enemy['id']
    enemy.update(multiattack=1, char_class='Wizard', equipment={}, known_spells=['Absorb Elements'],
        prepared_spells=['Absorb Elements'], spell_slots={'1st': 1})
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 4, 'y': 5}}
    observer, guest = await add_counter_guest(db_session, session, combat, hero, position=17)
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    rng, rolls = recorded_dice
    rng(d20=[12, 1], damage=[4, 3, 4])
    rolls.clear()
    token = turn_token(combat)
    attack = {'combat_id': combat.id, 'expected_turn_token': token}
    opening = await request(client, 'rebuke-fault-original', url + '/ai-turn', host, attack)
    for _ in range(2):
        copied = await request(client, 'rebuke-fault-prechoice-replay', url + '/ai-turn', host, attack)
        assert copied['reaction_prompt']['pending_reaction_id'] == opening['reaction_prompt']['pending_reaction_id']
        assert copied['attack_result'] == opening['attack_result'] and copied['damage'] == 4
    assert rolls == [(20, 12), (6, 4)] and planner.await_count == 1
    rebuke = {'combat_id': combat.id, 'character_id': hero.id, 'reaction_type': 'hellish_rebuke',
        'pending_reaction_id': opening['reaction_prompt']['pending_reaction_id'], 'spell_slot_level': 1}
    waiting = await request(client, 'rebuke-fault-pay', url + '/reaction', host, rebuke)
    assert waiting['pending_counterspell']
    board = await request(client, 'rebuke-fault-guest-board', url, guest)
    prompt = board['turn_states'][observer.id]['pending_spell_reaction']
    if mode == 'fault':
        reply = choice(observer, combat, prompt, 'counterspell', spell_slot_level=3)
        await refresh(db_session, session, combat)
        command_key = identity(str(combat.id), token)
        state = read_gameplay_state(session)
        fingerprint = state.adjudication.combat_commands[command_key].fingerprint
        state.adjudication.combat_commands[command_key].fingerprint = '0' * 64
        write_gameplay_state(session, state)
        await db_session.commit()
        await request(client, 'rebuke-fault-altered-weapon-receipt', url + '/reaction', guest, reply, status=409)
        await refresh(db_session, session)
        state = read_gameplay_state(session)
        state.adjudication.combat_commands[command_key].fingerprint = fingerprint
        write_gameplay_state(session, state)
        await db_session.commit()
        from services import hellish_rebuke_service as effects
        original_apply = effects.apply_paid_enemy_rebuke

        async def failed_apply(*args, **kwargs):
            await original_apply(*args, **kwargs)
            raise RuntimeError('rebuke absorb injury fault')

        monkeypatch.setattr(effects, 'apply_paid_enemy_rebuke', failed_apply)
        with pytest.raises(RuntimeError, match='rebuke absorb injury fault'):
            await client.post(url + '/reaction', headers=guest, json=reply)
        monkeypatch.setattr(effects, 'apply_paid_enemy_rebuke', original_apply)
        await refresh(db_session, session, combat, hero, observer)
        assert len(read_gameplay_state(session).adjudication.instant_counter_windows) == 1
        assert session.game_state['enemies'][0]['hp_current'] == 100 and observer.spell_slots == {'3rd': 1}
        assert hero.spell_slots == {'1st': 1} and session.game_state['enemies'][0]['spell_slots'] == {'1st': 0}
    else:
        reply = choice(observer, combat, prompt, 'decline')
        await refresh(db_session, session, combat, observer)
        observer.concentration = 'Banishment'
        await begin_banishment(db_session, session=session, combat=combat, caster_id=observer.id,
            target_ids=[enemy_id], spell_level=4, cast_id='paid-rebuke-absorber-departure')
        await db_session.commit()

    child = await request(client, 'rebuke-fault-answer', url + '/reaction', guest, reply)
    final = await request(client, 'rebuke-fault-final', url + '/reaction', host, rebuke)
    effect = final['reaction_effect']
    assert effect['damage_roll']['rolls'] == [3, 4] and effect['save']['d20'] == 1
    await refresh(db_session, session, hero, observer)
    enemy, = session.game_state['enemies']
    if mode == 'fault':
        assert enemy['hp_current'] == 93 and observer.spell_slots == {'3rd': 0}
        assert effect['enemy_absorption']['counterspelled']
    else:
        assert enemy['hp_current'] == 100 and is_banished(enemy)
        assert effect['enemy_absorption']['cancelled'] and observer.spell_slots == {'3rd': 1}
    assert hero.hp_current == 26 and hero.spell_slots == {'1st': 1} and enemy['spell_slots'] == {'1st': 0}
    assert await request(client, 'rebuke-fault-child-replay', url + '/reaction', guest, reply) == child
    assert rolls == [(20, 12), (6, 4), (10, 3), (10, 4), (20, 1)] and planner.await_count == 1
