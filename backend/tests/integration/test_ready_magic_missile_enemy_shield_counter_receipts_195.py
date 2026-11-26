"""Native Ready Magic Missile preserves every dart through enemy Shield and AI replays."""
from copy import deepcopy
import os
from uuid import uuid4

import pytest

from api.auth import create_token
from api.combat.schemas import MoveRequest, ReactionRequest, ReadyActionRequest
from models import User
from services.character_control_service import set_character_control
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_evasive_service import move_command_payload
from services.combat_movement_frame_service import movement_frame
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_ready_spell_concentration_service import ready_spell_concentration_matches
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


async def release_missiles(client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch,
                           label, controller, can_counter, *, secondary_shield=False):
    session, caster, combat, headers, _, observer = shield_battle
    url, ai, planner = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent, monkeypatch,
                                              'dash', ready=False)
    combat.current_turn_index = 0
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.equipment = {}
    caster.known_spells = caster.prepared_spells = ['Magic Missile']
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
                 known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1}, concentration='Bless')
    enemy['derived']['ac'] = 15
    if secondary_shield:
        backup = enemies[1]
        backup.update(char_class='Wizard', level=5, equipment={}, class_resources={}, conditions=[],
                      ability_scores=deepcopy(enemy['ability_scores']), known_spells=['Shield'],
                      prepared_spells=['Shield'], spell_slots={'1st': 1}, concentration='Bless')
        combat.turn_order = [*combat.turn_order, {'character_id': backup['id'], 'name': backup['name'],
                                                 'is_enemy': True}]
    session.game_state = {**session.game_state, 'enemies': enemies}
    # 65 feet from the initial Ready caster, 55 feet from Shield on the first moved square.
    combat.entity_positions = {**combat.entity_positions, observer.id: {'x': 18, 'y': 5}, 'backup': {'x': 9, 'y': 6}}
    await db_session.commit()

    rng, rolls = recorded_dice
    rng(d20=[20, 20, 20], damage=[3])
    ready = await combat_turn_intent(session.id, {'entity_id': caster.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'spell_name': 'Magic Missile', 'spell_level': 1})
    declaration = await request(client, f'{label}-real-ready-missiles', url + '/ready-action', headers, ready)
    initial = await saved(db_session, session, combat, caster, observer)
    hold = initial['turns'][caster.id]['ready_action']
    assert declaration['turn_state']['action_used'] and not declaration['turn_state']['reaction_used']
    assert hold['action_type'] == 'spell' and ready_spell_concentration_matches(hold, caster.concentration)
    assert initial['attacker_slots'] == {'1st': 2}
    assert hold['magic_missile_policy'] == {'version': 2, 'damage': 'shared_1d4_plus_1', 'events': 'each_dart'}
    assert initial['enemy']['hp_current'] == 100 and initial['enemy']['spell_slots'] == {'1st': 1}
    assert rolls == []
    for turn in (1, 2):
        ended = await request(client, f'{label}-end-turn-{turn}', url + '/end-turn', headers,
                              await combat_turn_intent(session.id))
        assert ended['next_turn_index'] == turn
    if controller == 'ai':
        handed = await request(client, f'{label}-actual-controller-handoff',
                               f'/game/sessions/{session.id}/characters/{caster.id}/controller',
                               headers, {'kind': 'ai', 'policy': 'assist'})
        assert handed['controller']['kind'] == 'ai'
    await db_session.refresh(combat)
    ai = {'expected_turn_token': turn_token(combat), 'combat_id': combat.id}
    assert ai['expected_turn_token'] == '1:2:target'
    root = await request(client, f'{label}-original-ai-dash', url + '/ai-turn', headers, ai)
    stage, release = root, None
    allocation = ['target', 'backup', 'target'] if controller == 'human' else ['target'] * 3
    if controller == 'human':
        assert root['pending_movement'] and root['reaction_prompt']['trigger'] == 'readied_spell'
        assert root['reaction_prompt']['reactor_character_id'] == caster.id
        assert root['entity_positions']['target'] == {'x': 7, 'y': 5}
        assert not rolls
        choices = root['reaction_prompt']['release_targets']
        assert choices['dart_count'] == 3 and choices['required_target_id'] == 'target'
        assert 'backup' in {target['id'] for target in choices['candidates']}
        release = {**ready_choice(caster, combat, root['reaction_prompt'], 'ready_spell'),
                   'ready_spell_target_ids': allocation}
        await request(client, f'{label}-out-of-order-allocation', url + '/reaction', headers,
                      {**release, 'ready_spell_target_ids': ['backup', 'target', 'target']}, status=409)
        assert rolls == []
        before = await saved(db_session, session, combat, caster, observer)
        assert before['enemy']['hp_current'] == 100 and before['attacker_slots'] == {'1st': 2}
        stage = await request(client, f'{label}-original-ready-spell-release', url + '/reaction', headers, release)

    return url, ai, planner, ready, declaration, root, release, stage, allocation, rolls


def state_summary(state, caster, observer, rolls):
    enemy_turn = state['turns']['target']
    hit_points = {enemy['id']: enemy['hp_current'] for enemy in state['game_state']['enemies']}
    return {'hp': hit_points, 'enemy_slots': state['enemy']['spell_slots'],
            'shield': 'shield_spell' in state['enemy']['conditions'], 'position': state['positions']['target'],
            'enemy_concentration': state['enemy'].get('concentration'), 'movement_used': enemy_turn['movement_used'],
            'movement_max': enemy_turn['movement_max'], 'enemy_action_used': enemy_turn['action_used'],
            'enemy_reaction_used': enemy_turn['reaction_used'], 'caster_slots': state['attacker_slots'],
            'caster_reaction_used': state['turns'][caster.id]['reaction_used'], 'observer_slots': state['ally_slots'],
            'observer_reaction_used': state['turns'][observer.id]['reaction_used'], 'dice': rolls.copy()}


@pytest.mark.parametrize('controller,decision', [
    ('human', 'counterspell'), ('human', 'decline'), ('ai', 'counterspell'), ('ai', 'automatic'),
])
async def test_ready_magic_missile_preserves_dart_allocation_and_enemy_shield_receipts(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, controller, decision):
    session, caster, combat, headers, _, observer = shield_battle
    label = f'{controller}-{decision}'
    if directory := os.environ.get('C195_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    can_counter = decision != 'automatic'
    url, ai, planner, ready, declared, opening, release, stage, allocation, rolls = await release_missiles(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, label, controller, can_counter)
    declaration_key = f"ready:{ready['request_id']}"
    declaration_payload = ReadyActionRequest(**ready).model_dump(exclude_none=True)
    declaration = combat_receipt(session, declaration_key)
    assert declaration.actor_character_id == caster.id
    assert declaration.fingerprint == combat_command_fingerprint(declaration_payload)
    assert declaration.response['turn_state']['action_used'] and not declaration.response['turn_state']['reaction_used']
    assert planner.await_count == 1
    child_command, child, move_key = None, None, None
    if can_counter:
        assert stage.get('pending_counterspell') and stage['pending_movement']
        assert stage['pending_defense'] and not stage.get('pending_damage')
        persisted = await saved(db_session, session, combat, caster, observer)
        waiting = state_summary(persisted, caster, observer, rolls)
        capture(f'{label}-waiting-state', waiting)
        assert waiting == {'hp': {'target': 100, 'backup': 100}, 'enemy_slots': {'1st': 0}, 'shield': False,
            'position': {'x': 7, 'y': 5}, 'enemy_concentration': 'Bless', 'movement_used': 1, 'movement_max': 12,
            'enemy_action_used': True, 'enemy_reaction_used': True, 'caster_slots': {'1st': 2}, 'caster_reaction_used': True,
            'observer_slots': {'3rd': 1}, 'observer_reaction_used': False, 'dice': []}
        assert persisted['turn_index'] == 2 and caster.concentration is None
        frame = movement_frame(combat, 'target', 0)
        move = MoveRequest(**frame['request'])
        assert move.entity_id == 'target' and move.combat_id == combat.id and move.expected_turn_token == ai['expected_turn_token']
        assert move.request_id == persisted['turns']['target']['ai_attack_continuation']['movement']['request_id']
        move_key = f'move:{move.request_id}'
        ai_origin = f"ai-enemy-ready-spell-origin:{combat.id}:{ai['expected_turn_token']}"
        origins = [(declaration_key, caster.id, declaration_payload), (move_key, 'target', move_command_payload(move)),
                   (ai_origin, 'target', ai)]
        if release:
            origins.append((f"reaction:{release['pending_reaction_id']}", caster.id,
                            reaction_command_payload(ReactionRequest(**release))))
        fingerprints = {key: combat_command_fingerprint(body) for key, _, body in origins}
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert [(frame.caster_id, frame.side, frame.spell_level) for frame in window.stack] == [('target', 'enemy', 1)]
        bound = {item['key']: (item['actor_id'], combat_command_fingerprint(item['payload']))
                 for item in window.cast_state['movement_receipts']}
        for key, actor, _ in origins:
            stored = combat_receipt(session, key)
            assert stored.actor_character_id == actor and stored.combat_id == combat.id
            assert bound[key] == (actor, fingerprints[key]) and stored.fingerprint == fingerprints[key]
        capture(f'{label}-bound-fingerprints', fingerprints)
        paused_ai = await request(client, f'{label}-paused-ai', url + '/ai-turn', headers, ai)
        assert paused_ai['pending_movement'] and paused_ai['pending_counterspell'] and paused_ai['next_turn_index'] == 2
        if controller == 'ai':
            assert paused_ai == opening
        assert await request(client, f'{label}-exact-paused-ai', url + '/ai-turn', headers, ai) == paused_ai
        if release:
            assert await request(client, f'{label}-exact-paused-release', url + '/reaction', headers, release) == stage
        board = await request(client, f'{label}-reload-shield', url, headers)
        own = board['turn_states'][observer.id]['pending_spell_reaction']
        assert own['trigger'] == 'spell_cast' and own['caster_id'] == 'target' and own['spell_level'] == 1
        assert board['entities']['target']['hp_current'] == board['entities']['backup']['hp_current'] == 100
        for private in ('pending_ready_spell_hit', 'missile_sequence', 'movement_receipts'):
            assert private not in str(board) and private not in str(paused_ai)
        child_command = counter_choice(observer, combat, own, decision,
                                       **({'spell_slot_level': 3} if decision == 'counterspell' else {}))
        for field in ('target_id', 'pending_reaction_id'):
            await request(client, f'{label}-forged-{field}', url + '/reaction', headers,
                          {**child_command, field: str(uuid4())}, status=409)
        await request(client, f'{label}-stale-ai-token', url + '/ai-turn', headers,
                      {**ai, 'expected_turn_token': '90:2:target'}, status=409)
        await request(client, f'{label}-forged-declaration', url + '/ready-action', headers,
                      {**ready, 'target_id': 'backup'}, status=409)
        if release:
            await request(client, f'{label}-forged-saved-allocation', url + '/reaction', headers,
                          {**release, 'ready_spell_target_ids': ['target'] * 3}, status=409)
        if label == 'human-counterspell':
            outsider = User(id=str(uuid4()), username=f'c195-{uuid4().hex[:10]}', password_hash='unused')
            db_session.add(outsider)
            await db_session.commit()
            auth = {'Authorization': f'Bearer {create_token(outsider.id, outsider.username)}'}
            await request(client, f'{label}-outsider-ai', url + '/ai-turn', auth, ai, status=403)
            await request(client, f'{label}-outsider-counter', url + '/reaction', auth, child_command, status=403)
        assert await saved(db_session, session, combat, caster, observer) == persisted and rolls == []
        if decision == 'counterspell':
            for number, (key, _, _) in enumerate(origins):
                state = read_gameplay_state(session)
                state.adjudication.combat_commands[key].fingerprint = '0' * 64
                write_gameplay_state(session, state)
                await db_session.commit()
                stale = await saved(db_session, session, combat, caster, observer)
                await request(client, f'{label}-stale-saved-receipt-{number}', url + '/reaction', headers,
                              child_command, status=409)
                assert await saved(db_session, session, combat, caster, observer) == stale and rolls == []
                state = read_gameplay_state(session)
                state.adjudication.combat_commands[key].fingerprint = fingerprints[key]
                write_gameplay_state(session, state)
                await db_session.commit()
        child = await request(client, f'{label}-actual-counter-child', url + '/reaction', headers, child_command)
        assert child['reaction_effect']['counterspelled'] is (decision == 'counterspell')
        assert not child.get('pending_counterspell') and not child.get('pending_movement')
        await db_session.refresh(session)
        child_key = f"reaction:{child_command['pending_reaction_id']}"
        receipt = combat_receipt(session, child_key)
        assert receipt.actor_character_id == observer.id
        assert receipt.fingerprint == combat_command_fingerprint(reaction_command_payload(ReactionRequest(**child_command)))
        terminal = await request(client, f'{label}-terminal-ai', url + '/ai-turn', headers, ai)
    else:
        assert not stage.get('pending_counterspell') and not stage.get('pending_movement')
        terminal = opening

    assert terminal['next_turn_index'] == 0 and not terminal.get('pending_counterspell') and not terminal.get('pending_movement')
    (resolved,) = terminal['ready_action_results']
    countered = decision == 'counterspell'
    expected_darts = [4 if identity != 'target' or countered else 0 for identity in allocation]
    assert resolved['damage'] == sum(expected_darts)
    assert not resolved.get('attack_result') and resolved['spell_level'] == 1
    assert resolved['actor_id'] == caster.id and resolved['target_id'] == 'target' and resolved['turn_state']['reaction_used']
    assert resolved['actor_state']['concentration'] is None
    detail = resolved['dice_detail']
    assert [dart['target_id'] for dart in detail['missiles']] == allocation
    assert [dart['damage'] for dart in detail['missiles']] == expected_darts
    assert [dart['index'] for dart in detail['missiles']] == [1, 2, 3]
    if any(expected_darts):
        assert detail['base_roll']['notation'] == '1d4+1' and detail['base_roll']['rolls'] == [3]
        assert detail['base_roll']['total'] == 4
    else:
        assert not detail.get('base_roll')
    effect = resolved['reaction_effect']
    assert effect['caster_id'] == 'target' and effect['slot_used'] == '1st' and effect['slot_level'] == 1
    assert effect['type'] == 'shield' and effect['source'] == 'enemy_ready_spell'
    assert effect['counterspelled'] is countered and effect['hit_blocked'] is not countered
    if countered:
        (fee,) = [event for event in effect['counterspell_events'] if event['kind'] == 'paid']
        assert fee['caster_id'] == observer.id and fee['slot_level'] == 3
    if child:
        nested, = child['movement_result']['ready_action_results']
        assert nested['dice_detail']['missiles'] == detail['missiles']
        assert nested['damage'] == resolved['damage']

    settled = await saved(db_session, session, combat, caster, observer)
    facts = state_summary(settled, caster, observer, rolls)
    capture(f'{label}-terminal-state', facts)
    first_hits = allocation.count('target') if countered else 0
    expected_rolls = ([(4, 3)] if any(expected_darts) else []) + [(20, 20)] * first_hits
    assert facts == {'hp': {'target': 100 - 4 * first_hits, 'backup': 96 if release else 100},
        'enemy_slots': {'1st': 0}, 'shield': not countered, 'position': {'x': 6, 'y': 5}, 'enemy_concentration': 'Bless',
        'movement_used': 2, 'movement_max': 12, 'enemy_action_used': True, 'enemy_reaction_used': True,
        'caster_slots': {'1st': 2}, 'caster_reaction_used': False,
        'observer_slots': {'3rd': int(not countered)} if can_counter else {}, 'observer_reaction_used': countered,
        'dice': expected_rolls}
    assert not read_gameplay_state(session).adjudication.instant_counter_windows and caster.concentration is None
    assert not movement_frame(combat, 'target', 0) and not settled['turns'][caster.id].get('ready_action')
    final_ai_key = f"ai-enemy-ready-shield:{combat.id}:{ai['expected_turn_token']}"
    final_ai = combat_receipt(session, final_ai_key)
    assert final_ai.actor_character_id == 'target' and final_ai.fingerprint == combat_command_fingerprint(ai)
    if move_key:
        moved = combat_receipt(session, move_key)
        assert moved.fingerprint == fingerprints[move_key] and not moved.response.get('pending_movement')
        assert moved.response['ready_action_results'][0]['dice_detail']['missiles'] == detail['missiles']
    repeated = [('ai', '/ai-turn', ai, terminal), ('declaration', '/ready-action', ready, declared)]
    if child:
        repeated.append(('counter', '/reaction', child_command, child))
    if release:
        finished = await request(client, f'{label}-terminal-ready-release', url + '/reaction', headers, release)
        assert not finished.get('pending_movement')
        repeated.append(('release', '/reaction', release, finished))
    for title, route, body, expected in repeated:
        for index in range(2):
            assert await request(client, f'{label}-exact-terminal-{title}-{index}', url + route, headers, body) == expected
    assert await saved(db_session, session, combat, caster, observer) == settled and planner.await_count == 1


@pytest.mark.parametrize('decision', ['counterspell', 'decline'])
async def test_split_ready_magic_missile_preserves_two_npc_shield_windows(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, decision):
    session, caster, combat, headers, _, observer = shield_battle
    label = f'dual-{decision}'
    if directory := os.environ.get('C195_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    url, ai, planner, _, _, _, release, stage, allocation, rolls = await release_missiles(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, label, 'human', True,
        secondary_shield=True)
    assert stage.get('pending_counterspell') and stage['pending_movement'] and not rolls
    started = await saved(db_session, session, combat, caster, observer)
    first, second = started['game_state']['enemies']
    assert (first['hp_current'], first['spell_slots'], second['hp_current'], second['spell_slots']) == (
        100, {'1st': 0}, 100, {'1st': 1})
    assert started['positions']['target'] == {'x': 7, 'y': 5}
    assert started['attacker_slots'] == {'1st': 2} and caster.concentration is None
    first_prompt = stage['reaction_prompt']
    assert first_prompt['caster_id'] == 'target'
    decline = counter_choice(observer, combat, first_prompt, 'decline')
    later = await request(client, f'{label}-first-shield-decline', url + '/reaction', headers, decline)
    assert later['pending_counterspell'] and later['pending_movement'] and not rolls
    second_prompt = later['reaction_prompt']
    assert second_prompt['caster_id'] == 'backup'
    assert second_prompt['pending_reaction_id'] != first_prompt['pending_reaction_id']
    held = await saved(db_session, session, combat, caster, observer)
    window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
    assert window.caster_id == 'backup' and window.cast_state['movement_owner_id'] == 'target'
    assert window.cast_state['parent_id'] == caster.id
    first, second = held['game_state']['enemies']
    assert all(e['hp_current'] == 100 and e['spell_slots'] == {'1st': 0} for e in (first, second))
    assert 'shield_spell' in first['conditions'] and 'shield_spell' not in second['conditions']
    assert held['positions']['target'] == {'x': 7, 'y': 5} and held['positions']['backup'] == {'x': 9, 'y': 6}
    assert held['turns']['target']['reaction_used'] and held['turns']['backup']['reaction_used']
    assert held['ally_slots'] == {'3rd': 1} and not held['turns'][observer.id]['reaction_used']
    capture(f'{label}-second-paid-state', {'hp': {'target': first['hp_current'], 'backup': second['hp_current']},
        'slots': {'target': first['spell_slots'], 'backup': second['spell_slots']}, 'dice': rolls,
        'movement_owner': window.cast_state['movement_owner_id']})
    for suffix, path, body in (
        ('first-decline', '/reaction', decline), ('ready-release', '/reaction', release), ('ai', '/ai-turn', ai),
    ):
        replay = await request(client, f'{label}-second-pending-{suffix}', url + path, headers, body)
        assert replay['pending_movement'] and replay['pending_counterspell']
        assert replay['reaction_prompt']['pending_reaction_id'] == second_prompt['pending_reaction_id']
        assert await request(client, f'{label}-second-pending-{suffix}-repeat', url + path, headers, body) == replay
    board = await request(client, f'{label}-reload-second-shield', url, headers)
    restored = board['turn_states'][observer.id]['pending_spell_reaction']
    assert restored['pending_reaction_id'] == second_prompt['pending_reaction_id'] and restored['caster_id'] == 'backup'
    chosen = counter_choice(observer, combat, restored, decision,
                             **({'spell_slot_level': 3} if decision == 'counterspell' else {}))
    await request(client, f'{label}-wrong-defender-on-second', url + '/reaction', headers,
                  {**chosen, 'target_id': 'target'}, status=409)
    assert await saved(db_session, session, combat, caster, observer) == held and not rolls
    finished = await request(client, f'{label}-second-shield-choice', url + '/reaction', headers, chosen)
    assert not finished['pending_counterspell'] and not finished['pending_movement']
    final = await request(client, f'{label}-terminal-ai', url + '/ai-turn', headers, ai)
    assert final['next_turn_index'] == 3 and not final['pending_movement']
    (resolution,) = final['ready_action_results']
    countered = decision == 'counterspell'
    assert resolution['damage'] == (4 if countered else 0)
    outcome = resolution['dice_detail']
    assert [hit['target_id'] for hit in outcome['missiles']] == allocation
    assert [hit['damage'] for hit in outcome['missiles']] == [0, 4 if countered else 0, 0]
    assert [(effect['caster_id'], effect['counterspelled'], effect['slot_used']) for effect in outcome['enemy_shields']] == [
        ('target', False, '1st'), ('backup', countered, '1st')]
    assert rolls == ([(4, 3), (20, 20)] if countered else [])
    saved_end = await saved(db_session, session, combat, caster, observer)
    first, second = saved_end['game_state']['enemies']
    assert (first['hp_current'], second['hp_current']) == (100, 96 if countered else 100)
    assert first['spell_slots'] == second['spell_slots'] == {'1st': 0}
    assert first['concentration'] == second['concentration'] == 'Bless'
    assert saved_end['ally_slots'] == {'3rd': int(not countered)} and saved_end['attacker_slots'] == {'1st': 2}
    assert saved_end['positions']['target'] == {'x': 6, 'y': 5} and saved_end['positions']['backup'] == {'x': 9, 'y': 6}
    capture(f'{label}-terminal-state', {'hp': {'target': first['hp_current'], 'backup': second['hp_current']},
        'slots': {'target': first['spell_slots'], 'backup': second['spell_slots']}, 'dice': rolls})
    for suffix, path, body in (
        ('first-decline', '/reaction', decline), ('second-choice', '/reaction', chosen),
        ('ready-release', '/reaction', release), ('ai', '/ai-turn', ai),
    ):
        replay = await request(client, f'{label}-terminal-{suffix}', url + path, headers, body)
        assert not replay.get('pending_counterspell') and not replay['pending_movement']
        if suffix == 'ai':
            assert replay == final
        assert await request(client, f'{label}-terminal-{suffix}-repeat', url + path, headers, body) == replay
    assert await saved(db_session, session, combat, caster, observer) == saved_end and planner.await_count == 1
