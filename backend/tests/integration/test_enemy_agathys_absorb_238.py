"""Native NPC weapon hits and the paid defense against fixed cold damage."""
from copy import deepcopy

import pytest

from services.ai_counterspell_service import identity
from services.combat_death_save_service import turn_token
from services.combat_temporary_hp_service import apply_armor_of_agathys_to_character
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import add_counter_guest, guest_prompt, refresh
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_movement_incoming_reactions import prepare as prepare_opportunity
from tests.integration.test_ready_incoming_reactions import prepare_ready
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


def configure_agathys(battle, *, funded=True, attacks=1):
    session, hero, combat, _, _ = battle
    hero.known_spells, hero.concentration, hero.equipment = [], None, {}
    apply_armor_of_agathys_to_character(hero, spell_level=1)
    enemy, = deepcopy(session.game_state['enemies'])
    enemy.update(multiattack=attacks, char_class='Wizard', equipment={}, known_spells=['Absorb Elements'],
        prepared_spells=['Absorb Elements'], spell_slots={'1st': int(funded)})
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    return enemy


def ai_command(combat):
    return {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}


def assert_original_hit(result):
    assert result['attack_result']['d20'] == 12 and result['damage'] == 4
    assert result['target_new_hp'] == 30


@pytest.mark.parametrize('mode,expected_hp,expected_slot', [
    ('automatic', 98, 0), ('exhausted', 95, 0), ('spent', 95, 1),
    ('resistant', 98, 1), ('ranged', 100, 1),
])
async def test_enemy_armor_retaliation_absorbs_only_when_reaction_is_available(
        client, db_session, incoming_battle, recorded_dice, mode, expected_hp, expected_slot):
    session, hero, combat, host, plan = incoming_battle
    enemy = configure_agathys(incoming_battle, funded=mode != 'exhausted')
    if mode == 'spent':
        save_turn_state(combat, enemy['id'], {**get_turn_state(combat, enemy['id']), 'reaction_used': True})
    if mode == 'resistant':
        enemy['resistances'] = ['cold']
    if mode == 'ranged':
        enemy['actions'] = [{'id': 'bolt', 'name': 'Bolt', 'type': 'Ranged Weapon Attack',
            'attack_bonus': 5, 'damage_dice': '1d6', 'damage_type': 'piercing',
            'range': 30}]
        combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 8, 'y': 5}}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()

    queue, rolls = recorded_dice
    queue(d20=[12], damage=[4])
    url = f'/game/combat/{session.id}/ai-turn'
    command = ai_command(combat)
    result = await request(client, f'agathys-automatic-{mode}', url, host, command)
    assert_original_hit(result)
    assert result['next_turn_index'] == 1
    await refresh(db_session, hero, session, combat)
    assert hero.hp_current == 30 and hero.class_resources['temporary_hp'] == 1
    assert rolls == [(20, 12), (6, 4)] and plan.await_count == 1
    settled = session.game_state['enemies'][0]
    assert (settled['hp_current'], settled['spell_slots']) == (expected_hp, {'1st': expected_slot}), settled
    assert bool(get_turn_state(combat, enemy['id'])['reaction_used']) is (mode in {'automatic', 'spent'})
    retaliation = (result.get('target_state') or {}).get('retaliation')
    if mode == 'ranged':
        assert not retaliation
    else:
        assert retaliation['base_damage'] == 5 and retaliation['damage'] == 100 - expected_hp


async def test_enemy_fixed_cold_survives_hit_that_depletes_armor_without_retriggering(
        client, db_session, incoming_battle, recorded_dice):
    session, hero, combat, host, plan = incoming_battle
    configure_agathys(incoming_battle, attacks=2)
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[12, 12], damage=[6, 4])
    reply = await request(client, 'agathys-depleted', f'/game/combat/{session.id}/ai-turn', host, ai_command(combat))
    assert reply['damage'] == 10 and reply['next_turn_index'] == 1
    await refresh(db_session, session, hero, combat)
    enemy = session.game_state['enemies'][0]
    assert enemy['hp_current'] == 98 and enemy['spell_slots'] == {'1st': 0}
    assert hero.hp_current == 25 and not hero.class_resources.get('temporary_hp')
    assert not hero.class_resources.get('armor_of_agathys_active')
    assert 'armor_of_agathys' not in hero.conditions
    assert rolls == [(20, 12), (6, 6), (20, 12), (6, 4)] and plan.await_count == 1
    assert get_turn_state(combat, enemy['id'])['attacks_made'] == 2


@pytest.mark.parametrize('mode', ['decline-counter', 'counter-absorb', 'counter-after-shield-decline'])
async def test_enemy_paid_agathys_counter_preserves_original_melee_and_receipts(
        client, db_session, incoming_battle, recorded_dice, monkeypatch, mode):
    session, hero, combat, host, plan = incoming_battle
    enemy = configure_agathys(incoming_battle)
    if mode == 'counter-after-shield-decline':
        hero.known_spells = ['Shield']
    observer, guest = await add_counter_guest(db_session, session, combat, hero, position=16)
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[12], damage=[4])
    url = f'/game/combat/{session.id}'
    label = f'agathys-{mode}'
    attack = ai_command(combat)
    first = await request(client, label + '-attack', url + '/ai-turn', host, attack)
    hero_choice = None
    if mode == 'counter-after-shield-decline':
        assert first['reaction_prompt']['resolution_stage'] == 'before_damage'
        assert first['damage'] == 0 and first['target_new_hp'] == 30
        hero_choice = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'decline',
            'pending_reaction_id': first['reaction_prompt']['pending_reaction_id'], 'target_id': enemy['id']}
        opening = await request(client, label + '-shield-decline', url + '/reaction', host, hero_choice)
    else:
        assert_original_hit(first)
        opening = first
    assert opening['pending_counterspell'] and opening.get('reaction_prompt') is None
    await refresh(db_session, session, hero, combat, observer)
    enemy_live = session.game_state['enemies'][0]
    assert enemy_live['hp_current'] == 100 and enemy_live['spell_slots'] == {'1st': 0}
    assert hero.hp_current == 30 and hero.class_resources['temporary_hp'] == 1
    assert hero.spell_slots == {'1st': 3} and observer.spell_slots == {'3rd': 1}
    assert get_turn_state(combat, enemy['id'])['reaction_used']
    assert get_turn_state(combat, enemy['id'])['attacks_made'] == 1
    assert len(read_gameplay_state(session).adjudication.instant_counter_windows) == 1
    assert rolls == [(20, 12), (6, 4)] and plan.await_count == 1

    prompt = await guest_prompt(client, label + '-guest-board', url, guest, observer, enemy['id'])
    assert prompt['enemy_agathys_absorb_counterspell']
    masked = await request(client, label + '-host-board', url, host)
    assert (masked['turn_states'].get(observer.id) or {}).get('pending_spell_reaction') is None
    waiting = await request(client, label + '-attack-wait-replay', url + '/ai-turn', host, attack)
    assert_original_hit(waiting)
    assert waiting['pending_counterspell'] and waiting['reaction_prompt'] is None
    if hero_choice:
        assert await request(client, label + '-shield-wait-replay', url + '/reaction', host, hero_choice) == opening

    countered = mode != 'decline-counter'
    response = choice(observer, combat, prompt, 'counterspell', spell_slot_level=3) if countered else (
        choice(observer, combat, prompt, 'decline'))
    await request(client, label + '-wrong-actor', url + '/reaction', host, response, status=403)
    await request(client, label + '-wrong-target', url + '/reaction', guest,
                  {**response, 'target_id': hero.id}, status=409)
    if mode == 'counter-absorb':
        await refresh(db_session, session)
        stored = read_gameplay_state(session)
        key = identity(combat.id, attack['expected_turn_token'])
        receipt = stored.adjudication.combat_commands[key]
        original_attack = deepcopy(receipt.response['attack_result'])
        receipt.response['attack_result']['d20'] = 20
        write_gameplay_state(session, stored)
        await db_session.commit()
        await request(client, label + '-tampered-paid-attack', url + '/reaction', guest, response, status=409)
        await refresh(db_session, session, observer)
        assert session.game_state['enemies'][0]['hp_current'] == 100
        assert observer.spell_slots == {'3rd': 1} and rolls == [(20, 12), (6, 4)]
        stored = read_gameplay_state(session)
        stored.adjudication.combat_commands[key].response['attack_result'] = original_attack
        write_gameplay_state(session, stored)
        await db_session.commit()
        from services import state_revision_service

        async def fail_after_receipt(db, changed_session, **_):
            assert changed_session.game_state['enemies'][0]['hp_current'] == 95
            receipts = read_gameplay_state(changed_session).adjudication.combat_commands
            assert receipts[f"reaction:{response['pending_reaction_id']}"]
            raise RuntimeError('fixed cold terminal receipt rolled back')

        with monkeypatch.context() as fault:
            fault.setattr(state_revision_service, 'commit_revisioned', fail_after_receipt)
            with pytest.raises(RuntimeError, match='fixed cold terminal receipt rolled back'):
                await client.post(url + '/reaction', headers=guest, json=response)
        await refresh(db_session, session, combat, hero, observer)
        assert session.game_state['enemies'][0]['hp_current'] == 100
        assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 0}
        assert observer.spell_slots == {'3rd': 1} and hero.class_resources['temporary_hp'] == 1
        assert await request(client, label + '-after-rollback', url + '/ai-turn', host, attack) == waiting
    resolved = await request(client, label + '-resolve', url + '/reaction', guest, response)
    assert not resolved.get('pending_counterspell')
    retaliation = resolved['reaction_effect']['retaliation']
    absorb = resolved['reaction_effect']['absorb_elements']
    expected_damage = 5 if countered else 2
    assert retaliation['base_damage'] == 5 and retaliation['damage'] == expected_damage
    assert retaliation['target_id'] == enemy['id'] and retaliation['target_new_hp'] == 100 - expected_damage
    assert absorb['damage_type'] == 'cold' and absorb['counterspelled'] is countered
    assert await request(client, label + '-counter-exact-replay', url + '/reaction', guest, response) == resolved
    if hero_choice:
        parent = await request(client, label + '-shield-terminal-replay', url + '/reaction', host, hero_choice)
        assert not parent.get('pending_counterspell')
        assert parent['reaction_effect']['incoming_attack']['target_state']['retaliation']['damage'] == expected_damage

    final = await request(client, label + '-complete-original-attack', url + '/ai-turn', host, attack)
    assert_original_hit(final)
    assert final['next_turn_index'] == 1 and not final.get('pending_counterspell')
    assert final['target_state']['retaliation']['damage'] == expected_damage
    assert await request(client, label + '-attack-exact-replay', url + '/ai-turn', host, attack) == final
    await refresh(db_session, session, hero, combat, observer)
    enemy_live = session.game_state['enemies'][0]
    assert enemy_live['hp_current'] == 100 - expected_damage and enemy_live['spell_slots'] == {'1st': 0}
    assert ('cold_resistance' in enemy_live['conditions']) is not countered
    assert hero.hp_current == 30 and hero.class_resources['temporary_hp'] == 1
    assert hero.spell_slots == {'1st': 3} and observer.spell_slots == {'3rd': int(not countered)}
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert rolls == [(20, 12), (6, 4)] and plan.await_count == 1


@pytest.mark.parametrize('trigger', ['opportunity', 'ready'])
async def test_enemy_weapon_reaction_cannot_spend_second_reaction_on_agathys(
        client, db_session, incoming_battle, recorded_dice, trigger):
    session, hero, combat, host, plan = incoming_battle
    prepare = prepare_ready if trigger == 'ready' else prepare_opportunity
    move = await prepare(db_session, incoming_battle)
    enemy = configure_agathys(incoming_battle)
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[19], damage=[4])
    url = f'/game/combat/{session.id}'
    label = f'agathys-{trigger}'
    opening = await request(client, label + '-move', url + '/move', host, move)
    assert opening['pending_movement'] and opening['reaction_prompt']['attacker_id'] == enemy['id']
    answer = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': opening['reaction_prompt']['pending_reaction_id'], 'target_id': enemy['id']}
    result = await request(client, label + '-decline', url + '/reaction', host, answer)
    assert not result['pending_movement'] and not result.get('pending_counterspell')
    moved = result['movement_result']
    assert moved['entity_positions'][hero.id] == {'x': 6 if trigger == 'ready' else 8, 'y': 5}
    paid = moved['ready_action_results'] if trigger == 'ready' else moved['opportunity_attacks']
    assert len(paid) == 1 and paid[0]['attack_result']['d20'] == 19
    assert await request(client, label + '-move-replay', url + '/move', host, move) == moved
    assert await request(client, label + '-decline-replay', url + '/reaction', host, answer) == result
    await refresh(db_session, session, hero, combat)
    assert hero.hp_current == 30 and hero.class_resources['temporary_hp'] == 1
    after = session.game_state['enemies'][0]
    assert after['hp_current'] == 95 and after['spell_slots'] == {'1st': 1}
    assert get_turn_state(combat, enemy['id'])['reaction_used']
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert rolls == [(20, 19), (6, 4)] and plan.await_count == 0


async def test_enemy_nested_agathys_counter_resumes_remaining_paid_multiattack(
        client, db_session, incoming_battle, recorded_dice):
    session, hero, combat, host, plan = incoming_battle
    enemy = configure_agathys(incoming_battle, attacks=2)
    hero.known_spells = hero.prepared_spells = ['Counterspell']
    hero.spell_slots = {'3rd': 1}
    guard = {'id': 'guard', 'name': 'Countering guard', 'hp_current': 100, 'char_class': 'Wizard',
        'equipment': {}, 'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'],
        'spell_slots': {'3rd': 1}}
    session.game_state = {**session.game_state, 'enemies': [enemy, guard]}
    combat.entity_positions = {**combat.entity_positions, 'guard': {'x': 10, 'y': 6}}
    observer, guest = await add_counter_guest(db_session, session, combat, hero, position=16)
    attacker_turn, hero_turn, observer_turn = combat.turn_order
    combat.turn_order = [attacker_turn, observer_turn,
        {'character_id': guard['id'], 'name': guard['name'], 'is_enemy': True}, hero_turn]
    attack = ai_command(combat)
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[12, 13], damage=[6, 4])
    url = f'/game/combat/{session.id}'
    first = await request(client, 'agathys-nested-weapon', url + '/ai-turn', host, attack)
    assert first['pending_counterspell'] and first['damage'] == 6 and first['target_new_hp'] == 29
    assert first['attack_result']['d20'] == 12 and rolls == [(20, 12), (6, 6)]
    await refresh(db_session, session, combat, hero)
    assert not hero.class_resources.get('temporary_hp') and not hero.class_resources.get('armor_of_agathys_active')
    assert get_turn_state(combat, enemy['id'])['attacks_made'] == 1

    prompt = await guest_prompt(client, 'agathys-nested-guest', url, guest, observer, enemy['id'])
    child = choice(observer, combat, prompt, 'counterspell', spell_slot_level=3)
    waiting = await request(client, 'agathys-nested-child', url + '/reaction', guest, child)
    assert waiting['pending_counterspell'] and waiting.get('reaction_prompt') is None
    await refresh(db_session, session, observer)
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert session.game_state['enemies'][1]['spell_slots'] == {'3rd': 0}
    assert observer.spell_slots == {'3rd': 0}
    board = await request(client, 'agathys-nested-host', url, host)
    next_prompt = board['turn_states'][hero.id]['pending_spell_reaction']
    assert next_prompt['caster_id'] == guard['id'] and next_prompt['spell_level'] == 3
    assert next_prompt['enemy_agathys_absorb_counterspell']
    answer = choice(hero, combat, next_prompt, 'counterspell', spell_slot_level=3)
    await request(client, 'agathys-nested-wrong-owner', url + '/reaction', guest, answer, status=403)
    terminal = await request(client, 'agathys-nested-close', url + '/reaction', host, answer)
    assert not terminal['pending_counterspell']
    assert rolls == [(20, 12), (6, 6)]
    reflect = terminal['reaction_effect']['retaliation']
    absorb = terminal['reaction_effect']['absorb_elements']
    assert reflect['base_damage'] == 5 and reflect['damage'] == 5 and reflect['target_new_hp'] == 95
    assert any(event['kind'] == 'countered' and event['caster_id'] == guard['id']
        for event in absorb['counterspell_events'])
    assert await request(client, 'agathys-nested-host-replay', url + '/reaction', host, answer) == terminal
    child_terminal = await request(client, 'agathys-nested-child-terminal', url + '/reaction', guest, child)
    assert child_terminal['reaction_effect']['retaliation'] == reflect and not child_terminal['pending_counterspell']
    assert await request(client, 'agathys-nested-child-replay', url + '/reaction', guest, child) == child_terminal

    final = await request(client, 'agathys-nested-resume-weapon', url + '/ai-turn', host, attack)
    assert final['attack_result']['d20'] == 12 and final['damage'] == 10 and final['target_new_hp'] == 25
    assert final['next_turn_index'] == 1 and not final.get('pending_counterspell')
    assert await request(client, 'agathys-nested-weapon-replay', url + '/ai-turn', host, attack) == final
    await refresh(db_session, session, combat, hero)
    assert hero.hp_current == 25 and hero.spell_slots == {'3rd': 0}
    assert session.game_state['enemies'][0]['hp_current'] == 95
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 0}
    assert get_turn_state(combat, enemy['id'])['attacks_made'] == 2
    assert rolls == [(20, 12), (6, 6), (20, 13), (6, 4)] and plan.await_count == 1
