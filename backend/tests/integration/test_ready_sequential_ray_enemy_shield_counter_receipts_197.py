"""Sequential Ready rays retain the actual second defender and original Dash receipts."""
from copy import deepcopy
import os
from uuid import uuid4

import pytest

from api.auth import create_token
from api.combat.schemas import MoveRequest, ReactionRequest, ReadyActionRequest
from models import User
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_evasive_service import move_command_payload
from services.combat_grid_service import chebyshev_distance
from services.combat_movement_frame_service import movement_frame
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_ready_spell_hit_service import FRAME
from services.enemy_shield_service import enemy_shield_payment_choice
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ray_target_choice import choice as pick_ray
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request, saved
from tests.integration.test_ready_scorching_ray_enemy_shield_counter_receipts_196 import prepare_ray_battle
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('decision,finish', [
    ('decline', 'continue'), ('decline', 'stop'), ('counterspell', 'continue'),
    ('counterspell', 'stop'), ('counterspell', 'continue-double-shield'), ('exhausted', 'stop'),
])
async def test_sequential_ready_ray_preserves_paid_second_defense_and_original_third_choice(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, decision, finish):
    session, caster, combat, headers, _, observer = shield_battle
    label = f'sequential-{decision}-{finish}'
    if directory := os.environ.get('C197_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    slot = int(decision != 'exhausted')
    blocked, countered = decision == 'decline', decision == 'counterspell'
    continues = finish.startswith('continue')
    mover_shielded = finish == 'continue-double-shield'
    url, _, planner = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent, monkeypatch,
        'dash', ready=False)
    await prepare_ray_battle(db_session, shield_battle, adjacent=False, can_counter=True, shield_slots=1)
    enemies = deepcopy(session.game_state['enemies'])
    defender = enemies[1]
    defender.update(name='Second Shield wizard', char_class='Wizard', level=5, equipment={}, class_resources={},
        conditions=[], ability_scores=deepcopy(enemies[0]['ability_scores']), known_spells=['Shield'],
        prepared_spells=['Shield'], spell_slots={'1st': slot}, derived={'ac': 15, 'hp_max': 100})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.turn_order = [*combat.turn_order, {'character_id': 'backup', 'name': defender['name'], 'is_enemy': True}]
    combat.entity_positions = {**combat.entity_positions, 'backup': {'x': 9, 'y': 8}}
    await db_session.commit()
    assert chebyshev_distance(combat.entity_positions[caster.id], combat.entity_positions['backup']) == 4
    assert chebyshev_distance(combat.entity_positions[observer.id], combat.entity_positions['backup']) == 9

    rng, rolls = recorded_dice
    # At total 20 the original mover has no new Shield window. The alternate
    # third ray tests the other NPC's already-active Shield against total 15.
    third_d20 = 14 if countered and not mover_shielded else 9
    rng(d20=[14, 10, third_d20], damage=[2, 3, 4, 5, 1, 6])
    ready = await combat_turn_intent(session.id, {'entity_id': caster.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'spell_name': 'Scorching Ray', 'spell_level': 2,
        'ray_targeting': 'sequential'})
    declared = await request(client, f'{label}-ready', url + '/ready-action', headers, ready)
    assert declared['turn_state']['action_used'] and not declared['turn_state']['reaction_used']
    for turn in (1, 2):
        ended = await request(client, f'{label}-end-{turn}', url + '/end-turn', headers,
            await combat_turn_intent(session.id))
        assert ended['next_turn_index'] == turn
    await db_session.refresh(combat)
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    assert ai['expected_turn_token'] == '1:2:target'
    opening = await request(client, f'{label}-original-ai', url + '/ai-turn', headers, ai)
    assert opening['reaction_prompt']['trigger'] == 'readied_spell' and not rolls
    assert opening['entity_positions']['target'] == {'x': 7, 'y': 5}
    release = ready_choice(caster, combat, opening['reaction_prompt'], 'ready_spell')
    released = await request(client, f'{label}-release-first-ray', url + '/reaction', headers, release)
    prompt = released['reaction_prompt']
    assert released['pending_movement'] and prompt['trigger'] == 'ray_target_choice'
    assert prompt['ray_progress'] == {'current': 2, 'total': 3}
    assert 'backup' in {row['target_id'] for row in prompt['options']}
    before = await saved(db_session, session, combat, caster, observer)
    mover = movement_frame(combat, 'target', 0)
    frame = before['turns'][caster.id][FRAME]
    ray = frame['context']['pending']['ray_sequence']
    first, = ray['results']
    first_move_id = mover['request']['request_id']
    assert ray['index'] == 1 and ray['targets'] == ['target'] * 3
    assert mover['request']['entity_id'] == frame['ready_action']['_movement_owner_id'] == 'target'
    assert first['target_id'] == 'target' and first['attack_roll']['attack_total'] == 20 and first['damage'] == 5
    assert before['enemy']['hp_current'] == 95 and before['enemy']['spell_slots'] == {'1st': 1}
    assert before['game_state']['enemies'][1]['hp_current'] == 100 and caster.concentration is None
    assert before['attacker_slots'] == {'2nd': 1} and before['turns'][caster.id]['reaction_used']
    assert rolls == [(20, 14), (6, 2), (6, 3)]
    expected_offer = ('1st', 1) if slot else None
    assert enemy_shield_payment_choice(session, combat, before['game_state']['enemies'][1],
        {'d20': 10, 'hit': True, 'target_ac': 15, 'attack_total': 16}) == expected_offer

    selection = pick_ray(caster, combat, prompt, 'ray_target', 'backup')
    stage = await request(client, f'{label}-real-second-target-choice', url + '/reaction', headers, selection)
    after = await saved(db_session, session, combat, caster, observer)
    current_move = movement_frame(combat, 'target', 0)
    current_frame = after['turns'][caster.id][FRAME]
    current_ray = current_frame['context']['pending']['ray_sequence']
    choice_key = f"reaction:{selection['pending_reaction_id']}"
    choice_receipt = combat_receipt(session, choice_key)
    choice_payload = reaction_command_payload(ReactionRequest(**selection))
    assert choice_receipt.actor_character_id == caster.id and choice_receipt.combat_id == combat.id
    assert choice_receipt.fingerprint == combat_command_fingerprint(choice_payload)
    assert current_move['request']['request_id'] == first_move_id and current_move['request']['entity_id'] == 'target'
    assert current_frame['ready_action']['_movement_owner_id'] == 'target'
    assert current_ray['targets'] == ['target', 'backup', 'target'] and current_ray['results'][0] == first
    backup = after['game_state']['enemies'][1]
    actual_prompt = stage.get('reaction_prompt') or {}
    facts = {'current_ray_index': current_ray['index'], 'chosen_targets': current_ray['targets'],
        'completed_rays': current_ray['results'], 'second_attack': current_frame['context']['pending'].get('attack_roll'),
        'current_prompt': {key: actual_prompt.get(key) for key in ('trigger', 'ray_progress', 'caster_id')},
        'positions': {identity: after['positions'][identity] for identity in ('target', 'backup')},
        'hp': {'target': after['enemy']['hp_current'], 'backup': backup['hp_current']},
        'npc_slots': {'target': after['enemy']['spell_slots'], 'backup': backup['spell_slots']},
        'backup_payment_choice': expected_offer, 'caster_slots': after['attacker_slots'],
        'observer_slots': after['ally_slots'], 'original_movement_request': first_move_id,
        'movement_owner': current_move['request']['entity_id'], 'turn_token': ai['expected_turn_token'],
        'selection_receipt_key': choice_key, 'selection_fingerprint': choice_receipt.fingerprint,
        'pending_counterspell': stage.get('pending_counterspell', False),
        'pending_movement': stage.get('pending_movement', False), 'dice': rolls}
    capture(f'{label}-observed', facts)
    assert facts['pending_movement'] and after['turn_index'] == 2 and planner.await_count == 1
    assert facts['positions'] == {'target': {'x': 7, 'y': 5}, 'backup': {'x': 9, 'y': 8}}
    counter_child = None
    if slot:
        assert facts['pending_counterspell'], facts
        assert facts['hp'] == {'target': 95, 'backup': 100}
        assert facts['npc_slots'] == {'target': {'1st': 1}, 'backup': {'1st': 0}}
        assert after['turns']['backup']['reaction_used'] and not after['turns']['target']['reaction_used']
        assert current_ray['index'] == 1 and len(current_ray['results']) == 1
        assert current_ray.get('selected_index') == 1
        checkpoint_rolls = [(20, 14), (6, 2), (6, 3), (20, 10)]
        assert rolls == checkpoint_rolls
        picked_attack = current_frame['context']['pending']['attack_roll']
        assert (picked_attack['d20'], picked_attack['attack_total'], picked_attack['target_ac']) == (10, 16, 15)
        assert picked_attack['hit'] and not picked_attack['disadvantage']
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == 'backup' and window.cast_state['movement_owner_id'] == 'target'
        assert [(entry.caster_id, entry.side, entry.spell_level) for entry in window.stack] == [('backup', 'enemy', 1)]
        assert window.cast_state['parent_frame'] == current_frame
        assert window.cast_state['target_position'] == {'x': 9, 'y': 8}
        assert window.cast_state['movement_position'] == {'x': 7, 'y': 5}
        assert window.cast_state['caster_position'] == {'x': 5, 'y': 5}

        move_request = MoveRequest(**current_move['request'])
        assert move_request.expected_turn_token == ai['expected_turn_token'] and move_request.combat_id == combat.id
        declaration_key = f"ready:{ready['request_id']}"
        move_key = f'move:{move_request.request_id}'
        release_key = f"reaction:{release['pending_reaction_id']}"
        ai_key = f"ai-enemy-ready-spell-origin:{combat.id}:{ai['expected_turn_token']}"
        origins = {declaration_key: (caster.id, ReadyActionRequest(**ready).model_dump(exclude_none=True)),
            move_key: ('target', move_command_payload(move_request)), ai_key: ('target', ai),
            release_key: (caster.id, reaction_command_payload(ReactionRequest(**release))),
            choice_key: (caster.id, choice_payload)}
        fingerprints = {key: combat_command_fingerprint(payload) for key, (_, payload) in origins.items()}
        bound = {entry['key']: (entry['actor_id'], combat_command_fingerprint(entry['payload']))
                 for entry in window.cast_state['movement_receipts']}
        assert window.cast_state['ray_selection']['key'] == choice_key
        assert set(bound) == set(origins)
        for key, (actor, _) in origins.items():
            assert bound[key] == (actor, fingerprints[key])
            receipt = combat_receipt(session, key)
            assert receipt.actor_character_id == actor and receipt.combat_id == combat.id
            assert receipt.fingerprint == fingerprints[key]
        capture(f'{label}-bound-origins', {'fingerprints': fingerprints, 'ready_owner': 'target',
                 'shield_caster': 'backup', 'first': first, 'second_attack': picked_attack})

        opening_replayed = await request(client, f'{label}-waiting-actual-ai', url + '/ai-turn', headers, ai)
        assert opening_replayed['pending_movement'] and opening_replayed['pending_counterspell']
        assert await request(client, f'{label}-waiting-actual-ai-repeat', url + '/ai-turn',
                             headers, ai) == opening_replayed
        ready_replayed = await request(client, f'{label}-waiting-actual-release', url + '/reaction', headers, release)
        assert ready_replayed['pending_movement'] and ready_replayed['pending_counterspell']
        assert await request(client, f'{label}-waiting-actual-selection', url + '/reaction', headers, selection) == stage
        fresh = await request(client, f'{label}-reload-paid-second-shield', url, headers)
        ward_prompt = fresh['turn_states'][observer.id]['pending_spell_reaction']
        assert ward_prompt['caster_id'] == 'backup' and ward_prompt['spell_level'] == 1
        assert not fresh['turn_states'][caster.id].get('pending_attack_reaction')
        assert fresh['entities']['target']['hp_current'] == 95 and fresh['entities']['backup']['hp_current'] == 100
        for private in (FRAME, 'ray_sequence', 'movement_receipts'):
            assert private not in str(fresh) and private not in str(opening_replayed)

        counter_body = counter_choice(observer, combat, ward_prompt, decision,
            **({'spell_slot_level': 3} if countered else {}))
        await request(client, f'{label}-wrong-counter-actor', url + '/reaction', headers,
                      {**counter_body, 'character_id': caster.id}, status=409)
        await request(client, f'{label}-wrong-counter-target', url + '/reaction', headers,
                      {**counter_body, 'target_id': 'target'}, status=409)
        await request(client, f'{label}-changed-paid-ray-selection', url + '/reaction', headers,
                      {**selection, 'target_id': 'target'}, status=409)
        if label == 'sequential-counterspell-continue':
            outsider = User(id=str(uuid4()), username=f'c197-{uuid4().hex[:10]}', password_hash='unused')
            db_session.add(outsider)
            await db_session.commit()
            unauthorized = {'Authorization': f'Bearer {create_token(outsider.id, outsider.username)}'}
            await request(client, f'{label}-outside-session-counter', url + '/reaction', unauthorized, counter_body, status=403)
        assert await saved(db_session, session, combat, caster, observer) == after and rolls == checkpoint_rolls

        if label == 'sequential-counterspell-continue':
            for index, key in enumerate(origins):
                state = read_gameplay_state(session)
                state.adjudication.combat_commands[key].fingerprint = '0' * 64
                write_gameplay_state(session, state)
                await db_session.commit()
                tampered = await saved(db_session, session, combat, caster, observer)
                await request(client, f'{label}-stale-receipt-{index}', url + '/reaction', headers, counter_body,
                              status=409)
                assert await saved(db_session, session, combat, caster, observer) == tampered and rolls == checkpoint_rolls
                state = read_gameplay_state(session)
                state.adjudication.combat_commands[key].fingerprint = fingerprints[key]
                write_gameplay_state(session, state)
                await db_session.commit()

        counter_child = await request(client, f'{label}-original-shield-choice', url + '/reaction', headers, counter_body)
        assert counter_child['pending_movement'] and not counter_child.get('pending_counterspell')
        effect = counter_child['reaction_effect']
        assert effect['caster_id'] == 'backup' and effect['counterspelled'] is countered
        assert effect['hit_blocked'] is (not countered) and effect['slot_used'] == '1st'
        if countered:
            paid, = [entry for entry in effect['counterspell_events'] if entry['kind'] == 'paid']
            assert paid['caster_id'] == observer.id and paid['slot_level'] == 3
        await db_session.refresh(session)
        counter_receipt = combat_receipt(session, f"reaction:{counter_body['pending_reaction_id']}")
        assert counter_receipt.actor_character_id == observer.id
        assert counter_receipt.fingerprint == combat_command_fingerprint(
            reaction_command_payload(ReactionRequest(**counter_body)))
        upcoming = counter_child['reaction_prompt']
        assert await request(client, f'{label}-exact-counter-before-third', url + '/reaction',
                             headers, counter_body) == counter_child
        for name, endpoint, payload in (('ai', '/ai-turn', ai), ('release', '/reaction', release),
                                         ('second', '/reaction', selection)):
            current = await request(client, f'{label}-at-third-{name}', url + endpoint, headers, payload)
            assert current['pending_movement'] and not current.get('pending_counterspell')
            assert current['reaction_prompt']['pending_reaction_id'] == upcoming['pending_reaction_id']
    else:
        assert not facts['pending_counterspell'] and facts['hp'] == {'target': 95, 'backup': 91}
        upcoming = actual_prompt

    assert upcoming['trigger'] == 'ray_target_choice' and upcoming['ray_progress'] == {'current': 3, 'total': 3}
    before_third = await saved(db_session, session, combat, caster, observer)
    assert before_third['turn_index'] == 2 and before_third['positions']['target'] == {'x': 7, 'y': 5}
    assert before_third['positions']['backup'] == {'x': 9, 'y': 8}
    assert before_third['enemy']['hp_current'] == 95 and before_third['enemy']['spell_slots'] == {'1st': 1}
    second_target = before_third['game_state']['enemies'][1]
    assert second_target['hp_current'] == (100 if blocked else 91)
    assert ('shield_spell' in second_target['conditions']) is blocked
    assert second_target['spell_slots'] == {'1st': 0}
    assert before_third['ally_slots'] == {'3rd': 1 - int(countered)}
    sequence = before_third['turns'][caster.id][FRAME]['context']['pending']['ray_sequence']
    assert sequence['index'] == 2 and len(sequence['results']) == 2
    saved_first, saved_second = sequence['results']
    assert saved_first == first
    assert saved_second['target_id'] == 'backup' and saved_second['damage'] == (0 if blocked else 9)
    assert saved_second['attack_roll']['d20'] == 10 and saved_second['attack_roll']['attack_total'] == 16
    assert saved_second['attack_roll']['target_ac'] == (20 if blocked else 15)
    expected_dice = [(20, 14), (6, 2), (6, 3), (20, 10)] + ([] if blocked else [(6, 4), (6, 5)])
    assert rolls == expected_dice
    capture(f'{label}-before-third', {'first': saved_first, 'second': saved_second,
        'hp': {'target': before_third['enemy']['hp_current'], 'backup': second_target['hp_current']},
        'positions': {identity: before_third['positions'][identity] for identity in ('target', 'backup')},
        'backup_shield': blocked, 'dice': rolls})

    third_target = ('backup' if blocked else 'target') if continues else None
    third = pick_ray(caster, combat, upcoming, 'ray_target' if third_target else 'decline', third_target)
    if third_target:
        assert third_target in {option['target_id'] for option in upcoming['options']}
        await request(client, f'{label}-third-wrong-owner', url + '/reaction', headers,
                      {**third, 'character_id': observer.id}, status=409)
        assert await saved(db_session, session, combat, caster, observer) == before_third and rolls == expected_dice
    finished = await request(client, f'{label}-original-third-choice', url + '/reaction', headers, third)
    assert not finished.get('pending_movement') and not finished.get('pending_counterspell')
    assert finished['movement_result']['entity_positions']['target'] == {'x': 6, 'y': 5}
    original_ai = await request(client, f'{label}-terminal-original-ai', url + '/ai-turn', headers, ai)
    assert original_ai['entity_positions']['target'] == {'x': 6, 'y': 5} and original_ai['next_turn_index'] == 3
    assert not original_ai.get('pending_movement') and not original_ai.get('pending_counterspell')
    resolved, = finished['movement_result']['ready_action_results']
    rays = resolved['dice_detail']['rays']
    if slot:
        shield, *later_shields = resolved['dice_detail']['enemy_shields']
        assert bool(later_shields) is mover_shielded
        if later_shields:
            later, = later_shields
            assert later['ray_index'] == 3 and later['caster_id'] == 'target'
            assert later['hit_blocked'] and not later['counterspelled']
            assert later['slot_used'] == '1st' and later['slot_level'] == 1
        assert shield['ray_index'] == 2 and shield['caster_id'] == 'backup'
        assert shield['counterspelled'] is countered and shield['hit_blocked'] is blocked
    assert rays[:2] == [saved_first, saved_second]
    assert len(rays) == (3 if third_target else 2)
    if third_target:
        hit = not blocked and not mover_shielded
        last = rays[2]
        assert last['index'] == 3 and last['target_id'] == third_target and last['damage'] == (7 if hit else 0)
        assert last['attack_roll']['d20'] == third_d20 and last['attack_roll']['attack_total'] == third_d20 + 6
        assert last['attack_roll']['target_ac'] == (15 if hit else 20) and last['attack_roll']['hit'] is hit
        expected_dice += [(20, third_d20)] + ([(6, 1), (6, 6)] if hit else [])
    assert resolved['damage'] == sum(item['damage'] for item in rays) and rolls == expected_dice
    settled = await saved(db_session, session, combat, caster, observer)
    assert settled['enemy']['hp_current'] == (88 if third_target == 'target' and not mover_shielded else 95)
    assert settled['game_state']['enemies'][1]['hp_current'] == (100 if blocked else 91)
    assert settled['enemy']['spell_slots'] == {'1st': int(not mover_shielded)}
    assert settled['game_state']['enemies'][1]['spell_slots'] == {'1st': 0}
    assert ('shield_spell' in settled['enemy']['conditions']) is mover_shielded
    assert 'shield_spell' not in settled['game_state']['enemies'][1]['conditions']  # backup's own turn just began
    assert settled['attacker_slots'] == {'2nd': 1} and caster.concentration is None
    assert settled['ally_slots'] == {'3rd': 1 - int(countered)}
    assert settled['turns']['target']['action_used'] and settled['turns']['target']['movement_used'] == 2
    assert not movement_frame(combat, 'target', 0) and planner.await_count == 1
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    capture(f'{label}-terminal', {'rays': rays, 'dice': rolls, 'positions': {
        identity: settled['positions'][identity] for identity in ('target', 'backup')}, 'hp': {
        'target': settled['enemy']['hp_current'], 'backup': settled['game_state']['enemies'][1]['hp_current']},
        'observer_slots': settled['ally_slots'], 'turn_index': settled['turn_index'],
        'slots': {enemy['id']: enemy['spell_slots'] for enemy in settled['game_state']['enemies']},
        'enemy_shields': resolved['dice_detail'].get('enemy_shields', [])})

    exact = [('declaration', '/ready-action', ready, declared), ('third', '/reaction', third, finished)]
    if slot:
        exact.append(('ai', '/ai-turn', ai, original_ai))
        exact.append(('shield', '/reaction', counter_body, None))
    exact += [('release', '/reaction', release, None), ('second', '/reaction', selection, None)]
    for name, endpoint, payload, final_body in exact:
        repeated = await request(client, f'{label}-exact-terminal-{name}-first', url + endpoint, headers, payload)
        assert not repeated.get('pending_movement') and not repeated.get('pending_counterspell')
        if final_body is not None:
            assert repeated == final_body
        else:
            assert repeated['movement_result']['ready_action_results'][0]['dice_detail']['rays'] == rays
        assert await request(client, f'{label}-exact-terminal-{name}-again', url + endpoint, headers, payload) == repeated
    assert await saved(db_session, session, combat, caster, observer) == settled and rolls == expected_dice
