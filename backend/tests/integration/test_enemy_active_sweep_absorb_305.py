"""Native Sweeping Attack preserves the primary hit while the secondary pays Absorb Elements."""
from copy import deepcopy
import json

import pytest

from services import instant_counterspell_service
from services.combat_banishment_service import begin_banishment, is_banished
from services.combat_command_service import combat_receipt
from services.combat_turn_state_service import get_turn_state
from services.enemy_absorb_elements_service import enemy_absorb_payment_choice
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_battle_master_sweeping import sweeping_battle  # noqa: F401
from tests.integration.test_enemy_shield_187 import snapshot
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import add_counter_guest
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration
ROLLS = [(20, 15), (8, 6), (8, 5)]


def enemies_by_id(session):
    return {row['id']: row for row in session.game_state['enemies']}


@pytest.mark.parametrize('mode', [
    'empty-slot', 'automatic', 'decline', 'counterspell', 'counter-counter', 'stale-root', 'child-receipt-fault',
    'both-paid', 'secondary-departs',
])
async def test_active_sweeping_enemy_absorb_keeps_both_hits_and_original_receipts(client, db_session, sweeping_battle,
        recorded_dice, monkeypatch, mode):
    session, combat, hero, host, attack_command, _ = sweeping_battle
    url = f'/game/combat/{session.id}'
    hero.equipment = {'weapons': [{'name': 'Ember blade', 'type': 'melee', 'equipped': True,
        'damage': '1d8', 'damage_type': 'fire', 'magical': True}]}
    hero.fighting_style = 'Defense'
    eligible = mode != 'empty-slot'
    visible = mode not in {'empty-slot', 'automatic'}
    observer, guest = await add_counter_guest(db_session, session, combat, hero, position=4)
    session.game_state = {**session.game_state, 'companion_ids': [observer.id]}
    if not visible:
        observer.spell_slots = {'3rd': 0}
    enemies = deepcopy(session.game_state['enemies'])
    secondary = next(row for row in enemies if row['id'] == 'second')
    secondary.update(char_class='Wizard', level=5, known_spells=['Absorb Elements'], prepared_spells=['Absorb Elements'],
        spell_slots={'1st': int(eligible)}, equipment={}, class_resources={}, conditions=[])
    both_paid = mode == 'both-paid'
    primary_hp, primary_damage = (96, 4) if both_paid else (91, 9)
    if both_paid:
        primary = next(row for row in enemies if row['id'] == 'target')
        primary.update(char_class='Wizard', level=5, known_spells=['Absorb Elements'], prepared_spells=['Absorb Elements'],
            spell_slots={'1st': 1}, equipment={}, class_resources={}, conditions=[])
    if mode == 'counter-counter':
        enemies.append({'id': 'backup', 'name': 'Enemy counter wizard', 'hp_current': 30, 'char_class': 'Wizard', 'level': 5,
            'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'], 'spell_slots': {'3rd': 1},
            'derived': {'ac': 12, 'hp_max': 30, 'spell_ability': 'int'}, 'equipment': {}, 'conditions': [], 'class_resources': {}})
        combat.turn_order = [*combat.turn_order, {'character_id': 'backup', 'name': 'Enemy counter wizard', 'is_enemy': True}]
        combat.entity_positions = {**combat.entity_positions, 'backup': {'x': 9, 'y': 7}}
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    assert bool(enemy_absorb_payment_choice(session, combat, secondary,
        [{'damage_type': 'fire', 'damage': 5, 'magical': True}])) is eligible

    dice, rolls = recorded_dice
    dice(d20=[15], damage=[6, 5])
    opening = await request(client, 'sweep-absorb-original-attack', url + '/attack-roll', host, attack_command)
    assert opening['d20'] == 15 and opening['hit'] and opening['pending_maneuver']
    prompt = opening['reaction_prompt']
    assert [option['target_id'] for option in prompt['options']] == ['second']
    selection = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'sweeping_attack',
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': 'second'}
    await request(client, 'sweep-absorb-forbidden-selection', url + '/reaction', guest, selection, status=403)
    selected = await request(client, 'sweep-absorb-original-selection', url + '/reaction', host, selection)
    assert await request(client, 'sweep-absorb-original-attack-selected', url + '/attack-roll', host, attack_command) == selected
    assert await request(client, 'sweep-absorb-original-selection-replay', url + '/reaction', host, selection) == selected
    await snapshot(db_session, session, combat, hero, observer)
    assert hero.class_resources['superiority_dice_remaining'] == 2 and rolls == [(20, 15)]
    assert enemies_by_id(session)['target']['hp_current'] == 100 and enemies_by_id(session)['second']['hp_current'] == 20

    damage = {'pending_attack_id': opening['pending_attack_id']}
    staged = await request(client, 'sweep-absorb-original-damage', url + '/damage-roll', host, damage)
    if both_paid:
        await snapshot(db_session, session, combat, hero, observer)
        live = enemies_by_id(session)
        assert (live['target']['hp_current'], live['second']['hp_current']) == (100, 20)
        assert live['target']['spell_slots'] == {'1st': 0} and live['second']['spell_slots'] == {'1st': 1}
        assert get_turn_state(combat, 'target')['reaction_used'] and not get_turn_state(combat, 'second').get('reaction_used')
        assert rolls == ROLLS[:2] and staged['pending_counterspell']
        assert await request(client, 'sweep-absorb-primary-damage-repeat', url + '/damage-roll', host, damage) == staged
        primary_board = await request(client, 'sweep-absorb-primary-guest', url, guest)
        primary_prompt = primary_board['turn_states'][observer.id]['pending_spell_reaction']
        assert primary_prompt['caster_id'] == 'target'
        primary_choice = counter_choice(observer, combat, primary_prompt, 'decline')
        await request(client, 'sweep-absorb-primary-decline', url + '/reaction', guest, primary_choice)
        staged = await request(client, 'sweep-absorb-original-damage-secondary', url + '/damage-roll', host, damage)
    paid = await snapshot(db_session, session, combat, hero, observer)
    live = enemies_by_id(session)
    raw = live['second']
    assert live['target']['hp_current'] == primary_hp and live['outside']['hp_current'] == 20
    assert staged['total_damage'] == primary_damage and staged['target_new_hp'] == primary_hp and staged['damage_rolls'] == [6]
    assert staged['sweeping_attack']['damage_type'] == 'fire' and staged['sweeping_attack']['damage_roll']['rolls'] == [5]
    assert hero.class_resources['superiority_dice_remaining'] == 2 and get_turn_state(combat, hero.id)['attacks_made'] == 1
    assert rolls == ROLLS
    observed = (raw['hp_current'], raw['spell_slots'], bool(get_turn_state(combat, 'second').get('reaction_used')),
        bool(staged.get('pending_counterspell')))
    if visible:
        assert observed == (20, {'1st': 0}, True, True), (
            'Eligible enemy did not suspend secondary sweeping damage', mode, observed, rolls)
        assert staged['pending_damage'] and staged['pending_defense'] and not staged.get('reaction_prompt')
        sweep_pending = staged['sweeping_attack']
        assert sweep_pending['awaiting_damage'] and sweep_pending['total_damage'] is None
        assert sweep_pending['enemy_absorption']['caster_id'] == 'second'
        assert sweep_pending['enemy_absorption']['reaction_spent']
        assert observer.spell_slots == {'3rd': 1} and 'fire_resistance' not in raw['conditions']
        guest_board = await request(client, 'sweep-absorb-observer-board', url, guest)
        prompt = guest_board['turn_states'][observer.id]['pending_spell_reaction']
        assert prompt['caster_id'] == 'second' and prompt['spell_level'] == 1 and prompt['reactor_character_id'] == observer.id
        host_board = await request(client, 'sweep-absorb-host-board', url, host)
        assert prompt['pending_reaction_id'] not in json.dumps([staged, host_board])
        assert await request(client, 'sweep-absorb-paused-damage-replay', url + '/damage-roll', host, damage) == staged
        assert await request(client, 'sweep-absorb-paused-original-attack', url + '/attack-roll', host, attack_command) == selected
        assert await request(client, 'sweep-absorb-paused-selection', url + '/reaction', host, selection) == selected
        decline = mode in {'decline', 'secondary-departs'}
        child = counter_choice(observer, combat, prompt, 'decline' if decline else 'counterspell',
            **({} if decline else {'spell_slot_level': 3}))
        await request(client, 'sweep-absorb-wrong-reactor', url + '/reaction', host, child, status=403)
        await request(client, 'sweep-absorb-wrong-target', url + '/reaction', guest,
            {**child, 'target_id': 'target'}, status=409)
        assert await snapshot(db_session, session, combat, hero, observer) == paid

        if mode == 'stale-root':
            key = f"damage:{damage['pending_attack_id']}"
            gameplay = read_gameplay_state(session)
            record = gameplay.adjudication.combat_commands[key]
            fingerprint = record.fingerprint
            record.fingerprint = '0' * 64
            write_gameplay_state(session, gameplay)
            await db_session.commit()
            corrupt = await snapshot(db_session, session, combat, hero, observer)
            await request(client, 'sweep-absorb-stale-damage-root', url + '/reaction', guest, child, status=409)
            assert await snapshot(db_session, session, combat, hero, observer) == corrupt
            assert observer.spell_slots == {'3rd': 1} and rolls == ROLLS
            gameplay = read_gameplay_state(session)
            gameplay.adjudication.combat_commands[key].fingerprint = fingerprint
            write_gameplay_state(session, gameplay)
            await db_session.commit()
            assert await snapshot(db_session, session, combat, hero, observer) == paid
        if mode == 'child-receipt-fault':
            remember_choices = instant_counterspell_service.remember_choices

            async def fail_after_child(*args, **kwargs):
                await remember_choices(*args, **kwargs)
                raise RuntimeError('sweep absorb child receipt fault')

            with monkeypatch.context() as patch:
                patch.setattr(instant_counterspell_service, 'remember_choices', fail_after_child)
                with pytest.raises(RuntimeError, match='sweep absorb child receipt fault'):
                    await client.post(url + '/reaction', headers=guest, json=child)
            assert await snapshot(db_session, session, combat, hero, observer) == paid
            assert await request(client, 'sweep-absorb-rollback-damage', url + '/damage-roll', host, damage) == staged
            assert rolls == ROLLS
        if mode == 'secondary-departs':
            observer.concentration = 'Banishment'
            await begin_banishment(db_session, session=session, combat=combat, caster_id=observer.id,
                target_ids=['second'], spell_level=4, cast_id='paid-sweep-secondary-departure')
            await db_session.commit()
            gone = await snapshot(db_session, session, combat, hero, observer)
            await request(client, 'sweep-absorb-departed-defender-counter-blocked', url + '/reaction', guest,
                {**child, 'reaction_type': 'counterspell', 'spell_slot_level': 3}, status=409)
            assert await snapshot(db_session, session, combat, hero, observer) == gone and rolls == ROLLS
        answer = await request(client, 'sweep-absorb-observer-choice', url + '/reaction', guest, child)
        assert not answer.get('pending_counterspell')
    else:
        assert observed == (18 if eligible else 15, {'1st': 0}, eligible, False), (
            'Eligible enemy did not automatically absorb secondary sweeping damage', observed, rolls)

    final = await request(client, 'sweep-absorb-damage-terminal', url + '/damage-roll', host, damage)
    end = await snapshot(db_session, session, combat, hero, observer)
    resisted = mode in {'automatic', 'decline', 'counter-counter'}
    departed = mode == 'secondary-departs'
    secondary_damage = 0 if departed else 2 if resisted else 5
    assert not final.get('pending_counterspell') and not final['pending_save']
    assert not final.get('pending_damage') and not final.get('pending_defense')
    assert final['total_damage'] == primary_damage and final['target_new_hp'] == primary_hp and final['damage_rolls'] == [6]
    sweep = final['sweeping_attack']
    assert sweep['target_id'] == 'second' and sweep['damage_type'] == 'fire' and sweep['damage_roll']['rolls'] == [5]
    assert sweep['total_damage'] == secondary_damage and not sweep.get('awaiting_damage')
    if departed:
        assert sweep['target_state'] is None and sweep['cancelled']
        assert sweep['enemy_absorption']['outcome'] == 'cancelled'
    else:
        assert sweep['target_state']['hp_current'] == 20 - secondary_damage
    if eligible:
        effect = sweep['enemy_absorption']
        assert effect['slot_level'] == 1 and effect['reaction_spent']
        if not departed:
            assert (effect['original_damage'], effect['reduced_damage'],
                effect['damage_prevented']) == (5, secondary_damage, 5 - secondary_damage)
            detail, = sweep['damage_resolution_components']
            assert (detail['damage_type'], detail['damage_before_resistance'],
                detail['damage_after_resistance']) == ('fire', 5, secondary_damage)
    live = enemies_by_id(session)
    assert (live['target']['hp_current'], live['second']['hp_current'], live['outside']['hp_current']) == (
        primary_hp, 20 - secondary_damage, 20)
    assert is_banished(live['second']) is departed
    if both_paid:
        assert live['target']['spell_slots'] == {'1st': 0} and get_turn_state(combat, 'target')['reaction_used']
        assert combat_receipt(session, f"reaction:{primary_choice['pending_reaction_id']}").actor_character_id == observer.id
        primary_reply = await request(client, 'sweep-absorb-primary-choice-replayed', url + '/reaction', guest, primary_choice)
        assert await request(client, 'sweep-absorb-primary-choice-exact', url + '/reaction', guest, primary_choice) == primary_reply
    assert live['second']['spell_slots'] == {'1st': 0} and ('fire_resistance' in live['second']['conditions']) is resisted
    assert bool(get_turn_state(combat, 'second').get('reaction_used')) is eligible
    assert hero.class_resources['superiority_dice_remaining'] == 2 and get_turn_state(combat, hero.id)['attacks_made'] == 1
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    if visible:
        assert combat_receipt(session, f"reaction:{child['pending_reaction_id']}").actor_character_id == observer.id
        assert await request(client, 'sweep-absorb-observer-choice-exact', url + '/reaction', guest, child) == answer
        assert observer.spell_slots == {'3rd': int(decline)}
        assert bool(get_turn_state(combat, observer.id).get('reaction_used')) is not decline
    if mode == 'counter-counter':
        assert live['backup']['spell_slots'] == {'3rd': 0} and get_turn_state(combat, 'backup')['reaction_used']
    assert await request(client, 'sweep-absorb-damage-end-exact', url + '/damage-roll', host, damage) == final
    assert await request(client, 'sweep-absorb-attack-end-exact', url + '/attack-roll', host, attack_command) == selected
    assert await request(client, 'sweep-absorb-selection-end-exact', url + '/reaction', host, selection) == selected
    assert await snapshot(db_session, session, combat, hero, observer) == end and rolls == ROLLS
