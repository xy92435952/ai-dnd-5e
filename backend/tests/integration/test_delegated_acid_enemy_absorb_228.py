"""The delegated Acid Splash turn keeps one pool and each authentic paid defense."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from models import Character
from services.ai_counterspell_service import identity
from services.character_control_service import is_ai_controlled, set_character_control
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_c208_acid_splash import acid_battle  # noqa: F401
from tests.integration.test_c208_ai_acid_splash import arrange
from tests.integration.test_enemy_spell_shield_counters_188 import saved
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_thunderwave_ready_scorching_ray_shield_receipts_204 import receipt_for, reaction_origin
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('mode,available,saves,expected', [
    ('one-immediate', ['target'], [4], [2]),
    ('second-counter', ['second'], [4, 5], [5, 5]),
    ('both-decline', ['target', 'second'], [4, 5], [2, 2]),
    ('successful-save', ['target'], [20, 5], [0, 5]),
])
async def test_delegated_active_acid_splash_defenses_keep_exact_ai_and_choices(
        client, db_session, acid_battle, monkeypatch, recorded_dice, mode, available, saves, expected):
    session, caster, _, combat, headers, caster_id, targets, planner = await arrange(
        db_session, acid_battle, monkeypatch, caster_kind='companion', target_count=len(saves))
    set_character_control(session, caster, user_id=session.user_id)
    observer = Character(id=str(uuid4()), session_id=session.id, user_id=session.user_id,
        name='Counterspell Witness', race='Human', char_class='Wizard', level=5,
        is_player=False, ability_scores=caster.ability_scores,
        derived=calc_derived('Wizard', 5, caster.ability_scores), hp_current=30,
        known_spells=['Counterspell'], prepared_spells=['Counterspell'], cantrips=[],
        spell_slots={'3rd': int(mode != 'one-immediate')}, equipment={},
        conditions=[], condition_durations={}, class_resources={})
    db_session.add(observer)
    set_character_control(session, observer, user_id=session.user_id)
    enemies = deepcopy(session.game_state['enemies'])
    for enemy in enemies:
        enemy.update(char_class='Wizard', level=5, ability_scores=dict(str=10, dex=10, con=10, int=16, wis=10, cha=10),
            known_spells=['Absorb Elements'], prepared_spells=['Absorb Elements'],
            spell_slots={'1st': int(enemy['id'] in available)}, equipment={}, class_resources={},
            conditions=[], condition_durations={})
    session.game_state = {**session.game_state, 'enemies': enemies, 'companion_ids': [observer.id]}
    combat.turn_order = [combat.turn_order[0], {'character_id': observer.id, 'name': observer.name},
                         *combat.turn_order[1:]]
    # The observer is 65 feet from the caster but within 60 feet of both defenders.
    combat.entity_positions = {**combat.entity_positions, observer.id: {'x': 18, 'y': 5}}
    await db_session.commit()
    await request(client, f'{mode}-native-controller',
        f'/game/sessions/{session.id}/characters/{caster.id}/controller', headers,
        {'kind': 'ai', 'policy': 'assist'})
    await db_session.refresh(session)
    assert is_ai_controlled(session, caster) and not is_ai_controlled(session, observer)
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    url = f'/game/combat/{session.id}'

    async def native(stage, route='', data=None, *, status=200):
        return await request(client, f'{mode}-{stage}', url + route, headers, data, status=status)

    rng, draws = recorded_dice
    pool = [2, 3]
    original_draws = [*((20, die) for die in saves), *((6, die) for die in pool)]
    rng(d20=saves, damage=pool)
    original = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    root_key = identity(combat.id, original['expected_turn_token'])
    stage = await native('original-ai-turn', '/ai-turn', original)
    state = await saved(db_session, session, combat, caster, observer)
    capture(f'{mode}-actual-first-checkpoint', {
        'draws': draws, 'hp': [enemy['hp_current'] for enemy in state['enemies'].values()],
        'slots': [enemy['spell_slots'] for enemy in state['enemies'].values()],
        'pending_counterspell': stage.get('pending_counterspell'), 'planner_calls': planner.await_count})
    assert draws == original_draws and planner.await_count == 1
    assert state['caster_slots'] == {'1st': 3}
    assert stage['actor_id'] == caster_id
    waiting_defenders = available if mode in {'second-counter', 'both-decline'} else []
    choices = []
    for defender in waiting_defenders:
        assert stage.get('pending_counterspell') and stage.get('pending_defense') and stage.get('pending_save'), stage
        state = await saved(db_session, session, combat, caster, observer)
        assert combat.current_turn_index == 0 and state['turn_states'][caster.id]['action_used']
        assert all(enemy['hp_current'] == 100 for enemy in state['enemies'].values())
        assert state['enemies'][defender]['spell_slots'] == {'1st': 0}
        assert 'acid_resistance' not in state['enemies'][defender]['conditions']
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == defender and window.turn_token == original['expected_turn_token']
        pending = state['turn_states'][caster_id]['ai_spell_continuation']['hit_resolution']
        assert pending['spell_target'] == defender and not pending.get('attack_roll')
        sequence = pending['acid_sequence']
        assert sequence['phase'] == 'defenses' and sequence['targets'] == targets and not sequence['results']
        assert sequence['index'] == targets.index(defender) and sequence['shared_damage']['raw'] == 5
        assert sequence['shared_damage']['dice']['base_roll']['rolls'] == pool
        assert [pending['resolved_saves'][target]['d20'] for target in targets] == saves
        assert pending['acid_damage']['save_result'] == pending['resolved_saves'][defender]
        assert not pending['acid_damage'].get('application')
        assert receipt_for(session, combat, root_key, caster_id, original)
        parent = await native(f'{defender}-original-ai-waiting', '/ai-turn', original)
        assert parent['reaction_prompt']['caster_id'] == defender
        assert await native(f'{defender}-exact-ai-waiting', '/ai-turn', original) == parent
        board = await native(f'{defender}-current-watcher')
        prompt = board['turn_states'][observer.id]['pending_spell_reaction']
        assert prompt['caster_id'] == defender and prompt['reactor_character_id'] == observer.id
        assert 'acid_sequence' not in str(board) and 'ai_spell_continuation' not in str(board)
        if mode == 'second-counter':
            choice = counter_choice(observer, combat, prompt, 'counterspell', spell_slot_level=3)
            protected_key = root_key
        else:
            choice = counter_choice(observer, combat, prompt, 'decline')
            protected_key = choices[-1][0] if choices else None
        if protected_key:
            game = read_gameplay_state(session)
            fingerprint = game.adjudication.combat_commands[protected_key].fingerprint
            game.adjudication.combat_commands[protected_key].fingerprint = '0' * 64
            write_gameplay_state(session, game)
            await db_session.commit()
            rejected = await saved(db_session, session, combat, caster, observer)
            await native(f'{defender}-invalid-ancestor', '/reaction', choice, status=409)
            assert await saved(db_session, session, combat, caster, observer) == rejected and draws == original_draws
            game = read_gameplay_state(session)
            game.adjudication.combat_commands[protected_key].fingerprint = fingerprint
            write_gameplay_state(session, game)
            await db_session.commit()
        stage = await native(f'{defender}-original-counterspell-choice', '/reaction', choice)
        assert stage['reaction_effect']['reactor_id'] == defender
        assert stage['reaction_effect']['counterspelled'] is (mode == 'second-counter')
        await db_session.refresh(session)
        key, actor, payload = reaction_origin(choice, observer.id)
        assert receipt_for(session, combat, key, actor, payload)
        choices.append((key, choice))
    terminal = await native('terminal-original-ai', '/ai-turn', original) if choices else stage
    rows = terminal['target_results']
    assert [(row['target_id'], row['save']['d20'], row['damage']) for row in rows] == list(zip(targets, saves, expected))
    assert not terminal.get('pending_counterspell') and not terminal.get('pending_defense')
    assert terminal['next_turn_index'] == 1
    effects = terminal['dice_result']['dice'].get('enemy_absorptions') or []
    paid = [] if mode == 'successful-save' else available
    assert [(effect['acid_target_id'], effect['source'], effect['counterspelled']) for effect in effects] == [
        (defender, 'ai_enemy_spell_absorb', mode == 'second-counter') for defender in paid]
    state = await saved(db_session, session, combat, caster, observer)
    for target, enemy in state['enemies'].items():
        assert enemy['hp_current'] == 100 - (expected[targets.index(target)] if target in targets else 0)
        assert enemy['spell_slots'] == {'1st': int(target in available and target not in paid)}
        assert ('acid_resistance' in enemy['conditions']) is (target in paid and mode != 'second-counter')
    assert state['operator_slots'] == {'3rd': int(mode not in {'second-counter', 'one-immediate'})}
    assert state['caster_slots'] == {'1st': 3}
    if choices:
        assert await native('exact-terminal-ai', '/ai-turn', original) == terminal
        for key, choice in choices:
            once = await native(f'{key.split(":")[-1]}-terminal-actor-choice', '/reaction', choice)
            assert once['reaction_effect']['reactor_id'] == choice['target_id']
            assert once['target_results'] == rows and not once.get('pending_counterspell')
            assert await native(f'{key.split(":")[-1]}-exact-terminal-choice', '/reaction', choice) == once
    assert await saved(db_session, session, combat, caster, observer) == state
    assert draws == original_draws and planner.await_count == 1
