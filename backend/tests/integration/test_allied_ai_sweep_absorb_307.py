"""Native delegated Sweeping Attack delays only the secondary damage and the unspent attack."""
from copy import deepcopy
import json

import pytest

from services import combat_hit_maneuver_service, instant_counterspell_service
from services.ai_counterspell_service import identity
from services.character_control_service import is_ai_controlled, set_character_control
from services.combat_banishment_service import begin_banishment, is_banished
from services.combat_command_service import combat_receipt
from services.combat_turn_state_service import get_turn_state
from services.enemy_absorb_elements_service import enemy_absorb_payment_choice
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_ai_sweeping import setup_sweep
from tests.integration.test_ai_battle_master import battle, maneuver_battle, trip_battle  # noqa: F401
from tests.integration.test_enemy_shield_187 import snapshot
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import add_counter_guest
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration
ROLLS = [(20, 15), (8, 6), (8, 5), (20, 14), (8, 4)]
ABSORB_MODES = ('empty-slot', 'automatic', 'decline', 'counterspell', 'counter-counter', 'stale-root',
    'child-receipt-fault', 'secondary-departs', 'control-transfer')


def enemies_by_id(session):
    return {row['id']: row for row in session.game_state['enemies']}


@pytest.mark.parametrize('mode', [*ABSORB_MODES, *(f'shield-{mode}' for mode in ABSORB_MODES),
    'shield-unchanged', 'shield-ac-edge'])
async def test_delegated_sweep_enemy_absorb_keeps_primary_damage_and_both_attack_rolls(client, db_session,
        maneuver_battle, recorded_dice, monkeypatch, mode):
    shield = mode.startswith('shield-')
    mode = mode.removeprefix('shield-')
    if shield:
        monkeypatch.setattr(combat_hit_maneuver_service, 'ENEMY_SWEEP_SHIELD_POLICY', mode != 'unchanged')
    session, combat, hero, actor, host, _, _ = maneuver_battle
    url, ai, planner = await setup_sweep(db_session, maneuver_battle, monkeypatch, level=5)
    ai = {**ai, 'combat_id': str(combat.id)}
    set_character_control(session, actor, user_id=session.user_id)
    await db_session.commit()
    delegated = await request(client, 'ai-sweep-absorb-actual-controller',
        f'/game/sessions/{session.id}/characters/{actor.id}/controller', host, {'kind': 'ai', 'policy': 'assist'})
    assert delegated['controller']['kind'] == 'ai'
    await db_session.refresh(session)
    assert is_ai_controlled(session, actor)
    observer, guest = await add_counter_guest(db_session, session, combat, hero, position=4)
    session.game_state = {**session.game_state, 'companion_ids': [actor.id, observer.id]}
    row = {entry['character_id']: entry for entry in combat.turn_order}
    combat.turn_order = [row[key] for key in ('target', observer.id, actor.id, hero.id, 'second')]
    combat.entity_positions = {**combat.entity_positions, observer.id: {'x': 4, 'y': 5}}
    actor.equipment = {'weapons': [{'name': 'Ember blade', 'type': 'melee',
        'equipped': True, 'damage': '1d8', 'damage_type': 'fire', 'magical': True}]}
    actor.fighting_style = 'Defense'
    eligible = mode not in {'empty-slot', 'unchanged', 'ac-edge'}
    visible = eligible and mode != 'automatic'
    starting_slots = int(mode != 'empty-slot')
    slots = {'1st': starting_slots - int(eligible)}
    spell = 'Shield' if shield else 'Absorb Elements'
    condition = 'shield_spell' if shield else 'fire_resistance'
    defense_key = 'enemy_shield' if shield else 'enemy_absorption'
    protected_damage = 0 if shield else 2
    if not visible:
        observer.spell_slots = {'3rd': 0}
    enemies = deepcopy(session.game_state['enemies'])
    secondary = next(row for row in enemies if row['id'] == 'second')
    secondary.update(char_class='Wizard', level=5, known_spells=[spell], prepared_spells=[spell],
        spell_slots={'1st': starting_slots}, equipment={}, class_resources={}, conditions=[])
    if shield:
        secondary['derived']['ac'] = 16 if mode == 'ac-edge' else 20
    if mode == 'counter-counter':
        enemies.append({'id': 'backup', 'name': 'Enemy counter wizard', 'hp_current': 30, 'char_class': 'Wizard', 'level': 5,
            'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'], 'spell_slots': {'3rd': 1},
            'derived': {'ac': 12, 'hp_max': 30, 'spell_ability': 'int'}, 'equipment': {}, 'conditions': [], 'class_resources': {}})
        combat.turn_order = [*combat.turn_order, {'character_id': 'backup', 'name': 'Enemy counter wizard', 'is_enemy': True}]
        combat.entity_positions = {**combat.entity_positions, 'backup': {'x': 9, 'y': 7}}
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    if not shield:
        assert bool(enemy_absorb_payment_choice(session, combat, secondary,
            [{'damage_type': 'fire', 'damage': 5, 'magical': True}])) is eligible

    dice, rolls = recorded_dice
    dice(d20=[15, 14], damage=[6, 5, 4])
    initial = await snapshot(db_session, session, combat, actor, observer)
    await request(client, 'ai-sweep-absorb-wrong-driver', url + '/ai-turn', guest, ai, status=403)
    assert await snapshot(db_session, session, combat, actor, observer) == initial and not rolls
    staged = await request(client, 'ai-sweep-absorb-original-turn', url + '/ai-turn', host, ai)
    paid = await snapshot(db_session, session, combat, actor, observer)
    live = enemies_by_id(session)
    observed = (live['target']['hp_current'], live['second']['hp_current'], live['second']['spell_slots'],
        bool(get_turn_state(combat, 'second').get('reaction_used')), bool(staged.get('pending_counterspell')))
    assert actor.class_resources['superiority_dice_remaining'] == 2 and planner.await_count == 1
    terminal = staged
    if visible:
        assert observed == (91, 30, {'1st': 0}, True, True), (
            'Eligible enemy did not suspend secondary delegated sweep damage', mode, observed, rolls)
        assert rolls == ROLLS[:3] and staged['damage'] == 9
        assert staged['attack_result']['d20'] == 15 and combat.current_turn_index == 2
        assert observer.spell_slots == {'3rd': 1} and not get_turn_state(combat, observer.id).get('reaction_used')
        assert not staged.get('reaction_prompt')
        assert staged['pending_damage'] and staged['pending_defense']
        pending_sweep = staged['sweeping_attack']
        assert pending_sweep['target_id'] == 'second' and pending_sweep['target_state']['hp_current'] == 30
        assert pending_sweep['awaiting_damage'] and pending_sweep['total_damage'] is None
        assert pending_sweep[defense_key]['caster_id'] == 'second'
        assert get_turn_state(combat, actor.id)['attacks_made'] == 1
        if shield:
            assert not pending_sweep[defense_key]['hit_blocked'] and pending_sweep['target_ac'] == 20
            assert 'shield_spell' not in live['second']['conditions']
        board = await request(client, 'ai-sweep-absorb-wizard-view', url, guest)
        prompt = board['turn_states'][observer.id]['pending_spell_reaction']
        assert prompt['caster_id'] == 'second' and prompt['spell_level'] == 1 and prompt['reactor_character_id'] == observer.id
        hosted = await request(client, 'ai-sweep-absorb-host-view', url, host)
        assert prompt['pending_reaction_id'] not in json.dumps([staged, hosted])
        assert await request(client, 'ai-sweep-absorb-paused-root', url + '/ai-turn', host, ai) == staged
        decline = mode in {'decline', 'secondary-departs'}
        child = choice(observer, combat, prompt, 'decline' if decline else 'counterspell',
            **({} if decline else {'spell_slot_level': 3}))
        await request(client, 'ai-sweep-absorb-counter-wrong-controller', url + '/reaction', host, child, status=403)
        await request(client, 'ai-sweep-absorb-counter-wrong-target', url + '/reaction', guest,
            {**child, 'target_id': 'target'}, status=409)
        assert await snapshot(db_session, session, combat, actor, observer) == paid and rolls == ROLLS[:3]

        if mode == 'stale-root':
            key = identity(str(combat.id), ai['expected_turn_token'])
            gameplay = read_gameplay_state(session)
            fingerprint = gameplay.adjudication.combat_commands[key].fingerprint
            gameplay.adjudication.combat_commands[key].fingerprint = '0' * 64
            write_gameplay_state(session, gameplay)
            await db_session.commit()
            corrupt = await snapshot(db_session, session, combat, actor, observer)
            await request(client, 'ai-sweep-absorb-altered-child', url + '/reaction', guest, child, status=409)
            await request(client, 'ai-sweep-absorb-altered-root', url + '/ai-turn', host, ai, status=409)
            assert await snapshot(db_session, session, combat, actor, observer) == corrupt
            assert rolls == ROLLS[:3] and observer.spell_slots == {'3rd': 1}
            gameplay = read_gameplay_state(session)
            gameplay.adjudication.combat_commands[key].fingerprint = fingerprint
            write_gameplay_state(session, gameplay)
            await db_session.commit()
            assert await snapshot(db_session, session, combat, actor, observer) == paid
        if mode == 'child-receipt-fault':
            remember_choices = instant_counterspell_service.remember_choices

            async def fail_after_child(*args, **kwargs):
                await remember_choices(*args, **kwargs)
                raise RuntimeError('ai sweep absorb child receipt fault')

            with monkeypatch.context() as patch:
                patch.setattr(instant_counterspell_service, 'remember_choices', fail_after_child)
                with pytest.raises(RuntimeError, match='ai sweep absorb child receipt fault'):
                    await client.post(url + '/reaction', headers=guest, json=child)
            assert await snapshot(db_session, session, combat, actor, observer) == paid
            assert await request(client, 'ai-sweep-absorb-rolled-back-root', url + '/ai-turn', host, ai) == staged
            assert rolls == ROLLS[:3] and planner.await_count == 1

        authorized = guest
        if mode == 'secondary-departs':
            observer.concentration = 'Banishment'
            await begin_banishment(db_session, session=session, combat=combat, caster_id=observer.id,
                target_ids=['second'], spell_level=4, cast_id='paid-ai-sweep-secondary-departure')
            await db_session.commit()
            gone = await snapshot(db_session, session, combat, actor, observer)
            await request(client, 'ai-sweep-absorb-departed-counter-blocked', url + '/reaction', guest,
                {**child, 'reaction_type': 'counterspell', 'spell_slot_level': 3}, status=409)
            assert await snapshot(db_session, session, combat, actor, observer) == gone
        if mode == 'control-transfer':
            set_character_control(session, observer, user_id=session.user_id)
            await db_session.commit()
            changed = await snapshot(db_session, session, combat, actor, observer)
            prior_view = await request(client, 'ai-sweep-absorb-prior-operator-board', url, guest)
            next_view = await request(client, 'ai-sweep-absorb-current-operator-board', url, host)
            assert prompt['pending_reaction_id'] not in json.dumps(prior_view)
            assert next_view['turn_states'][observer.id]['pending_spell_reaction']['pending_reaction_id'] == prompt['pending_reaction_id']
            await request(client, 'ai-sweep-absorb-prior-operator-denied', url + '/reaction', guest, child, status=403)
            assert await snapshot(db_session, session, combat, actor, observer) == changed
            authorized = host
        answer = await request(client, 'ai-sweep-absorb-original-child', url + '/reaction', authorized, child)
        assert not answer.get('pending_counterspell')
        await snapshot(db_session, session, combat, actor, observer)
        live = enemies_by_id(session)
        assert live['target']['hp_current'] == 91 and rolls == ROLLS[:3]
        secondary_hp = (30 if mode == 'secondary-departs' else 30 - protected_damage
            if mode in {'decline', 'counter-counter'} else 25)
        assert live['second']['hp_current'] == secondary_hp
        terminal = await request(client, 'ai-sweep-absorb-resume-extra-attack', url + '/ai-turn', host, ai)
    else:
        assert observed == (84, 30 - protected_damage if eligible else 25, slots, eligible, False), (
            'Secondary delegated sweep did not settle the selected defense', mode, observed, rolls)

    end = await snapshot(db_session, session, combat, actor, observer)
    protected = mode in {'automatic', 'decline', 'counter-counter'}
    departed = mode == 'secondary-departs'
    sweep_damage = 0 if departed else protected_damage if protected else 5
    assert terminal['damage'] == 16 and terminal['attack_result']['d20'] == 15
    assert not terminal.get('pending_counterspell') and len(terminal['maneuver_results']) == 1
    assert not terminal.get('pending_damage') and not terminal.get('pending_defense')
    sweep = terminal['sweeping_attack']
    assert sweep['target_id'] == 'second' and sweep['damage_type'] == 'fire' and sweep['damage_roll']['rolls'] == [5]
    assert sweep['total_damage'] == sweep_damage and not sweep.get('awaiting_damage')
    if departed:
        assert sweep['target_state'] is None and sweep['cancelled']
        assert sweep[defense_key]['outcome'] == 'cancelled'
    else:
        assert sweep['target_state']['hp_current'] == 30 - sweep_damage
    if shield:
        expected_ac = 16 if mode == 'ac-edge' else 25 if protected else 20
        assert sweep['target_ac'] == expected_ac and sweep['hit'] is (not protected and not departed)
        effect = sweep.get('enemy_shield')
        assert bool(effect) is eligible
        if eligible:
            assert effect['caster_id'] == 'second' and effect['slot_level'] == 1 and effect['reaction_spent']
            assert effect['damage_stage'] == 'sweeping' and effect['attack_index'] == 0
            assert effect['outcome'] == ('cancelled' if departed else 'resolved' if protected else 'countered')
            assert terminal['enemy_weapon_shields'] == [effect]
    elif eligible:
        absorption = sweep['enemy_absorption']
        assert absorption['slot_level'] == 1 and absorption['reaction_spent']
        if not departed:
            assert (absorption['original_damage'], absorption['reduced_damage'],
                absorption['damage_prevented']) == (5, sweep_damage, 5 - sweep_damage)
            typed, = sweep['damage_resolution_components']
            assert (typed['damage_type'], typed['damage_before_resistance'],
                typed['damage_after_resistance']) == ('fire', 5, sweep_damage)
    live = enemies_by_id(session)
    assert live['target']['hp_current'] == 84 and live['second']['hp_current'] == 30 - sweep_damage
    assert live['second']['spell_slots'] == slots and (condition in live['second']['conditions']) is protected
    assert is_banished(live['second']) is departed
    assert (not read_gameplay_state(session).adjudication.instant_counter_windows
        and get_turn_state(combat, actor.id)['attacks_made'] == 2 and combat.current_turn_index == 3)
    assert actor.class_resources['superiority_dice_remaining'] == 2 and planner.await_count == 1 and rolls == ROLLS
    if visible:
        assert combat_receipt(session, f"reaction:{child['pending_reaction_id']}").actor_character_id == observer.id
        assert await request(client, 'ai-sweep-absorb-exact-child', url + '/reaction', authorized, child) == answer
        assert await request(client, 'ai-sweep-absorb-exact-terminal', url + '/ai-turn', host, ai) == terminal
        await request(client, 'ai-sweep-absorb-deny-terminal-other-driver', url + '/ai-turn', guest, ai, status=403)
        assert observer.spell_slots == {'3rd': int(decline)}
        assert bool(get_turn_state(combat, observer.id).get('reaction_used')) is not decline
    elif eligible:
        assert await request(client, 'ai-sweep-absorb-automatic-terminal', url + '/ai-turn', host, ai) == terminal
    else:
        await request(client, 'ai-sweep-absorb-legacy-no-pause', url + '/ai-turn', host, ai, status=409)
    if mode == 'counter-counter':
        assert live['backup']['spell_slots'] == {'3rd': 0} and get_turn_state(combat, 'backup')['reaction_used']
    assert await snapshot(db_session, session, combat, actor, observer) == end and rolls == ROLLS and planner.await_count == 1
