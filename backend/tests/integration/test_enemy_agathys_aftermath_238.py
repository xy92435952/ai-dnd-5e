"""Native Shield and concentration handoffs for the same paid NPC attack."""
import pytest

from services.combat_turn_state_service import get_turn_state
from tests.integration.test_enemy_agathys_absorb_238 import configure_agathys, ai_command
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import add_counter_guest, guest_prompt, refresh
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_observed_armor_retaliation_then_original_indomitable_and_next_subattack(
        client, db_session, incoming_battle, recorded_dice):
    session, hero, combat, host, plan = incoming_battle
    enemy = configure_agathys(incoming_battle, attacks=2)
    hero.char_class, hero.level, hero.concentration = 'Fighter', 9, 'Bless'
    hero.class_resources = {**hero.class_resources, 'indomitable_remaining': 1}
    observer, guest = await add_counter_guest(db_session, session, combat, hero, position=16)
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[12, 1, 12], damage=[6, 4])
    url = f'/game/combat/{session.id}'
    original = ai_command(combat)

    opening = await request(client, 'armor-con-opening', url + '/ai-turn', host, original)
    assert opening['damage'] == 6 and opening['target_new_hp'] == 29 and opening['pending_counterspell']
    assert rolls == [(20, 12), (6, 6)]
    prompt = await guest_prompt(client, 'armor-con-observer', url, guest, observer, enemy['id'])
    decline = choice(observer, combat, prompt, 'decline')
    cold = await request(client, 'armor-con-observer-decline', url + '/reaction', guest, decline)
    assert cold['reaction_effect']['retaliation']['damage'] == 2 and cold['pending_save']
    assert rolls == [(20, 12), (6, 6), (20, 1)]
    assert await request(client, 'armor-con-observer-replay', url + '/reaction', guest, decline) == cold

    board = await request(client, 'armor-con-board', url, host)
    save = board['turn_states'][hero.id]['pending_indomitable']
    answer = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': save['pending_reaction_id'], 'target_id': hero.id}
    resolution = await request(client, 'armor-con-hero-decline', url + '/reaction', host, answer)
    con = resolution['concentration_check']
    assert con['broke'] and con['dc'] == 10 and con['d20'] == 1
    assert await request(client, 'armor-con-hero-replay', url + '/reaction', host, answer) == resolution
    final = await request(client, 'armor-con-second-attack', url + '/ai-turn', host, original)
    assert final['damage'] == 10 and final['target_new_hp'] == 25 and final['next_turn_index'] == 1
    assert final['attack_result']['d20'] == 12 and final['concentration_checks'] == [con]
    assert await request(client, 'armor-con-final-replay', url + '/ai-turn', host, original) == final
    await refresh(db_session, session, hero, combat)
    assert not hero.concentration and hero.class_resources['indomitable_remaining'] == 1
    assert session.game_state['enemies'][0]['hp_current'] == 98
    assert get_turn_state(combat, enemy['id'])['attacks_made'] == 2 and plan.await_count == 1
    assert rolls == [(20, 12), (6, 6), (20, 1), (20, 12), (6, 4)]


@pytest.mark.integration
async def test_successful_but_insufficient_shield_then_observed_armor_retaliation(
        client, db_session, incoming_battle, recorded_dice):
    session, hero, combat, host, plan = incoming_battle
    enemy = configure_agathys(incoming_battle)
    hero.known_spells = ['Shield']
    observer, guest = await add_counter_guest(db_session, session, combat, hero, position=16)
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[15], damage=[4])
    url = f'/game/combat/{session.id}'
    original = ai_command(combat)
    attack = await request(client, 'armor-shield-opening', url + '/ai-turn', host, original)
    payment = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'shield', 'spell_slot_level': 1,
        'pending_reaction_id': attack['reaction_prompt']['pending_reaction_id'], 'target_id': enemy['id']}
    shield_wait = await request(client, 'armor-shield-original-wait', url + '/reaction', host, payment)
    assert shield_wait['pending_counterspell'] and shield_wait['reaction_prompt'] is None
    shield_prompt = await guest_prompt(client, 'armor-before-shield-counter', url, guest, observer, hero.id)
    leave_shield = choice(observer, combat, shield_prompt, 'decline')
    shield = await request(client, 'armor-shield-resolved', url + '/reaction', guest, leave_shield)
    assert shield['pending_counterspell'] and shield['reaction_prompt']['retaliation_target_id'] == enemy['id']
    assert shield['reaction_effect']['incoming_attack']['damage'] == 4
    await refresh(db_session, hero)
    assert hero.spell_slots == {'1st': 2} and 'shield_spell' in hero.conditions

    prompt = await guest_prompt(client, 'armor-shield-observer', url, guest, observer, enemy['id'])
    response = choice(observer, combat, prompt, 'counterspell', spell_slot_level=3)
    cold = await request(client, 'armor-shield-counterspell', url + '/reaction', guest, response)
    assert cold['reaction_effect']['retaliation']['damage'] == 5
    replay = await request(client, 'armor-shield-original-replay', url + '/reaction', host, payment)
    assert not replay['pending_counterspell']
    assert replay['reaction_effect']['incoming_attack']['target_state']['retaliation']['damage'] == 5
    final = await request(client, 'armor-shield-finish-turn', url + '/ai-turn', host, original)
    assert final['attack_result']['d20'] == 15 and final['damage'] == 4 and final['next_turn_index'] == 1
    assert final['target_state']['retaliation']['target_new_hp'] == 95
    await refresh(db_session, session, hero, combat, observer)
    assert hero.class_resources['temporary_hp'] == 1 and hero.spell_slots == {'1st': 2}
    assert 'shield_spell' not in hero.conditions
    assert observer.spell_slots == {'3rd': 0}
    assert rolls == [(20, 15), (6, 4)] and plan.await_count == 1




@pytest.mark.integration
async def test_distinct_enemy_counterspells_observer_then_original_wearer_can_decline(
        client, db_session, incoming_battle, recorded_dice):
    session, hero, combat, host, plan = incoming_battle
    enemy = configure_agathys(incoming_battle)
    hero.known_spells = hero.prepared_spells = ['Counterspell']
    hero.spell_slots = {'3rd': 1}
    guard = {'id': 'guard', 'name': 'Countering guard', 'hp_current': 100, 'char_class': 'Wizard',
        'equipment': {}, 'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'],
        'spell_slots': {'3rd': 1}}
    session.game_state = {**session.game_state, 'enemies': [enemy, guard]}
    combat.entity_positions = {**combat.entity_positions, 'guard': {'x': 9, 'y': 5}}
    combat.turn_order = [combat.turn_order[0], {'character_id': 'guard', 'name': guard['name'], 'is_enemy': True},
        *combat.turn_order[1:]]
    observer, guest = await add_counter_guest(db_session, session, combat, hero, position=16)
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[12], damage=[4])
    url = f'/game/combat/{session.id}'
    original = ai_command(combat)

    first = await request(client, 'armor-nested-root', url + '/ai-turn', host, original)
    assert first['pending_counterspell']
    initial_host_choice = None
    if first.get('reaction_prompt'):
        initial_host_choice = choice(hero, combat, first['reaction_prompt'], 'decline')
        await request(client, 'armor-nested-first-wearer-decline', url + '/reaction', host, initial_host_choice)
    prompt = await guest_prompt(client, 'armor-nested-observer', url, guest, observer, enemy['id'])
    counter = choice(observer, combat, prompt, 'counterspell', spell_slot_level=3)
    waiting = await request(client, 'armor-nested-guest-counter', url + '/reaction', guest, counter)
    assert waiting['pending_counterspell'] and waiting['reaction_prompt'] is None
    assert await request(client, 'armor-nested-guest-wait-replay', url + '/reaction', guest, counter) == waiting
    await refresh(db_session, session, observer, hero, combat)
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 0}
    assert session.game_state['enemies'][1]['spell_slots'] == {'3rd': 0}
    assert observer.spell_slots == {'3rd': 0}
    root = await request(client, 'armor-nested-root-wait-replay', url + '/ai-turn', host, original)
    assert root['pending_counterspell'] and root['attack_result']['d20'] == 12
    assert root['reaction_prompt']['caster_id'] == 'guard'
    host_answer = choice(hero, combat, root['reaction_prompt'], 'decline')
    settled = await request(client, 'armor-nested-wearer-decline', url + '/reaction', host, host_answer)
    assert settled['reaction_effect']['retaliation']['damage'] == 2
    assert await request(client, 'armor-nested-wearer-choice-replay', url + '/reaction', host, host_answer) == settled
    child = await request(client, 'armor-nested-guest-final', url + '/reaction', guest, counter)
    assert child['reaction_effect']['retaliation']['damage'] == 2 and not child['pending_counterspell']
    assert await request(client, 'armor-nested-guest-final-replay', url + '/reaction', guest, counter) == child
    if initial_host_choice:
        old = await request(client, 'armor-nested-first-wearer-final', url + '/reaction', host, initial_host_choice)
        assert old['reaction_effect']['retaliation']['damage'] == 2 and not old['pending_counterspell']
    final = await request(client, 'armor-nested-final', url + '/ai-turn', host, original)
    assert final['damage'] == 4 and final['target_state']['retaliation']['damage'] == 2
    assert await request(client, 'armor-nested-final-replay', url + '/ai-turn', host, original) == final
    assert rolls == [(20, 12), (6, 4)] and plan.await_count == 1



@pytest.mark.integration
async def test_two_melee_retaliations_save_distinct_damage_and_original_ai_result(
        client, db_session, incoming_battle, recorded_dice):
    session, hero, combat, host, plan = incoming_battle
    configure_agathys(incoming_battle, attacks=2)
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[12, 12], damage=[2, 1])
    url = f'/game/combat/{session.id}/ai-turn'
    original = ai_command(combat)
    final = await request(client, 'armor-still-up-original', url, host, original)
    assert final['damage'] == 3 and final['next_turn_index'] == 1
    first = final['paid_armor_retaliation']
    last = final['target_state']['retaliation']
    assert first['target_new_hp'] == 98 and first['enemy_absorption']
    assert last['damage'] == 2 and last['target_new_hp'] == 96 and not last.get('enemy_absorption')
    assert await request(client, 'armor-still-up-replay', url, host, original) == final
    await refresh(db_session, hero, session)
    assert hero.hp_current == 30 and hero.class_resources['temporary_hp'] == 2
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 0}
    assert rolls == [(20, 12), (6, 2), (20, 12), (6, 1)] and plan.await_count == 1
