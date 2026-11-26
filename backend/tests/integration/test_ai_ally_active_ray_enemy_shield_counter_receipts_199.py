"""Native AI split Ray keeps its saved attack and defenses through replay."""
from copy import deepcopy
import os
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.auth import create_token
from api.combat.schemas import ReactionRequest
from models import User
from services.ai_counterspell_service import identity
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_turn_state_service import save_turn_state
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.character_control_service import is_ai_controlled, set_character_control
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from services.enemy_shield_service import enemy_shield_payment_choice
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import enemy_row, saved
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


def ray_facts(row):
    roll = row['attack_roll']
    dice = ((row.get('dice_detail') or {}).get('base_roll') or {}).get('rolls', [])
    return row['target_id'], roll['d20'], roll['attack_total'], roll['target_ac'], roll['hit'], row['damage'], dice


async def owned_prompt(client, label, url, headers, observer, target):
    board = await request(client, label, url, headers)
    prompt = board['turn_states'][observer.id]['pending_spell_reaction']
    assert prompt['trigger'] == 'spell_cast' and prompt['caster_id'] == target and prompt['spell_level'] == 1
    assert [option['spell_slot_level'] for option in prompt['options']] == [3]
    for private in ('ai_spell_continuation', 'ray_sequence', 'pending_snapshot'):
        assert private not in str(board)
    return prompt


@pytest.mark.integration
@pytest.mark.parametrize('mode', ['decline', 'counterspell', 'double', 'exhausted'])
async def test_delegated_active_ray_resumes_original_ai_command_after_enemy_shield(
        client, db_session, shield_battle, recorded_dice, monkeypatch, mode):
    session, caster, combat, headers, _, observer = shield_battle
    label = f'delegated-ray-{mode}'
    if directory := os.environ.get('C199_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    slot = int(mode != 'exhausted')
    double = mode == 'double'
    blocked = mode == 'decline'
    countered = mode in {'counterspell', 'double'}
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Scorching Ray']
    caster.spell_slots = {'2nd': 2}
    caster.equipment = {}
    observer.char_class, observer.level = 'Wizard', 5
    observer.derived = calc_derived('Wizard', 5, observer.ability_scores)
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.spell_slots = {'3rd': 1}
    observer.equipment = {}
    set_character_control(session, observer, user_id=session.user_id)

    first = enemy_row('target', 'First Ray Target', shield=True)
    second = enemy_row('second-shield', 'Second Ray Shield Wizard', shield=True)
    second['spell_slots'] = {'1st': slot}
    session.game_state = {**session.game_state, 'enemies': [first, second]}
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, observer.id: {'x': 18, 'y': 5},
        'target': {'x': 7, 'y': 5}, 'second-shield': {'x': 9, 'y': 8}}
    combat.turn_order = [*combat.turn_order,
        {'character_id': 'second-shield', 'name': second['name'], 'is_enemy': True}]
    await db_session.commit()
    assert not is_ai_controlled(session, caster)
    url = f'/game/combat/{session.id}'
    control_route = f'/game/sessions/{session.id}/characters/{caster.id}/controller'
    control = await request(client, f'{label}-real-handoff', control_route,
                            headers, {'kind': 'ai', 'policy': 'assist'})
    assert control['controller']['kind'] == 'ai'
    await db_session.refresh(session)
    assert is_ai_controlled(session, caster) and not is_ai_controlled(session, observer)

    split = ['target', 'second-shield', 'target']
    plan = AsyncMock(return_value={'action_type': 'spell', 'action_name': '灼热射线', 'spell_level': 2,
        'target_id': 'target', '_ray_targets': split, '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', plan)
    monkeypatch.setattr('api.combat.ai_turn_attack.narrate_batch', AsyncMock(return_value=['']))
    set_dice, rolls = recorded_dice
    # Generate damage only when its ray hits. Every variant gives the final ray 7.
    set_dice(d20=[10 if double else 14, 10, 14],
             damage=[2, 3, 3, 4] if blocked or double else [2, 3, 4, 5, 3, 4])
    before = await saved(db_session, session, combat, caster, observer)
    assert before['caster_slots'] == {'2nd': 2} and before['operator_slots'] == {'3rd': 1} and not rolls
    assert [enemy['hp_current'] for enemy in before['enemies'].values()] == [100, 100]
    eligible = ('1st', 1) if slot else None
    assert enemy_shield_payment_choice(session, combat, before['enemies']['second-shield'],
        {'d20': 10, 'hit': True, 'target_ac': 15, 'attack_total': 16}) == eligible

    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    assert ai['expected_turn_token'] == f'1:0:{caster.id}'
    response = await request(client, f'{label}-original-ai-turn', url + '/ai-turn', headers, ai)
    after = await saved(db_session, session, combat, caster, observer)
    caster_turn = after['turn_states'][caster.id]
    result = (response.get('dice_result') or {}).get('dice') or {}
    facts = {'hp': {key: enemy['hp_current'] for key, enemy in after['enemies'].items()},
        'enemy_slots': {key: enemy['spell_slots'] for key, enemy in after['enemies'].items()},
        'caster_slots': after['caster_slots'], 'observer_slots': after['operator_slots'],
        'action_used': caster_turn['action_used'], 'dice': rolls, 'rays': result.get('rays', []),
        'pending_counterspell': response.get('pending_counterspell'),
        'pending_defense': response.get('pending_defense'), 'next_turn_index': response['next_turn_index'],
        'actual_turn_index': combat.current_turn_index, 'eligible_payment': eligible, 'ai_request': ai,
        'actor_is_enemy': response.get('actor_is_enemy'), 'plan_calls': plan.await_count, 'target_order': split}
    capture(f'{label}-observed', facts)
    assert caster_turn['action_used'] and after['caster_slots'] == {'2nd': 1}
    assert after['operator_slots'] == {'3rd': 1} and plan.await_count == 1
    assert response['actor_id'] == caster.id and 'ray_sequence' not in str(response)

    child_commands = []
    ai_key = identity(str(combat.id), ai['expected_turn_token'])
    first_phase_dice = [(20, 10)] if double else [(20, 14), (6, 2), (6, 3), (20, 10)]
    if slot:
        assert facts['pending_counterspell'] and facts['pending_defense'], facts
        assert facts['hp'] == {'target': 100 if double else 95, 'second-shield': 100}
        assert facts['enemy_slots'] == {'target': {'1st': int(not double)}, 'second-shield': {'1st': int(double)}}
        assert facts['actual_turn_index'] == facts['next_turn_index'] == 0
        assert rolls == first_phase_dice
        target = 'target' if double else 'second-shield'
        assert after['turn_states'][target]['reaction_used']
        continuation = after['turn_states'][caster.id]['ai_spell_continuation']
        hit = continuation['hit_resolution']
        assert continuation['turn_token'] == ai['expected_turn_token']
        assert continuation['decision']['_ray_targets'] == split
        assert hit['spell_target'] == target
        seq = hit['ray_sequence']
        assert seq['index'] == (0 if double else 1) and seq['targets'] == split
        saved_attack = hit['attack_roll']
        assert (saved_attack['d20'], saved_attack['attack_total'], saved_attack['target_ac']) == (10, 16, 15)
        assert saved_attack['hit'] and not saved_attack['disadvantage']
        assert [ray_facts(row) for row in seq['results']] == ([] if double else [
            ('target', 14, 20, 15, True, 5, [2, 3])])
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == target and window.turn_token == ai['expected_turn_token']
        assert [(row.caster_id, row.side, row.spell_level) for row in window.stack] == [(target, 'enemy', 1)]
        original_receipt = combat_receipt(session, ai_key)
        original_fingerprint = combat_command_fingerprint(ai)
        assert original_receipt.actor_character_id == caster.id and original_receipt.combat_id == combat.id
        assert original_receipt.fingerprint == original_fingerprint
        capture(f'{label}-checkpoint', {**facts, 'saved_attack': saved_attack,
            'first_rays': [ray_facts(row) for row in seq['results']], 'ray_index': seq['index'],
            'original_fingerprint': original_fingerprint, 'origin_key': ai_key})

        pending_ai = await request(client, f'{label}-waiting-ai', url + '/ai-turn', headers, ai)
        assert pending_ai['pending_counterspell'] and pending_ai['pending_defense'] and pending_ai['next_turn_index'] == 0
        assert await request(client, f'{label}-waiting-ai-again', url + '/ai-turn', headers, ai) == pending_ai
        ward = await owned_prompt(client, f'{label}-reload-board', url, headers, observer, target)
        choice_type = 'decline' if blocked or double else 'counterspell'
        child_body = counter_choice(observer, combat, ward, choice_type,
            **({'spell_slot_level': 3} if choice_type == 'counterspell' else {}))
        await request(client, f'{label}-wrong-shield-target', url + '/reaction', headers,
                      {**child_body, 'target_id': 'second-shield' if double else 'target'}, status=409)
        await request(client, f'{label}-wrong-turn-id', url + '/ai-turn', headers,
                      {**ai, 'expected_turn_token': f'10:0:{caster.id}'}, status=409)
        if mode == 'counterspell':
            outsider = User(id=str(uuid4()), username=f'c199-{uuid4().hex[:10]}', password_hash='unused')
            db_session.add(outsider)
            await db_session.commit()
            denied = {'Authorization': f'Bearer {create_token(outsider.id, outsider.username)}'}
            await request(client, f'{label}-outsider-root', url + '/ai-turn', denied, ai, status=403)
            await request(client, f'{label}-outsider-child', url + '/reaction', denied, child_body, status=403)
        assert await saved(db_session, session, combat, caster, observer) == after and rolls == first_phase_dice

        if mode == 'counterspell':
            actions = read_gameplay_state(session)
            actions.adjudication.combat_commands[ai_key].fingerprint = '0' * 64
            write_gameplay_state(session, actions)
            await db_session.commit()
            stale = await saved(db_session, session, combat, caster, observer)
            await request(client, f'{label}-fingerprint-root-mismatch', url + '/ai-turn', headers, ai, status=409)
            await request(client, f'{label}-fingerprint-child-mismatch', url + '/reaction', headers, child_body, status=409)
            assert await saved(db_session, session, combat, caster, observer) == stale and rolls == first_phase_dice
            actions = read_gameplay_state(session)
            actions.adjudication.combat_commands[ai_key].fingerprint = original_fingerprint
            write_gameplay_state(session, actions)
            await db_session.commit()

            forged_turn = deepcopy(after['turn_states'][caster.id])
            forged_turn['ai_spell_continuation']['hit_resolution']['ray_sequence']['index'] = 2
            save_turn_state(combat, caster.id, forged_turn)
            await db_session.commit()
            stale = await saved(db_session, session, combat, caster, observer)
            await request(client, f'{label}-cursor-child-mismatch', url + '/reaction', headers, child_body, status=409)
            assert await saved(db_session, session, combat, caster, observer) == stale and rolls == first_phase_dice
            save_turn_state(combat, caster.id, after['turn_states'][caster.id])
            await db_session.commit()

        child = await request(client, f'{label}-real-counter-child', url + '/reaction', headers, child_body)
        child_commands.append(child_body)
        effect = child['reaction_effect']
        assert effect['caster_id'] == target and effect['counterspelled'] is (choice_type == 'counterspell')
        assert effect['hit_blocked'] is (choice_type == 'decline')
        if double:
            pending_next = await saved(db_session, session, combat, caster, observer)
            assert child['pending_counterspell'] and child['pending_defense']
            assert pending_next['caster_slots'] == {'2nd': 1} and pending_next['operator_slots'] == {'3rd': 1}
            assert [enemy['hp_current'] for enemy in pending_next['enemies'].values()] == [100, 100]
            assert [enemy['spell_slots'] for enemy in pending_next['enemies'].values()] == [{'1st': 0}, {'1st': 0}]
            assert rolls == [(20, 10), (20, 10)] and combat.current_turn_index == 0
            assert 'shield_spell' in pending_next['enemies']['target']['conditions']
            capture(f'{label}-second-checkpoint', {'hp': [100, 100], 'enemy_slots': [{'1st': 0}, {'1st': 0}],
                'dice': list(rolls), 'observer_slots': pending_next['operator_slots']})
            assert await request(client, f'{label}-first-counter-still-waiting', url + '/reaction',
                                 headers, child_body) == child
            following = await request(client, f'{label}-same-root-second-window', url + '/ai-turn', headers, ai)
            assert following['reaction_prompt']['caster_id'] == 'second-shield'
            ward = await owned_prompt(client, f'{label}-second-paid-board', url, headers, observer, 'second-shield')
            second_body = counter_choice(observer, combat, ward, 'counterspell', spell_slot_level=3)
            child = await request(client, f'{label}-second-real-counter-child', url + '/reaction', headers, second_body)
            child_commands.append(second_body)
            assert child['reaction_effect']['caster_id'] == 'second-shield' and child['reaction_effect']['counterspelled']
        assert not child.get('pending_counterspell') and not child.get('pending_defense')
        terminal = await request(client, f'{label}-terminal-ai', url + '/ai-turn', headers, ai)
    else:
        assert not facts['pending_counterspell'] and not facts['pending_defense']
        terminal = response

    assert not terminal.get('pending_counterspell') and not terminal.get('pending_defense')
    assert terminal['next_turn_index'] == 1 and terminal['round_number'] == 1
    assert terminal['actor_id'] == caster.id
    terminal_dice = (terminal.get('dice_result') or {}).get('dice') or {}
    rays = terminal_dice['rays']
    assert [row['index'] for row in rays] == [1, 2, 3]
    if double:
        expected = [('target', 10, 16, 20, False, 0, []), ('second-shield', 10, 16, 15, True, 5, [2, 3]),
                    ('target', 14, 20, 20, True, 7, [3, 4])]
    elif blocked:
        expected = [('target', 14, 20, 15, True, 5, [2, 3]), ('second-shield', 10, 16, 20, False, 0, []),
                    ('target', 14, 20, 15, True, 7, [3, 4])]
    else:
        expected = [('target', 14, 20, 15, True, 5, [2, 3]), ('second-shield', 10, 16, 15, True, 9, [4, 5]),
                    ('target', 14, 20, 15, True, 7, [3, 4])]
    assert [ray_facts(row) for row in rays] == expected
    expected_dice = [die for row in expected for die in [(20, row[1])] + [(6, value) for value in row[6]]]
    assert terminal['damage'] == sum(row[5] for row in expected) and rolls == expected_dice
    effects = terminal_dice.get('enemy_shields', [])
    expected_effects = [(1, 'target', True, False)] if double else []
    if slot:
        expected_effects += [(2, 'second-shield', blocked, countered)]
    assert [(row['ray_index'], row['caster_id'], row['hit_blocked'], row['counterspelled'])
            for row in effects] == expected_effects
    assert all(row['slot_used'] == '1st' and row['slot_level'] == 1 for row in effects)

    finished = await saved(db_session, session, combat, caster, observer)
    assert combat.current_turn_index == 1 and plan.await_count == 1
    assert finished['caster_slots'] == {'2nd': 1} and finished['operator_slots'] == {'3rd': int(not countered)}
    assert finished['turn_states'][caster.id]['action_used']
    assert not finished['turn_states'][caster.id].get('ai_spell_continuation')
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    hp = {key: entry['hp_current'] for key, entry in finished['enemies'].items()}
    slots = {key: entry['spell_slots'] for key, entry in finished['enemies'].items()}
    assert hp == {'target': 93 if double else 88, 'second-shield': 95 if double else 100 if blocked else 91}
    assert slots == {'target': {'1st': int(not double)}, 'second-shield': {'1st': 0}}
    assert ('shield_spell' in finished['enemies']['target']['conditions']) is double
    assert ('shield_spell' in finished['enemies']['second-shield']['conditions']) is blocked
    capture(f'{label}-terminal', {'hp': hp, 'enemy_slots': slots, 'caster_slots': finished['caster_slots'],
        'observer_slots': finished['operator_slots'], 'dice': rolls, 'rays': rays, 'effects': effects})

    if slot:
        assert combat_receipt(session, ai_key).fingerprint == original_fingerprint
        for index in range(2):
            assert await request(client, f'{label}-exact-terminal-ai-{index}', url + '/ai-turn', headers, ai) == terminal
        for index, original in enumerate(child_commands):
            receipt = combat_receipt(session, f"reaction:{original['pending_reaction_id']}")
            assert receipt.actor_character_id == observer.id
            assert receipt.fingerprint == combat_command_fingerprint(reaction_command_payload(ReactionRequest(**original)))
            old = await request(client, f'{label}-exact-terminal-child-{index}-first', url + '/reaction', headers, original)
            assert not old.get('pending_counterspell') and not old.get('pending_defense')
            assert old['dice_result']['dice']['rays'] == rays
            assert await request(client, f'{label}-exact-terminal-child-{index}-again', url + '/reaction',
                                 headers, original) == old
    else:
        await request(client, f'{label}-finished-ai-is-stale', url + '/ai-turn', headers, ai, status=409)
    assert await saved(db_session, session, combat, caster, observer) == finished and plan.await_count == 1
