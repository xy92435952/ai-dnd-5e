"""Native readied weapon Sweep protects the paid original movement and Counterspell receipts."""
from copy import deepcopy
import json

import pytest

from services import combat_hit_maneuver_service, instant_counterspell_service
from services.combat_command_service import combat_receipt
from services.combat_turn_state_service import get_turn_state
from services.enemy_absorb_elements_service import enemy_absorb_payment_choice
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_enemy_riposte_weapon_absorb_303 import add_operators
from tests.integration.test_enemy_shield_187 import snapshot
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import add_counter_guest
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_opportunity_precision import prepare as prepare_opportunity
from tests.integration.test_reaction_sweeping import sweep_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_ready_precision import setup_ready
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration
ORIGINAL_ROLLS = [(20, 17), (8, 6), (8, 5)]
ABSORB_MODES = ('empty-slot', 'automatic', 'decline', 'counterspell', 'counter-counter', 'stale-parents', 'child-receipt-fault')


def enemy(session):
    return session.game_state['enemies'][0]


@pytest.mark.parametrize('mode', [*ABSORB_MODES, *(f'shield-{mode}' for mode in ABSORB_MODES),
    'shield-unchanged'])
async def test_readied_sweep_paid_enemy_defense_preserves_original_movement(client, db_session, incoming_battle,
        recorded_dice, monkeypatch, mode):
    shield = mode.startswith('shield-')
    mode = mode.removeprefix('shield-')
    if shield:
        monkeypatch.setattr(combat_hit_maneuver_service, 'ENEMY_SWEEP_SHIELD_POLICY', mode != 'unchanged')
    session, mover, combat, host, _ = incoming_battle
    url = f'/game/combat/{session.id}'
    attacker, declaration, move = await setup_ready(db_session, incoming_battle, level=5, human=True)
    declaration.pop('attack_maneuver')
    observer, moving_user, observer_user = await add_operators(db_session, session, combat, mover)
    session.game_state = {**session.game_state, 'companion_ids': [attacker.id, observer.id]}
    combat.entity_positions = {**combat.entity_positions, observer.id: {'x': 4, 'y': 4}}
    attacker.equipment = {'weapons': [{'name': 'Ember blade', 'type': 'melee',
        'equipped': True, 'damage': '1d8', 'damage_type': 'fire', 'magical': True}]}
    attacker.class_resources = {'maneuvers_known': ['sweeping'], 'superiority_dice_remaining': 3}
    attacker.fighting_style = 'Defense'
    eligible = mode not in {'empty-slot', 'unchanged'}
    visible = eligible and mode != 'automatic'
    starting_slots = int(mode != 'empty-slot')
    slots = {'1st': starting_slots - int(eligible)}
    defense_spell = 'Shield' if shield else 'Absorb Elements'
    defense_condition = 'shield_spell' if shield else 'fire_resistance'
    protected_hp = 100 if shield else 98
    if not visible:
        observer.spell_slots = {'3rd': 0}
    enemies = deepcopy(session.game_state['enemies'])
    secondary = enemies[0]
    secondary.update(char_class='Wizard', level=5, known_spells=[defense_spell], prepared_spells=[defense_spell],
        spell_slots={'1st': starting_slots}, equipment={}, class_resources={}, conditions=[])
    secondary['derived']['ac'] = 20
    if mode == 'counter-counter':
        enemies.append({'id': 'backup', 'name': 'Enemy counter wizard', 'hp_current': 30, 'char_class': 'Wizard', 'level': 5,
            'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'], 'spell_slots': {'3rd': 1},
            'derived': {'ac': 12, 'hp_max': 30, 'spell_ability': 'int'}, 'equipment': {}, 'conditions': [], 'class_resources': {}})
        combat.turn_order = [*combat.turn_order, {'character_id': 'backup', 'name': 'Enemy counter wizard', 'is_enemy': True}]
        combat.entity_positions = {**combat.entity_positions, 'backup': {'x': 8, 'y': 7}}
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    if not shield:
        assert bool(enemy_absorb_payment_choice(session, combat, secondary,
            [{'damage_type': 'fire', 'damage': 5, 'magical': True}])) is eligible

    prepared = await request(client, 'ready-sweep-absorb-declare', url + '/ready-action', host, declaration)
    assert prepared['turn_state']['action_used'] and not prepared['turn_state'].get('reaction_used')
    assert await request(client, 'ready-sweep-absorb-declare-repeat', url + '/ready-action', host, declaration) == prepared
    await db_session.refresh(combat)
    combat.current_turn_index = 1
    await db_session.commit()
    dice, rolls = recorded_dice
    dice(d20=[17], damage=[6, 5])

    first_move = await request(client, 'ready-sweep-absorb-original-move', url + '/move', moving_user, move)
    assert first_move['pending_movement'] and not first_move.get('reaction_prompt')
    release_board = await request(client, 'ready-sweep-absorb-release-board', url, host)
    trigger = release_board['turn_states'][attacker.id]['pending_ready_trigger']
    release = ready_choice(attacker, combat, trigger)
    await request(client, 'ready-sweep-absorb-wrong-release-user', url + '/reaction', moving_user, release, status=403)
    opening = await request(client, 'ready-sweep-absorb-native-release', url + '/reaction', host, release)
    assert opening['pending_movement']
    sweep = sweep_choice(attacker, combat, opening['reaction_prompt'], 'enemy')
    before = await snapshot(db_session, session, combat, mover, attacker, observer)
    assert mover.hp_current == 50 and enemy(session)['hp_current'] == 100
    assert attacker.class_resources['superiority_dice_remaining'] == 3
    assert get_turn_state(combat, attacker.id)['reaction_used']
    assert rolls == ORIGINAL_ROLLS[:2]
    await request(client, 'ready-sweep-absorb-wrong-sweep-user', url + '/reaction', observer_user, sweep, status=403)
    assert await snapshot(db_session, session, combat, mover, attacker, observer) == before

    staged = await request(client, 'ready-sweep-absorb-original-sweep', url + '/reaction', host, sweep)
    paid = await snapshot(db_session, session, combat, mover, attacker, observer)
    raw = enemy(session)
    assert mover.hp_current == 41 and rolls == ORIGINAL_ROLLS
    assert attacker.class_resources['superiority_dice_remaining'] == 2 and get_turn_state(combat, attacker.id)['reaction_used']
    observed = (raw['hp_current'], raw['spell_slots'], bool(get_turn_state(combat, 'enemy').get('reaction_used')),
        bool(staged.get('pending_counterspell')))
    if visible:
        assert observed == (100, {'1st': 0}, True, True), (
            'Eligible enemy did not suspend secondary Ready sweep damage', mode, observed, rolls)
        assert staged['pending_movement'] and not staged.get('reaction_prompt')
        assert observer.spell_slots == {'3rd': 1} and defense_condition not in raw['conditions']
        waiting_move = await request(client, 'ready-sweep-absorb-move-waits', url + '/move', moving_user, move)
        assert waiting_move['pending_movement'] and waiting_move['pending_counterspell'] and waiting_move['pending_damage']
        assert combat.entity_positions[mover.id] == {'x': 6, 'y': 5}
        assert get_turn_state(combat, mover.id)['movement_used'] == 1
        waiting_release = await request(client, 'ready-sweep-absorb-release-waits', url + '/reaction', host, release)
        assert waiting_release['pending_movement']
        assert await request(client, 'ready-sweep-absorb-unchanged-waiting-move', url + '/move', moving_user, move) == waiting_move
        assert await request(client, 'ready-sweep-absorb-unchanged-waiting-sweep', url + '/reaction', host, sweep) == staged
        guest_board = await request(client, 'ready-sweep-absorb-counter-board', url, observer_user)
        prompt = guest_board['turn_states'][observer.id]['pending_spell_reaction']
        assert prompt['caster_id'] == 'enemy' and prompt['spell_level'] == 1 and prompt['reactor_character_id'] == observer.id
        assert prompt['pending_reaction_id'] not in json.dumps([staged, waiting_move, waiting_release])
        decline = mode == 'decline'
        child = counter_choice(observer, combat, prompt, 'decline' if decline else 'counterspell',
            **({} if decline else {'spell_slot_level': 3}))
        for headers in (host, moving_user):
            await request(client, 'ready-sweep-absorb-wrong-controller', url + '/reaction', headers, child, status=403)
        await request(client, 'ready-sweep-absorb-wrong-counter-target', url + '/reaction', observer_user,
            {**child, 'target_id': mover.id}, status=409)
        assert await snapshot(db_session, session, combat, mover, attacker, observer) == paid
        if mode == 'stale-parents':
            for key in (f"move:{move['request_id']}", f"reaction:{release['pending_reaction_id']}",
                        f"reaction:{sweep['pending_reaction_id']}"):
                gameplay = read_gameplay_state(session)
                fingerprint = gameplay.adjudication.combat_commands[key].fingerprint
                gameplay.adjudication.combat_commands[key].fingerprint = '0' * 64
                write_gameplay_state(session, gameplay)
                await db_session.commit()
                corrupt = await snapshot(db_session, session, combat, mover, attacker, observer)
                await request(client, 'ready-sweep-absorb-forged-parent', url + '/reaction', observer_user, child, status=409)
                assert await snapshot(db_session, session, combat, mover, attacker, observer) == corrupt
                assert observer.spell_slots == {'3rd': 1} and mover.hp_current == 41 and rolls == ORIGINAL_ROLLS
                gameplay = read_gameplay_state(session)
                gameplay.adjudication.combat_commands[key].fingerprint = fingerprint
                write_gameplay_state(session, gameplay)
                await db_session.commit()
            assert await snapshot(db_session, session, combat, mover, attacker, observer) == paid
        if mode == 'child-receipt-fault':
            remember_choices = instant_counterspell_service.remember_choices

            async def fail_after_child(*args, **kwargs):
                await remember_choices(*args, **kwargs)
                raise RuntimeError('ready sweep absorb child receipt fault')

            with monkeypatch.context() as patch:
                patch.setattr(instant_counterspell_service, 'remember_choices', fail_after_child)
                with pytest.raises(RuntimeError, match='ready sweep absorb child receipt fault'):
                    await client.post(url + '/reaction', headers=observer_user, json=child)
            assert await snapshot(db_session, session, combat, mover, attacker, observer) == paid
            assert mover.hp_current == 41 and rolls == ORIGINAL_ROLLS
            assert await request(client, 'ready-sweep-absorb-rollback-move', url + '/move', moving_user, move) == waiting_move

        answer = await request(client, 'ready-sweep-absorb-legal-choice', url + '/reaction', observer_user, child)
        assert not answer.get('pending_counterspell') and not answer.get('pending_movement')
    else:
        assert observed == (protected_hp if eligible else 95, slots, eligible, False), (
            'Eligible enemy did not defend against the secondary Ready sweep', observed, rolls)

    final = await request(client, 'ready-sweep-absorb-terminal-move', url + '/move', moving_user, move)
    end = await snapshot(db_session, session, combat, mover, attacker, observer)
    protected = mode in {'automatic', 'decline', 'counter-counter'}
    damage = 100 - protected_hp if protected else 5
    ready, = final['ready_action_results']
    summary = ready['sweeping_attack']
    assert ready['damage'] == 9 and ready['attack_result']['d20'] == 17
    assert summary['target_id'] == 'enemy' and summary['damage_type'] == 'fire' and summary['damage_roll']['rolls'] == [5]
    assert summary['total_damage'] == damage and not summary.get('awaiting_damage')
    raw = enemy(session)
    assert mover.hp_current == 41 and raw['hp_current'] == 100 - damage and raw['spell_slots'] == slots
    assert (defense_condition in raw['conditions']) is protected
    if shield:
        assert (summary['target_ac'], summary['hit']) == ((25, False) if protected else (20, True))
        effect = summary.get('enemy_shield')
        assert bool(effect) is eligible
        if eligible:
            assert effect['outcome'] == ('resolved' if protected else 'countered')
            assert effect['caster_id'] == 'enemy' and effect['slot_level'] == 1 and effect['reaction_spent']
    assert bool(get_turn_state(combat, 'enemy').get('reaction_used')) is eligible
    assert attacker.class_resources['superiority_dice_remaining'] == 2 and get_turn_state(combat, attacker.id)['reaction_used']
    assert final['movement_used'] == 1 and final['x'] == 6 and not final['pending_movement']
    assert await request(client, 'ready-sweep-absorb-terminal-move-repeat', url + '/move', moving_user, move) == final
    assert await request(client, 'ready-sweep-absorb-original-declare-final', url + '/ready-action', host, declaration) == prepared
    for command in (release, sweep):
        key = f"reaction:{command['pending_reaction_id']}"
        assert combat_receipt(session, key).actor_character_id == attacker.id
        recovered = await request(client, 'ready-sweep-absorb-original-reaction-terminal', url + '/reaction', host, command)
        assert not recovered.get('pending_counterspell') and not recovered.get('pending_movement')
        assert await request(client, 'ready-sweep-absorb-original-reaction-exact', url + '/reaction', host, command) == recovered
    if visible:
        assert combat_receipt(session, f"reaction:{child['pending_reaction_id']}").actor_character_id == observer.id
        assert await request(client, 'ready-sweep-absorb-child-exact', url + '/reaction', observer_user, child) == answer
        assert observer.spell_slots == {'3rd': int(decline)}
        assert bool(get_turn_state(combat, observer.id).get('reaction_used')) is not decline
    if mode == 'counter-counter':
        assert session.game_state['enemies'][1]['spell_slots'] == {'3rd': 0} and get_turn_state(combat, 'backup')['reaction_used']
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert await snapshot(db_session, session, combat, mover, attacker, observer) == end
    assert mover.hp_current == 41 and rolls == ORIGINAL_ROLLS


@pytest.mark.parametrize('mode', ['absorb', 'shield-decline', 'shield-counterspell', 'shield-automatic', 'shield-unchanged'])
async def test_opportunity_sweep_paid_enemy_defense_preserves_original_ai_movement(client, db_session,
        shield_battle, combat_turn_intent, recorded_dice, monkeypatch, mode):
    shield = mode.startswith('shield-')
    eligible = mode != 'shield-unchanged'
    visible = mode not in {'shield-automatic', 'shield-unchanged'}
    if shield:
        monkeypatch.setattr(combat_hit_maneuver_service, 'ENEMY_SWEEP_SHIELD_POLICY', eligible)
    session, hero, _, _, _, _ = shield_battle
    session, attacker, combat, host, url, original, planner = await prepare_opportunity(
        client, db_session, shield_battle, combat_turn_intent, monkeypatch, level=5)
    observer, guest = await add_counter_guest(db_session, session, combat, hero, position=4)
    if not visible:
        observer.spell_slots = {'3rd': 0}
    session.game_state = {**session.game_state, 'companion_ids': [attacker.id, observer.id]}
    combat.entity_positions = {**combat.entity_positions, observer.id: {'x': 4, 'y': 4}, 'backup': {'x': 7, 'y': 6}}
    combat.turn_order = [*combat.turn_order, {'character_id': 'backup', 'name': 'Backup', 'is_enemy': True}]
    attacker.equipment = {'weapons': [{'name': 'Ember blade', 'type': 'melee',
        'equipped': True, 'damage': '1d8', 'damage_type': 'fire', 'magical': True}]}
    attacker.class_resources = {'maneuvers_known': ['sweeping'], 'superiority_dice_remaining': 3}
    attacker.fighting_style, attacker.feats = 'Defense', []
    enemies = deepcopy(session.game_state['enemies'])
    spell = 'Shield' if shield else 'Absorb Elements'
    enemies[1].update(char_class='Wizard', level=5, known_spells=[spell], prepared_spells=[spell],
        spell_slots={'1st': 1}, equipment={}, class_resources={}, conditions=[])
    enemies[1]['derived']['ac'] = 20
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    original = {**original, 'combat_id': combat.id}
    dice, rolls = recorded_dice
    dice(d20=[17], damage=[6, 5])

    opening = await request(client, 'oa-sweep-original-dash', url + '/ai-turn', host, original)
    assert opening['pending_movement'] and opening['reaction_prompt']['trigger'] == 'opportunity_attack_offer'
    release = ready_choice(attacker, combat, opening['reaction_prompt'], 'opportunity_attack')
    hit = await request(client, 'oa-sweep-native-release', url + '/reaction', host, release)
    sweep = sweep_choice(attacker, combat, hit['reaction_prompt'], 'backup')
    staged = await request(client, 'oa-sweep-original-weapon', url + '/reaction', host, sweep)
    pending = await snapshot(db_session, session, combat, attacker, observer)
    primary, secondary = session.game_state['enemies']
    assert primary['hp_current'] == 91 and attacker.class_resources['superiority_dice_remaining'] == 2
    slots = {'1st': 0 if eligible else 1}
    staged_hp = 95 if not eligible else 100
    assert (secondary['hp_current'], secondary['spell_slots'], bool(staged.get('pending_counterspell'))) == (
        staged_hp, slots, visible), (
        'Secondary opportunity sweep did not retain the original paid defense', mode, secondary['hp_current'],
        secondary['spell_slots'], rolls)
    assert bool(get_turn_state(combat, 'backup').get('reaction_used')) is eligible
    assert get_turn_state(combat, attacker.id)['reaction_used']
    assert planner.await_count == 1 and rolls == ORIGINAL_ROLLS
    child = None
    if visible:
        assert combat.entity_positions['target'] == {'x': 7, 'y': 5}
        assert get_turn_state(combat, 'target')['movement_used'] == 1
        waiting = await request(client, 'oa-sweep-paid-root', url + '/ai-turn', host, original)
        assert waiting['pending_movement'] and waiting['pending_counterspell'] and waiting['pending_damage']
        assert not waiting.get('reaction_prompt')
        assert await request(client, 'oa-sweep-replayed-root', url + '/ai-turn', host, original) == waiting
        assert await request(client, 'oa-sweep-replayed-paid-choice', url + '/reaction', host, sweep) == staged
        board = await request(client, 'oa-sweep-wizard-board', url, guest)
        prompt = board['turn_states'][observer.id]['pending_spell_reaction']
        assert prompt['caster_id'] == 'backup' and prompt['spell_level'] == 1
        assert prompt['pending_reaction_id'] not in json.dumps([waiting, staged])
        decline = mode != 'shield-counterspell'
        child = counter_choice(observer, combat, prompt, 'decline' if decline else 'counterspell',
            **({} if decline else {'spell_slot_level': 3}))
        if shield:
            await request(client, 'oa-sweep-wrong-operator', url + '/reaction', host, child, status=403)
        assert await snapshot(db_session, session, combat, attacker, observer) == pending
        answer = await request(client, 'oa-sweep-owned-choice', url + '/reaction', guest, child)
    else:
        assert not staged.get('pending_movement')
    final = await request(client, 'oa-sweep-terminal-dash', url + '/ai-turn', host, original)
    end = await snapshot(db_session, session, combat, attacker, observer)
    primary, secondary = session.game_state['enemies']
    secondary_damage = 2 if not shield else 0 if mode in {'shield-automatic', 'shield-decline'} else 5
    assert primary['hp_current'] == 91 and secondary['hp_current'] == 100 - secondary_damage
    assert secondary['spell_slots'] == slots
    assert combat.entity_positions['target'] == {'x': 6, 'y': 5} and get_turn_state(combat, 'target')['movement_used'] == 2
    opportunity, = final['opportunity_attacks']
    assert opportunity['attack_result']['d20'] == 17 and opportunity['damage'] == 9
    summary = opportunity['sweeping_attack']
    assert summary['total_damage'] == secondary_damage and summary['damage_roll']['rolls'] == [5]
    if shield:
        blocked = secondary_damage == 0
        assert (summary['target_ac'], summary['hit']) == ((25, False) if blocked else (20, True))
        assert ('shield_spell' in secondary['conditions']) is blocked
        effect = summary.get('enemy_shield')
        assert bool(effect) is eligible
        if eligible:
            assert effect['outcome'] == ('resolved' if blocked else 'countered')
            assert effect['caster_id'] == 'backup' and effect['slot_level'] == 1 and effect['reaction_spent']
    if eligible:
        assert await request(client, 'oa-sweep-terminal-dash-repeated', url + '/ai-turn', host, original) == final
    for command in (release, sweep):
        settled = await request(client, 'oa-sweep-terminal-strike', url + '/reaction', host, command)
        assert not settled.get('pending_counterspell') and not settled.get('pending_movement')
        assert await request(client, 'oa-sweep-terminal-strike-repeat', url + '/reaction', host, command) == settled
    if child:
        assert await request(client, 'oa-sweep-terminal-choice-repeat', url + '/reaction', guest, child) == answer
        assert observer.spell_slots == {'3rd': int(decline)}
    assert await snapshot(db_session, session, combat, attacker, observer) == end
    assert planner.await_count == 1 and rolls == ORIGINAL_ROLLS
