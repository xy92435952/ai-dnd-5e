"""Native Ready Scorching Ray resumes the saved hit and AI move after NPC Shield."""
from copy import deepcopy
import os
from uuid import uuid4

import pytest

from api.combat.schemas import MoveRequest, ReactionRequest, ReadyActionRequest
from services.character_control_service import set_character_control
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_evasive_service import move_command_payload
from services.combat_movement_frame_service import movement_frame
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_ready_spell_concentration_service import ready_spell_concentration_matches
from services.combat_ready_spell_hit_service import FRAME
from services.combat_turn_state_service import save_turn_state
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request, saved
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
CHOSEN_D20 = [10, 14, 9]
RAW_NORMAL = [[10], [14], [9]]
RAW_DISADVANTAGE = [[16, 10], [18, 14], [19, 9]]
DAMAGE_DICE = [[2, 3], [4, 5], [1, 6]]


async def prepare_ray_battle(db, battle, *, adjacent, can_counter, shield_slots):
    session, caster, combat, _, _, observer = battle
    combat.current_turn_index = 0
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.equipment = {}
    caster.known_spells = caster.prepared_spells = ['Scorching Ray']
    caster.spell_slots = {'2nd': 2}
    observer.char_class, observer.level = 'Wizard', 5
    observer.derived = calc_derived('Wizard', 5, observer.ability_scores)
    observer.equipment = {}
    observer.known_spells = observer.prepared_spells = ['Counterspell'] if can_counter else []
    observer.spell_slots = {'3rd': 1} if can_counter else {}
    set_character_control(session, observer, user_id=session.user_id)
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    enemy.update(name='Moving Shield wizard', char_class='Wizard', level=5, equipment={}, class_resources={},
                 ability_scores={'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10},
                 known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': shield_slots})
    enemy['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    # The observer is 65 ft from the original caster, then 55 or 60 ft from the moving Shield wizard.
    combat.entity_positions = {**combat.entity_positions,
        caster.id: {'x': 6, 'y': 6} if adjacent else {'x': 5, 'y': 5},
        observer.id: {'x': 19 if adjacent else 18, 'y': 5}}
    await db.commit()


def ray_facts(state, rolls):
    enemy_turn = state['turns']['target']
    return {'hp': state['enemy']['hp_current'], 'untouched_backup_hp': state['game_state']['enemies'][1]['hp_current'],
            'enemy_slots': state['enemy']['spell_slots'], 'shield': 'shield_spell' in state['enemy']['conditions'],
            'position': state['positions']['target'], 'caster_slots': state['attacker_slots'],
            'observer_slots': state['ally_slots'], 'enemy_reaction_used': enemy_turn['reaction_used'],
            'movement_used': enemy_turn['movement_used'], 'movement_max': enemy_turn['movement_max'],
            'enemy_action_used': enemy_turn['action_used'], 'turn_index': state['turn_index'], 'dice': rolls.copy()}


@pytest.mark.parametrize('controller,decision', [
    ('human', 'decline'), ('human', 'counterspell'),
    ('ai', 'decline'), ('ai', 'counterspell'), ('ai', 'automatic'), ('human', 'exhausted'),
])
async def test_ready_scorching_ray_preserves_each_attack_through_enemy_shield(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, controller, decision):
    session, caster, combat, headers, _, observer = shield_battle
    label = f'ray-{controller}-{decision}'
    if directory := os.environ.get('C196_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    url, _, planner = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent, monkeypatch,
                                             'dash', ready=False)
    adjacent = controller == 'ai'
    trigger_point = {'x': 7, 'y': 6 if adjacent else 5}
    terminal_point = trigger_point if adjacent else {'x': 6, 'y': 5}
    can_counter = decision in {'counterspell', 'decline'}
    shield_slots = int(decision != 'exhausted')
    await prepare_ray_battle(db_session, shield_battle, adjacent=adjacent, can_counter=can_counter,
                             shield_slots=shield_slots)
    rng, rolls = recorded_dice
    raw_d20 = RAW_DISADVANTAGE if adjacent else RAW_NORMAL
    rng(d20=[value for dice in raw_d20 for value in dice], damage=[value for dice in DAMAGE_DICE for value in dice])

    ready = await combat_turn_intent(session.id, {'entity_id': caster.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'spell_name': 'Scorching Ray', 'spell_level': 2,
        **({'trigger_match': 'enters_reach'} if adjacent else {})})
    declared = await request(client, f'{label}-original-declaration', url + '/ready-action', headers, ready)
    initial = await saved(db_session, session, combat, caster, observer)
    hold = initial['turns'][caster.id]['ready_action']
    assert ready_spell_concentration_matches(hold, caster.concentration)
    assert declared['turn_state']['action_used'] and not declared['turn_state']['reaction_used']
    assert initial['attacker_slots'] == {'2nd': 1} and initial['enemy']['hp_current'] == 100 and not rolls
    declaration_key = f"ready:{ready['request_id']}"
    declaration_payload = ReadyActionRequest(**ready).model_dump(exclude_none=True)
    declaration = combat_receipt(session, declaration_key)
    assert declaration.actor_character_id == caster.id
    assert declaration.fingerprint == combat_command_fingerprint(declaration_payload)
    for turn in (1, 2):
        ended = await request(client, f'{label}-end-turn-{turn}', url + '/end-turn', headers,
                              await combat_turn_intent(session.id))
        assert ended['next_turn_index'] == turn
    if controller == 'ai':
        handed = await request(client, f'{label}-controller-handoff',
                               f'/game/sessions/{session.id}/characters/{caster.id}/controller',
                               headers, {'kind': 'ai', 'policy': 'assist'})
        assert handed['controller']['kind'] == 'ai'
    await db_session.refresh(combat)
    ai = {'expected_turn_token': turn_token(combat), 'combat_id': combat.id}
    assert ai['expected_turn_token'] == '1:2:target'
    opening = await request(client, f'{label}-original-ai-dash', url + '/ai-turn', headers, ai)
    release = None
    stage = opening
    if controller == 'human':
        assert opening['pending_movement'] and opening['reaction_prompt']['trigger'] == 'readied_spell'
        assert opening['reaction_prompt']['reactor_character_id'] == caster.id
        assert opening['entity_positions']['target'] == trigger_point and not rolls
        release = ready_choice(caster, combat, opening['reaction_prompt'], 'ready_spell')
        stage = await request(client, f'{label}-original-ready-release', url + '/reaction', headers, release)

    at_stage = await saved(db_session, session, combat, caster, observer)
    stage_facts = ray_facts(at_stage, rolls)
    capture(f'{label}-checkpoint', stage_facts)
    first_rolls = [(20, value) for value in raw_d20[0]]
    child, child_command, move_key = None, None, None
    if can_counter:
        assert stage.get('pending_counterspell') and stage.get('pending_movement'), stage_facts
        assert stage['pending_defense'] and not stage.get('pending_damage')
        assert stage_facts == {'hp': 100, 'untouched_backup_hp': 100, 'enemy_slots': {'1st': 0}, 'shield': False,
            'position': trigger_point, 'caster_slots': {'2nd': 1}, 'observer_slots': {'3rd': 1},
            'enemy_reaction_used': True, 'movement_used': 1, 'movement_max': 12,
            'enemy_action_used': True, 'turn_index': 2, 'dice': first_rolls}
        assert caster.concentration is None and at_stage['turns'][caster.id]['reaction_used']
        source_frame = at_stage['turns'][caster.id][FRAME]
        original = source_frame['context']['pending']
        assert source_frame['target_id'] == 'target' and source_frame['ready_action']['actor_id'] == caster.id
        assert original['ray_sequence']['index'] == 0 and original['ray_sequence']['targets'] == ['target'] * 3
        assert not original['ray_sequence']['results'] and not original.get('ray_damage')
        saved_first = original['attack_roll']
        assert (saved_first['d20'], saved_first['attack_total'], saved_first['target_ac']) == (10, 16, 15)
        assert saved_first['hit'] and saved_first['disadvantage'] is adjacent
        assert saved_first.get('d20_rolls', [saved_first['d20']]) == raw_d20[0]

        movement = movement_frame(combat, 'target', 0)
        move = MoveRequest(**movement['request'])
        assert move.entity_id == 'target' and move.combat_id == combat.id
        assert move.expected_turn_token == ai['expected_turn_token']
        assert move.request_id == at_stage['turns']['target']['ai_attack_continuation']['movement']['request_id']
        move_key = f'move:{move.request_id}'
        ai_origin = f"ai-enemy-ready-spell-origin:{combat.id}:{ai['expected_turn_token']}"
        origins = [(declaration_key, caster.id, declaration_payload), (move_key, 'target', move_command_payload(move)),
                   (ai_origin, 'target', ai)]
        if release:
            origins.append((f"reaction:{release['pending_reaction_id']}", caster.id,
                            reaction_command_payload(ReactionRequest(**release))))
        fingerprints = {key: combat_command_fingerprint(body) for key, _, body in origins}
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert [(entry.caster_id, entry.side, entry.spell_level) for entry in window.stack] == [('target', 'enemy', 1)]
        assert window.cast_state['parent_frame'] == source_frame
        bound = {entry['key']: (entry['actor_id'], combat_command_fingerprint(entry['payload']))
                 for entry in window.cast_state['movement_receipts']}
        assert set(bound) == set(fingerprints)
        for key, actor, _ in origins:
            stored = combat_receipt(session, key)
            assert stored.actor_character_id == actor and stored.combat_id == combat.id
            assert bound[key] == (actor, fingerprints[key]) and stored.fingerprint == fingerprints[key]
        capture(f'{label}-bound-origin', {'fingerprints': fingerprints, 'public_ray_facts': {
            'cursor': original['ray_sequence']['index'], 'target': source_frame['target_id'], 'first_attack': saved_first}})

        paused = await request(client, f'{label}-waiting-ai-replay', url + '/ai-turn', headers, ai)
        assert paused['pending_movement'] and paused['pending_counterspell'] and paused['next_turn_index'] == 2
        if controller == 'ai':
            assert paused == opening
        assert await request(client, f'{label}-exact-waiting-ai-replay', url + '/ai-turn', headers, ai) == paused
        if release:
            assert await request(client, f'{label}-waiting-ready-replay', url + '/reaction', headers, release) == stage

        board = await request(client, f'{label}-reload-board', url, headers)
        own = board['turn_states'][observer.id]['pending_spell_reaction']
        assert own['trigger'] == 'spell_cast' and own['caster_id'] == 'target' and own['spell_level'] == 1
        assert board['entities']['target']['hp_current'] == board['entities']['backup']['hp_current'] == 100
        for private in (FRAME, 'ray_sequence', 'movement_receipts'):
            assert private not in str(board) and private not in str(paused)
        child_command = counter_choice(observer, combat, own, decision,
                                       **({'spell_slot_level': 3} if decision == 'counterspell' else {}))
        await request(client, f'{label}-forged-counter-target', url + '/reaction', headers,
                      {**child_command, 'target_id': 'backup'}, status=409)
        await request(client, f'{label}-stale-ai-token', url + '/ai-turn', headers,
                      {**ai, 'expected_turn_token': '90:2:target'}, status=409)
        assert await saved(db_session, session, combat, caster, observer) == at_stage and rolls == first_rolls

        if decision == 'counterspell':
            for number, (key, _, _) in enumerate(origins):
                state = read_gameplay_state(session)
                state.adjudication.combat_commands[key].fingerprint = '0' * 64
                write_gameplay_state(session, state)
                await db_session.commit()
                tampered = await saved(db_session, session, combat, caster, observer)
                await request(client, f'{label}-stale-saved-receipt-{number}', url + '/reaction', headers,
                              child_command, status=409)
                assert await saved(db_session, session, combat, caster, observer) == tampered and rolls == first_rolls
                state = read_gameplay_state(session)
                state.adjudication.combat_commands[key].fingerprint = fingerprints[key]
                write_gameplay_state(session, state)
                await db_session.commit()

            stale_turn = deepcopy(at_stage['turns'][caster.id])
            stale_turn[FRAME]['context']['pending']['ray_sequence']['index'] = 1
            save_turn_state(combat, caster.id, stale_turn)
            await db_session.commit()
            tampered = await saved(db_session, session, combat, caster, observer)
            await request(client, f'{label}-stale-ray-cursor', url + '/reaction', headers, child_command, status=409)
            assert await saved(db_session, session, combat, caster, observer) == tampered and rolls == first_rolls
            save_turn_state(combat, caster.id, at_stage['turns'][caster.id])
            await db_session.commit()

        child = await request(client, f'{label}-actual-counter-child', url + '/reaction', headers, child_command)
        assert child['reaction_effect']['counterspelled'] is (decision == 'counterspell')
        assert not child.get('pending_counterspell') and not child.get('pending_movement')
        await db_session.refresh(session)
        child_receipt = combat_receipt(session, f"reaction:{child_command['pending_reaction_id']}")
        assert child_receipt.actor_character_id == observer.id
        encoded_child = reaction_command_payload(ReactionRequest(**child_command))
        assert child_receipt.fingerprint == combat_command_fingerprint(encoded_child)
        terminal = await request(client, f'{label}-terminal-ai', url + '/ai-turn', headers, ai)
    else:
        assert not stage.get('pending_counterspell') and not stage.get('pending_movement')
        terminal = opening if controller == 'ai' else stage['movement_result']

    assert not terminal.get('pending_counterspell') and not terminal.get('pending_movement')
    if decision != 'exhausted':
        assert terminal['next_turn_index'] == 0 and terminal['round_number'] == 2
    resolved, = terminal['ready_action_results']
    assert resolved['actor_id'] == caster.id and resolved['target_id'] == 'target'
    assert resolved['spell_level'] == 2 and resolved['turn_state']['reaction_used']
    assert resolved['actor_state']['concentration'] is None
    rays = resolved['dice_detail']['rays']
    assert [ray['index'] for ray in rays] == [1, 2, 3] and all(ray['target_id'] == 'target' for ray in rays)
    countered = decision == 'counterspell'
    shielded = decision in {'decline', 'automatic'}
    expected_d6 = [[], DAMAGE_DICE[0], []] if shielded else DAMAGE_DICE
    expected_damage = [sum(values) for values in expected_d6]
    assert [ray['damage'] for ray in rays] == expected_damage
    assert resolved['damage'] == sum(expected_damage)
    expected_rolls = []
    for ray, d20, raw, dice, total in zip(rays, CHOSEN_D20, raw_d20, expected_d6, [16, 20, 15]):
        attack = ray['attack_roll']
        assert attack.get('d20_rolls', [attack['d20']]) == raw and attack['d20'] == d20
        assert attack['attack_total'] == total and attack['target_ac'] == (20 if shielded else 15)
        assert attack['hit'] is bool(dice) and attack['disadvantage'] is adjacent
        if adjacent:
            assert attack['disadvantage_sources'] == ['close range']
        raw_damage = (ray.get('dice_detail') or {}).get('base_roll') or {}
        assert raw_damage.get('rolls', []) == dice
        expected_rolls.extend([(20, value) for value in raw] + [(6, value) for value in dice])

    if shield_slots:
        effect = resolved['reaction_effect']
        assert effect['caster_id'] == 'target' and effect['slot_used'] == '1st' and effect['slot_level'] == 1
        assert effect['type'] == 'shield' and effect['source'] == 'enemy_ready_spell'
        assert effect['counterspelled'] is countered and effect['hit_blocked'] is shielded
        if countered:
            fee, = [entry for entry in effect['counterspell_events'] if entry['kind'] == 'paid']
            assert fee['caster_id'] == observer.id and fee['slot_level'] == 3
    if child:
        nested, = child['movement_result']['ready_action_results']
        assert nested['dice_detail']['rays'] == rays and nested['damage'] == resolved['damage']

    settled = await saved(db_session, session, combat, caster, observer)
    facts = ray_facts(settled, rolls)
    capture(f'{label}-terminal-state', facts)
    assert facts == {'hp': 95 if shielded else 79, 'untouched_backup_hp': 100, 'enemy_slots': {'1st': 0},
        'shield': shielded, 'position': terminal_point, 'caster_slots': {'2nd': 1},
        'observer_slots': {'3rd': int(not countered)} if can_counter else {},
        'enemy_reaction_used': bool(shield_slots), 'movement_used': 1 if adjacent else 2, 'movement_max': 12,
        'enemy_action_used': True, 'turn_index': 2 if decision == 'exhausted' else 0, 'dice': expected_rolls}
    assert not read_gameplay_state(session).adjudication.instant_counter_windows and caster.concentration is None
    assert not movement_frame(combat, 'target', 0) and not settled['turns'][caster.id].get('ready_action')
    assert FRAME not in settled['turns'][caster.id]
    assert settled['turns'][observer.id]['reaction_used'] is countered

    repeated = [('declaration', '/ready-action', ready, declared)]
    if shield_slots:
        final_ai_key = f"ai-enemy-ready-shield:{combat.id}:{ai['expected_turn_token']}"
        final_ai = combat_receipt(session, final_ai_key)
        assert final_ai.actor_character_id == 'target' and final_ai.fingerprint == combat_command_fingerprint(ai)
        repeated.append(('ai', '/ai-turn', ai, terminal))
    if move_key:
        moved = combat_receipt(session, move_key)
        assert moved.fingerprint == fingerprints[move_key] and not moved.response.get('pending_movement')
        assert moved.response['ready_action_results'][0]['dice_detail']['rays'] == rays
    if child:
        repeated.append(('counter-child', '/reaction', child_command, child))
    if release:
        finished = await request(client, f'{label}-terminal-ready-release', url + '/reaction', headers, release)
        assert not finished.get('pending_movement')
        assert finished['movement_result']['ready_action_results'][0]['dice_detail']['rays'] == rays
        repeated.append(('ready-release', '/reaction', release, finished))
    for name, route, body, expected in repeated:
        for index in range(2):
            assert await request(client, f'{label}-exact-terminal-{name}-{index}', url + route, headers, body) == expected
    assert await saved(db_session, session, combat, caster, observer) == settled and planner.await_count == 1
