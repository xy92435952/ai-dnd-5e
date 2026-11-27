"""Real legendary and lair weapon attacks keep both paid spell continuations."""

from copy import deepcopy

import pytest

from services.combat_legendary_continuation_service import FRAME
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import refresh
from tests.integration.test_legendary_defense_counterspell import assert_boss_paid, battle, boss_kind  # noqa: F401
from tests.integration.test_legendary_rebuke_counterspell import begin, incoming_battle, legendary_battle, protection_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt, react
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


async def prepare_boss(client, db, fixture, intent, recorded_dice, *, queued_counter, eligible=True):
    session, _, combat, headers, _, ward = fixture
    queue, rolls = recorded_dice
    root, _, cast, peer = await begin(client, db, fixture, intent, queue, guarded=False, cast_now=False)
    assert rolls == [(20, 18), (6, 6)]
    enemy, extra = deepcopy(session.game_state['enemies'])
    enemy.update(char_class='Wizard', known_spells=['Absorb Elements'], prepared_spells=['Absorb Elements'],
                 equipment={}, spell_slots={'1st': int(eligible)})
    extra.update(known_spells=[], prepared_spells=[], spell_slots={})
    peer.spell_slots = {'3rd': 1}
    if not queued_counter:
        peer.known_spells, peer.prepared_spells = [], []
    session.game_state = {**session.game_state, 'enemies': [enemy, extra]}
    await db.commit()
    cast['spell_slot_level'] = 1
    assert combat.turn_states[enemy['id']][FRAME]['phase'] == 'effects'
    assert not get_turn_state(combat, enemy['id']).get('reaction_used')
    assert ward.hp_current == 24 and ward.spell_slots == {'1st': 2, '4th': 1}
    assert_boss_paid(session)
    return root, cast, peer


@pytest.mark.parametrize('mode,save_face,damage', [
    ('automatic', 1, 3),
    ('exhausted', 1, 7),
    ('decline-both', 20, 1),
    ('counter-absorb', 1, 7),
    ('second-counter', 1, 7),
])
async def test_boss_weapon_rebuke_keeps_its_root_through_enemy_absorb(
        client, db_session, battle, boss_window_intent, recorded_dice, mode, save_face, damage):
    session, guard, combat, headers, decision, ward = battle
    has_counter = mode in {'decline-both', 'counter-absorb', 'second-counter'}
    counters_absorb = mode in {'counter-absorb', 'second-counter'}
    expect_absorb = mode != 'exhausted'
    root, cast, peer = await prepare_boss(client, db_session, battle, boss_window_intent, recorded_dice,
        queued_counter=has_counter, eligible=expect_absorb)
    observers = (peer,) if has_counter else ()
    if mode == 'second-counter':
        guard.char_class, guard.subclass, guard.level = 'Wizard', None, 5
        guard.known_spells = guard.prepared_spells = ['Counterspell']
        guard.spell_slots = {'3rd': 1}
        await db_session.commit()
        observers = guard, peer
    kind = boss_kind(session)
    label = f'{kind}-rebuke-absorb-{mode}'
    url = f'/game/combat/{session.id}'
    boss_url = url + f'/{kind}-action'
    queue, rolls = recorded_dice
    attack_dice = [(20, 18), (6, 6)]
    expected_dice = [*attack_dice, (10, 3), (10, 4), (20, save_face)]
    opening = await request(client, label + '-root-initial-replay', boss_url, headers, root)
    assert opening['total_damage'] == 6 and opening['dice_result']['attack']['d20'] == 18
    assert opening['target_new_hp'] == 24 and opening['reaction_prompt']['resolution_stage'] == 'after_damage'
    queue(d20=[save_face], damage=[3, 4])
    response = await request(client, label + '-cast-rebuke', url + '/reaction', headers, cast)

    prior = []
    for index, observer in enumerate(observers):
        assert response['pending_counterspell'] and rolls == attack_dice
        first_prompt = await prompt(client, session, observer, headers)
        assert first_prompt['caster_id'] == ward.id and first_prompt['spell_level'] == 1
        decline = choice(observer, combat, first_prompt, 'decline')
        prior.append(decline)
        response = await request(client, f'{label}-decline-rebuke-counter-{index}', url + '/reaction', headers, decline)

    await refresh(db_session, session, combat, ward, peer)
    enemy = session.game_state['enemies'][0]
    assert rolls == expected_dice and ward.hp_current == 24 and ward.spell_slots == {'1st': 1, '4th': 1}
    assert enemy['spell_slots'] == {'1st': 0}, {'hp': enemy['hp_current'], 'slots': enemy['spell_slots']}
    assert bool(get_turn_state(combat, enemy['id']).get('reaction_used')) is expect_absorb
    assert_boss_paid(session)

    if has_counter:
        assert response['pending_counterspell'] and enemy['hp_current'] == 100
        assert combat.turn_states[enemy['id']][FRAME]['phase'] == 'effects'
        assert peer.spell_slots == {'3rd': 1} and not get_turn_state(combat, peer.id).get('reaction_used')
        assert len(read_gameplay_state(session).adjudication.instant_counter_windows) == 1
        if mode == 'second-counter':
            first_defense = await prompt(client, session, guard, headers)
            assert first_defense['caster_id'] == enemy['id']
            declined = choice(guard, combat, first_defense, 'decline')
            waiting_next = await request(client, label + '-first-absorb-decline', url + '/reaction', headers, declined)
            assert waiting_next['pending_counterspell'] and rolls == expected_dice
            prior.append(declined)
        defense_prompt = await prompt(client, session, peer, headers)
        assert defense_prompt['caster_id'] == enemy['id'] and defense_prompt['spell_level'] == 1
        assert defense_prompt['pending_reaction_id'] not in {body['pending_reaction_id'] for body in prior}
        waiting_root = await request(client, label + '-root-waiting-replay', boss_url, headers, root)
        assert waiting_root['pending_counterspell'] and waiting_root['dice_result']['attack'] == opening['dice_result']['attack']
        assert waiting_root['reaction_prompt']['pending_reaction_id'] == defense_prompt['pending_reaction_id']
        waiting_rebuke = await react(client, session, headers, cast)
        assert waiting_rebuke['pending_counterspell'] and not waiting_rebuke['reaction_resolved']
        assert waiting_rebuke['reaction_prompt']['pending_reaction_id'] == defense_prompt['pending_reaction_id']
        reply = (choice(peer, combat, defense_prompt, 'counterspell', spell_slot_level=3)
                 if counters_absorb else choice(peer, combat, defense_prompt, 'decline'))
        child = await request(client, label + '-settle-absorb', url + '/reaction', headers, reply)
        if mode == 'second-counter':
            assert child['pending_counterspell'] and rolls == expected_dice
            counter_prompt = await prompt(client, session, guard, headers)
            assert counter_prompt['caster_id'] == peer.id and counter_prompt['spell_level'] == 3
            final_decline = choice(guard, combat, counter_prompt, 'decline')
            child = await react(client, session, headers, final_decline)
            assert await react(client, session, headers, final_decline) == child
            assert not (await react(client, session, headers, reply))['pending_counterspell']
        else:
            assert await react(client, session, headers, reply) == child
        assert not child['pending_counterspell'] and not child['pending_save']
        for body in prior:
            earlier = await react(client, session, headers, body)
            assert not earlier['pending_counterspell'] and earlier['reaction_effect']['damage_dealt'] == damage

    final = await request(client, label + '-rebuke-terminal', url + '/reaction', headers, cast)
    effect = final['reaction_effect']
    assert not final['pending_counterspell'] and not final['pending_save'] and final['reaction_resolved']
    assert effect['damage_roll']['rolls'] == [3, 4] and effect['save']['d20'] == save_face
    assert effect['damage_dealt'] == damage and effect['target_id'] == enemy['id']
    assert effect['damage_before_resistance'] == (3 if save_face == 20 else 7)
    if expect_absorb:
        defense = effect['enemy_absorption']
        assert defense['target_id'] == enemy['id'] and defense['slot_used'] == '1st'
        assert defense['damage_type'] == 'fire' and defense['counterspelled'] is counters_absorb
    else:
        assert 'enemy_absorption' not in effect
    assert await react(client, session, headers, cast) == final
    terminal = await request(client, label + '-root-terminal', boss_url, headers, root)
    assert not terminal['pending_counterspell'] and not terminal['pending_save'] and not terminal['reaction_prompt']
    assert terminal['total_damage'] == 6 and terminal['target_new_hp'] == 24
    assert terminal['dice_result']['attack'] == opening['dice_result']['attack']
    assert await request(client, label + '-root-terminal-replay', boss_url, headers, root) == terminal

    await refresh(db_session, session, combat, ward, peer)
    enemy = session.game_state['enemies'][0]
    assert enemy['hp_current'] == 100 - damage and enemy['spell_slots'] == {'1st': 0}
    assert ('fire_resistance' in enemy['conditions']) is (expect_absorb and not counters_absorb)
    assert ward.hp_current == 24 and ward.spell_slots == {'1st': 1, '4th': 1}
    assert peer.spell_slots == {'3rd': int(not counters_absorb)}
    if mode == 'second-counter':
        await db_session.refresh(guard)
        assert guard.spell_slots == {'3rd': 1} and not get_turn_state(combat, guard.id).get('reaction_used')
    assert_boss_paid(session)
    assert FRAME not in combat.turn_states[enemy['id']]
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert rolls == expected_dice and decision.await_count == 0
    capture(label + '-facts', {'boss_damage': terminal['total_damage'], 'boss_dice': terminal['dice_result'],
        'rebuke_damage': damage, 'rebuke_save': effect['save'], 'enemy_hp': enemy['hp_current'],
        'enemy_slots': enemy['spell_slots'], 'ward_hp': ward.hp_current, 'ward_slots': ward.spell_slots,
        'peer_slots': peer.spell_slots, 'all_dice': rolls})
