"""Actual linked Ready weapon, paid Pushing Attack, and a distinct Fireball defender."""
from copy import deepcopy
import os
from uuid import uuid4

import pytest

from api.auth import create_token
from api.combat.schemas import MoveRequest, ReadyActionRequest
from models import User
from services.combat_command_service import combat_command_fingerprint
from services.combat_death_save_service import turn_token
from services.combat_evasive_service import move_command_payload
from services.combat_movement_frame_service import movement_frame
from services.combat_pushing_service import plan_push
from services.combat_reaction_service import resolve_counterspell_eligibility
from services.combat_ready_spell_concentration_service import ready_spell_concentration_matches
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_fireball_149_acceptance import assert_public, dictionaries
from tests.integration.test_linked_ready_weapon_push_ready_spell_receipts_209 import (
    FIRST, PUSHED, THIRD, WEAPON_DICE, actors, hp, spell_rows,
)
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_reaction_pushing import select as pushing_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request, saved
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_thunderwave_ready_scorching_ray_shield_receipts_204 import receipt_for, reaction_origin
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
BACKUP = {'x': 12, 'y': 6}
TARGETS = ['target', 'backup']
FIRE_POOL = [1, 2, 3, 4, 4, 3, 2, 5]
ALL_DICE = [*WEAPON_DICE, (20, 4), (20, 17), *((6, value) for value in FIRE_POOL)]


@pytest.mark.parametrize('mode', ['decline', 'counterspell', 'exhausted'])
async def test_linked_ready_push_keeps_both_paid_parents_when_distinct_area_target_absorbs(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, mode):
    if directory := os.environ.get('C225_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    session, fighter, combat, headers, _, observer = shield_battle
    url, _, planner = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent,
                                              monkeypatch, 'dash', ready=False)
    holder, _ = await actors(db_session, shield_battle, 'Fireball', 3, False, False, False, False)
    holder.spell_slots = {'3rd': 1}
    holder.equipment = {'gear': ['Component Pouch']}
    combat.entity_positions = {**combat.entity_positions, 'backup': BACKUP}
    enemies = deepcopy(session.game_state['enemies'])
    available = {'1st': int(mode != 'exhausted'), '3rd': int(mode != 'exhausted')}
    for enemy in enemies:
        enemy.update(known_spells=[], prepared_spells=[], spell_slots={})
    defender = next(row for row in enemies if row['id'] == 'backup')
    defender.update(known_spells=['Absorb Elements'], prepared_spells=['Absorb Elements'], spell_slots=available)
    session.game_state = {**session.game_state, 'enemies': enemies}
    outsider = User(id=str(uuid4()), username=f'c225-{uuid4().hex[:10]}', password_hash='unused')
    db_session.add(outsider)
    await db_session.commit()
    outsider_headers = {'Authorization': f'Bearer {create_token(outsider.id, outsider.username)}'}
    assert not resolve_counterspell_eligibility(reactor=observer, caster_id=holder.id, combat=combat)['can_counterspell']
    assert resolve_counterspell_eligibility(reactor=observer, caster_id='backup', combat=combat)['can_counterspell']

    async def native(label, path='', body=None, *, identity=headers, status=200):
        response = await request(client, f'{mode}-{label}', url + path, identity, body, status=status)
        if status == 200:
            assert_public(response)
            private = {'movement_receipts', 'pending_ready_spell_hit', 'area_absorb_origins',
                       'area_absorb_roll_origin', 'enemy_absorb_target_absent'}
            for row in dictionaries(response):
                assert not private.intersection(row), private.intersection(row)
        return response

    async def snapshot():
        current = await saved(db_session, session, combat, fighter, observer)
        await db_session.refresh(holder)
        return {**current, 'held_slots': deepcopy(holder.spell_slots), 'concentration': holder.concentration,
                'superiority': fighter.class_resources['superiority_dice_remaining']}

    def slots(state):
        return {enemy['id']: enemy['spell_slots'] for enemy in state['game_state']['enemies']}

    rng, rolls = recorded_dice
    rng(d20=[19, 1, 4, 17], damage=[3, 5, *FIRE_POOL])
    weapon_intent = await combat_turn_intent(session.id, {'entity_id': fighter.id, 'action_type': 'attack',
        'target_id': 'target', 'trigger': 'target_moves'})
    held_weapon = await native('original-held-weapon', '/ready-action', weapon_intent)
    assert held_weapon['turn_state']['action_used'] and not held_weapon['turn_state']['reaction_used']
    end = await native('fighter-ends', '/end-turn', await combat_turn_intent(session.id))
    assert end['next_turn_index'] == 1
    fire_intent = await combat_turn_intent(session.id, {'entity_id': holder.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'trigger_match': 'leaves_reach',
        'spell_name': 'Fireball', 'spell_level': 3, 'aoe_center': '12_4'})
    held = await native('original-held-fireball', '/ready-action', fire_intent)
    armed = await snapshot()
    assert held['turn_state']['action_used'] and not held['turn_state']['reaction_used']
    assert held['turn_state']['ready_action']['trigger_match'] == 'leaves_reach'
    assert armed['held_slots'] == {'3rd': 0} and ready_spell_concentration_matches(
        armed['turns'][holder.id]['ready_action'], holder.concentration)
    assert not rolls
    for index in (2, 3):
        finished = await native(f'party-ends-{index}', '/end-turn', await combat_turn_intent(session.id))
        assert finished['next_turn_index'] == index
    await db_session.refresh(combat)
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    started = await native('original-ai-dash', '/ai-turn', ai)
    incoming = started['reaction_prompt']
    assert started['pending_movement'] and incoming['trigger'] == 'readied_attack'
    assert incoming['reactor_character_id'] == fighter.id and incoming['target_id'] == 'target'
    assert started['entity_positions']['target'] == FIRST and not rolls and planner.await_count == 1
    await db_session.refresh(combat)
    original_move = MoveRequest(**movement_frame(combat, 'target', 0)['request'])
    assert original_move.entity_id == 'target' and original_move.expected_turn_token == ai['expected_turn_token']
    weapon = ready_choice(fighter, combat, incoming, 'ready_attack')
    hit = await native('original-weapon-release', '/reaction', weapon)
    maneuver_prompt = hit['reaction_prompt']
    assert hit['pending_movement'] and maneuver_prompt['maneuver_stage'] == 'hit'
    assert plan_push(combat, source_id=fighter.id, target_id='target', distance_ft=5)['to'] == PUSHED
    push = pushing_choice(fighter, combat, maneuver_prompt, distance=5)
    pushed = await native('original-pushing-choice', '/reaction', push)
    spell_prompt = pushed.get('reaction_prompt') or {}
    before = await snapshot()
    capture(f'{mode}-observed-push', {'position': before['positions']['target'], 'hp': hp(before),
        'rolls': list(rolls), 'trigger': spell_prompt.get('trigger'), 'pending_movement': bool(pushed.get('pending_movement'))})
    assert pushed['pending_movement'] and spell_prompt['trigger'] == 'readied_spell'
    assert spell_prompt['reactor_character_id'] == holder.id and spell_prompt['target_id'] == 'target'
    outer, forced = movement_frame(combat, 'target', 0), movement_frame(combat, 'target', 1)
    assert forced['source']['kind'] == 'movement_hit' and forced['phase'] == 'ready'
    assert forced['pending']['attack_origin']['kind'] == 'movement_attack'
    assert forced['source']['parent_owner_id'] == 'target' and forced['source']['parent_depth'] == 0
    push_result = forced['progress']['result']
    assert push_result['distance_ft'] == 5 and push_result['save']['d20'] == 1 and not push_result['save']['success']
    assert forced['progress']['position'] == before['positions']['target'] == PUSHED
    assert outer['request'] == original_move.model_dump() and outer['origin'] == PUSHED
    assert before['turns']['target']['movement_used'] == 1 and before['concentration']
    assert before['superiority'] == 2 and before['turns'][fighter.id]['reaction_used']
    assert hp(before) == {'target': 89, 'backup': 100, 'third': 100} and rolls == WEAPON_DICE
    assert slots(before) == {'target': {}, 'backup': available, 'third': {}}

    fire_release = ready_choice(holder, combat, spell_prompt, 'ready_spell')
    stage = await native('original-ready-fireball-release', '/reaction', fire_release)
    paused = await snapshot()
    move_key = f'move:{original_move.request_id}'
    ai_key = f"ai-enemy-ready-spell-origin:{combat.id}:{ai['expected_turn_token']}"
    ancestry = [(move_key, 'target', move_command_payload(original_move)),
        *[(f"ready:{body['request_id']}", actor.id, ReadyActionRequest(**body).model_dump(exclude_none=True))
          for body, actor in ((weapon_intent, fighter), (fire_intent, holder))],
        *[reaction_origin(body, body['character_id']) for body in (weapon, push, fire_release)]]
    fingerprints = {key: receipt_for(session, combat, key, actor, body) for key, actor, body in ancestry}
    capture(f'{mode}-observed-fireball-release', {'hp': hp(paused), 'slots': slots(paused), 'rolls': list(rolls),
        'pending_counterspell': bool(stage.get('pending_counterspell')), 'position': paused['positions']['target'],
        'movement_used': paused['turns']['target']['movement_used'], 'original_fingerprints': fingerprints,
        'pending_movement': bool(stage.get('pending_movement')), 'actual_original_move': original_move.model_dump()})
    assert paused['turns'][holder.id]['reaction_used'] and paused['concentration'] is None
    assert paused['held_slots'] == {'3rd': 0} and paused['superiority'] == 2 and rolls == ALL_DICE
    assert await native('exact-first-fireball-release', '/reaction', fire_release) == stage
    assert await snapshot() == paused and rolls == ALL_DICE
    answer = None
    stored_saves = None
    settled = stage
    if mode != 'exhausted':
        assert stage.get('pending_counterspell') and stage['pending_movement'] and stage['pending_defense'], stage
        assert hp(paused) == {'target': 89, 'backup': 100, 'third': 100}
        assert slots(paused) == {'target': {}, 'backup': {'1st': 0, '3rd': 1}, 'third': {}}
        assert paused['turns']['backup']['reaction_used'] and not paused['turns']['target']['reaction_used']
        assert not paused['turns'][observer.id]['reaction_used'] and paused['ally_slots'] == {'3rd': 1}
        assert paused['positions']['target'] == PUSHED and paused['turns']['target']['movement_used'] == 1
        (window,) = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == 'backup' and window.cast_state['movement_owner_id'] == 'target'
        assert window.cast_state['movement_depth'] == 1 and window.cast_state['damage_key'] == 'area_damage'
        assert [(row.caster_id, row.side, row.spell_level) for row in window.stack] == [('backup', 'enemy', 1)]
        pending = window.cast_state['parent_frame']['context']['pending']
        area = pending['area_sequence']
        assert area['targets'] == TARGETS and area['index'] == 1 and area['results'] == []
        assert area['shared_damage']['raw'] == 24 and area['shared_damage']['dice']['base_roll']['rolls'] == FIRE_POOL
        stored_saves = pending['save_resolution']['phase']['results']
        assert [(stored_saves[key]['d20'], stored_saves[key]['success']) for key in TARGETS] == [(4, False), (17, True)]
        assert pending['area_damage']['save_result'] == stored_saves['backup']
        assert not pending['area_damage'].get('application')
        fingerprints[ai_key] = receipt_for(session, combat, ai_key, 'target', ai)
        assert {binding['key']: combat_command_fingerprint(binding['payload'])
                for binding in window.cast_state['movement_receipts']} == fingerprints

        exact_ai = await native('same-ai-waiting', '/ai-turn', ai)
        assert exact_ai['pending_counterspell'] and exact_ai['pending_movement']
        assert await native('same-ai-waiting-repeat', '/ai-turn', ai) == exact_ai
        for name, command in [('weapon', weapon), ('push', push)]:
            earlier = await native(f'exact-paid-{name}-while-waiting', '/reaction', command)
            assert earlier['pending_counterspell'] and earlier['pending_movement']
        board = await native('authorized-counter-board')
        prompt = board['turn_states'][observer.id]['pending_spell_reaction']
        assert prompt['trigger'] == 'spell_cast' and prompt['caster_id'] == 'backup'
        assert prompt['reactor_character_id'] == observer.id and prompt['spell_name'] in {'Absorb Elements', '吸收元素'}
        assert [row['spell_slot_level'] for row in prompt['options']] == [3]

        answer = counter_choice(observer, combat, prompt, mode,
                                **({'spell_slot_level': 3} if mode == 'counterspell' else {}))
        await native('wrong-defender', '/reaction', {**answer, 'target_id': 'target'}, status=409)
        await native('outside-session', '/reaction', answer, identity=outsider_headers, status=403)
        await native('changed-original-push', '/reaction', {**push, 'maneuver_distance_ft': 10}, status=409)
        assert await snapshot() == paused and rolls == ALL_DICE and planner.await_count == 1
        if mode == 'counterspell':
            selected = {'original-ai': ai_key, 'original-move': move_key,
                        'weapon': reaction_origin(weapon, fighter.id)[0],
                        'push': reaction_origin(push, fighter.id)[0],
                        'release': reaction_origin(fire_release, holder.id)[0]}
            for name, key in selected.items():
                state = read_gameplay_state(session)
                state.adjudication.combat_commands[key].fingerprint = '0' * 64
                write_gameplay_state(session, state)
                await db_session.commit()
                tampered = await snapshot()
                await native(f'changed-{name}-fingerprint', '/reaction', answer, status=409)
                assert await snapshot() == tampered and rolls == ALL_DICE
                state = read_gameplay_state(session)
                state.adjudication.combat_commands[key].fingerprint = fingerprints[key]
                write_gameplay_state(session, state)
                await db_session.commit()
        settled = await native('original-observer-choice', '/reaction', answer)
        await db_session.refresh(session)
        receipt_for(session, combat, *reaction_origin(answer, observer.id))

    assert not settled.get('pending_counterspell') and not settled.get('pending_movement')
    before_turn = await snapshot()
    assert bool(before_turn['turns'].get('backup', {}).get('reaction_used')) is (mode != 'exhausted')
    terminal_ai = await native('terminal-original-ai', '/ai-turn', ai)
    assert not terminal_ai.get('pending_counterspell') and not terminal_ai.get('pending_movement')
    assert terminal_ai['next_turn_index'] == 4
    terminal_release = await native('terminal-historical-fireball-release', '/reaction', fire_release)
    terminal_push = await native('terminal-historical-push-choice', '/reaction', push)
    terminal_weapon = await native('terminal-historical-weapon-release', '/reaction', weapon)
    ready = next(spell_rows(terminal_release, holder.id), None) or next(spell_rows(terminal_push, holder.id))
    assert ready['actor_id'] == holder.id and ready['target_id'] == 'target'
    assert ready['turn_state']['reaction_used'] and ready['actor_state']['concentration'] is None
    assert ready['dice_detail']['base_roll']['rolls'] == FIRE_POOL and ready['dice_detail']['base_roll']['total'] == 24
    targets = ready['target_results']
    assert [row['target_id'] for row in targets] == TARGETS
    if stored_saves:
        assert [row['save'] for row in targets] == [stored_saves[key] for key in TARGETS]
    damage = [24, 6 if mode == 'decline' else 12]
    assert [(row['save']['ability'], row['save']['d20'], row['save']['success'], row['damage'])
            for row in targets] == [('dex', 4, False, damage[0]), ('dex', 17, True, damage[1])]
    assert ready['damage'] == sum(damage)
    if answer:
        effect, = ready['dice_detail']['enemy_absorptions']
        chosen = next(spell_rows(settled, holder.id))
        assert ready['reaction_effect'] == effect == chosen['reaction_effect']
        assert chosen['target_results'] == targets
        assert (effect['type'], effect['source'], effect['reactor_id'], effect['slot_used']) == (
            'absorb_elements', 'enemy_ready_spell', 'backup', '1st')
        assert effect['counterspelled'] is (mode == 'counterspell') and not effect['cancelled']
        assert (effect['original_damage'], effect['reduced_damage'], effect['damage_prevented']) == (
            12, damage[1], 12 - damage[1])
    else:
        assert not ready.get('reaction_effect') and not ready['dice_detail'].get('enemy_absorptions')

    final = await snapshot()
    assert hp(final) == {'target': 65, 'backup': 100 - damage[1], 'third': 100}
    assert slots(final) == {'target': {}, 'backup': {**available, '1st': 0}, 'third': {}}
    assert final['positions']['target'] == PUSHED and final['positions']['backup'] == BACKUP and final['positions']['third'] == THIRD
    assert final['turns']['target']['movement_used'] == 1 and not final['turns']['backup']['reaction_used']
    assert final['superiority'] == 2 and final['held_slots'] == {'3rd': 0} and final['concentration'] is None
    assert final['ally_slots'] == {'3rd': int(mode != 'counterspell')}
    assert bool(final['turns'].get(observer.id, {}).get('reaction_used')) is (mode == 'counterspell')
    assert not movement_frame(combat, 'target', 0) and not movement_frame(combat, 'target', 1)
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    replay_rows = [
        ('held-weapon', '/ready-action', weapon_intent, held_weapon),
        ('held-fireball', '/ready-action', fire_intent, held),
        ('release-weapon', '/reaction', weapon, terminal_weapon),
        ('pushing-choice', '/reaction', push, terminal_push),
        ('release-fireball', '/reaction', fire_release, terminal_release),
    ]
    for index in (1, 2):
        if answer:
            assert await native(f'exact-terminal-ai-{index}', '/ai-turn', ai) == terminal_ai
            assert await native(f'exact-terminal-observer-{index}', '/reaction', answer) == settled
        else:
            await native(f'exact-terminal-ai-{index}', '/ai-turn', ai, status=409)
        for name, path, body, result in replay_rows:
            assert await native(f'exact-{name}-{index}', path, body) == result
    assert await snapshot() == final and rolls == ALL_DICE and planner.await_count == 1
    capture(f'{mode}-observed-terminal', {'hp': hp(final), 'slots': slots(final), 'rolls': list(rolls),
        'position': final['positions']['target'], 'movement_used': final['turns']['target']['movement_used'],
        'superiority_remaining': final['superiority'], 'planner_calls': planner.await_count,
        'fire_saves': [row['save']['d20'] for row in targets], 'effects': ready['dice_detail'].get('enemy_absorptions', [])})
