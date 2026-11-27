"""Native Fireball defense binds each defending enemy to one original delegated cast."""

from copy import deepcopy
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.ai_counterspell_service import identity
from services.character_control_service import is_ai_controlled
from services.combat_banishment_service import begin_banishment, is_banished
from services.combat_death_save_service import turn_token
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.instant_counterspell_service import windows
from tests.integration.test_c207_control_presence import engine  # noqa: F401
from tests.integration.test_enemy_absorb_direct_or_ray_218 import authentic_absorber, upload_env  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import saved
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_thunderwave_ready_scorching_ray_shield_receipts_204 import receipt_for, reaction_origin
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('mode,available,expected', [
    ('first-decline', (0,), (12, 12)),
    ('second-counter', (1,), (24, 12)),
    ('both-decline', (0, 1), (12, 6)),
    ('exhausted', (), (24, 12)),
    ('second-departs', (1,), (24, None)),
], ids=['first-decline', 'second-counter', 'both-decline', 'exhausted', 'second-departs'])
async def test_delegated_fireball_preserves_shared_damage_and_defense_receipts(
        client, db_session, monkeypatch, authentic_absorber, mode, available, expected):
    evidence = os.environ.get('C230_EVIDENCE_DIR')
    if evidence:
        monkeypatch.setenv('C189_EVIDENCE_DIR', evidence)
    session, combat, caster, observer, first_id, host, guest, queue_dice, rolls = authentic_absorber
    caster.cantrips = []
    caster.known_spells = caster.prepared_spells = ['Fireball']
    caster.spell_slots = {'3rd': 2}
    caster.equipment = {'gear': ['Component Pouch']}
    first, = deepcopy(session.game_state['enemies'])
    first['spell_slots'] = {'1st': int(0 in available)}
    second_id = 'second-fireball-archivist'
    second = {**deepcopy(first), 'id': second_id, 'name': 'Other archivist',
              'spell_slots': {'1st': int(1 in available)}}
    defenders = [first, second]
    enemies = [first_id, second_id]
    session.game_state = {**session.game_state, 'enemies': defenders}
    combat.entity_positions = {**combat.entity_positions, second_id: {'x': 9, 'y': 6, 'z': 0}}
    combat.turn_order = [*combat.turn_order[:2],
                         {'character_id': second_id, 'name': second['name'], 'is_enemy': True},
                         *combat.turn_order[2:]]
    await db_session.commit()

    url = f'/game/combat/{session.id}'

    async def native(label, endpoint='', payload=None, *, headers=host, status=200):
        return await request(client, f'{mode}-{label}', url + endpoint, headers, payload, status=status)

    assert not is_ai_controlled(session, caster)
    controller = await request(client, f'{mode}-native-controller',
        f'/game/sessions/{session.id}/characters/{caster.id}/controller', host,
        {'kind': 'ai', 'policy': 'assist'})
    assert controller['controller']['kind'] == 'ai'
    await db_session.refresh(session)
    assert is_ai_controlled(session, caster) and not is_ai_controlled(session, observer)
    chosen_candidates = []

    async def choose(messages):
        line = next(line for line in messages[-1].content.splitlines() if line.startswith('本轮候选行动'))
        options = json.loads(line.partition('：')[2])
        (option,) = [row for row in options if row['action_type'] == 'spell'
                     and row['target_id'] == first_id and row['spell_level'] == 3]
        chosen_candidates.append(option)
        return SimpleNamespace(content=json.dumps({'option_id': option['option_id']}))

    planner = AsyncMock(side_effect=choose)
    monkeypatch.setattr('services.ai_combat_agent.get_llm', lambda **_: SimpleNamespace(ainvoke=planner))
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    saves, pool = [4, 17], [3] * 8
    draws = [(20, 4), (20, 17), *([(6, 3)] * 8)]
    queue_dice(d20=saves, damage=pool)
    rolls.clear()
    original = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    root_key = identity(combat.id, original['expected_turn_token'])
    opening = await native('original-ai', '/ai-turn', original)
    paid = await saved(db_session, session, combat, caster, observer)
    capture(f'{mode}-observed-start', {
        'candidate': chosen_candidates, 'planner_calls': planner.await_count, 'rolls': rolls,
        'hp': [paid['enemies'][enemy]['hp_current'] for enemy in enemies],
        'enemy_slots': [paid['enemies'][enemy]['spell_slots'] for enemy in enemies],
        'original_caster_slots': paid['caster_slots'], 'guest_slots': paid['operator_slots'],
        'pending_counterspell': bool(opening.get('pending_counterspell')),
    })
    assert planner.await_count == 1 and paid['caster_slots'] == {'3rd': 1}
    assert rolls == draws and opening['actor_id'] == caster.id
    assert bool(opening.get('pending_counterspell')) is bool(available)
    previous = []
    for cursor in available:
        enemy_id = enemies[cursor]
        current = await saved(db_session, session, combat, caster, observer)
        assert all(current['enemies'][enemy]['hp_current'] == 100 for enemy in enemies)
        assert current['caster_slots'] == {'3rd': 1} and current['operator_slots'] == {'3rd': 1}
        assert current['turn_states'][caster.id]['action_used'] and combat.current_turn_index == 0
        assert current['enemies'][enemy_id]['spell_slots'] == {'1st': 0}
        assert current['turn_states'][enemy_id]['reaction_used']
        assert 'fire_resistance' not in current['enemies'][enemy_id]['conditions']
        (window,) = windows(session).values()
        assert window.caster_id == enemy_id and window.reactor_id == observer.id
        assert window.turn_token == original['expected_turn_token']
        frame = window.pending_snapshot
        sequence = frame['area_sequence']
        assert frame['spell_target'] == enemy_id
        assert sequence['targets'] == enemies and sequence['index'] == cursor
        assert sequence['phase'] == 'defenses' and sequence['results'] == []
        assert sequence['shared_damage']['raw'] == 24
        assert sequence['shared_damage']['dice']['base_roll']['rolls'] == pool
        assert frame['area_damage']['components'][0]['damage'] == [24, 12][cursor]
        assert frame['area_damage']['save_result'] == frame['resolved_saves'][enemy_id]
        assert [frame['resolved_saves'][enemy]['d20'] for enemy in enemies] == saves
        assert not frame['area_damage'].get('application')
        assert receipt_for(session, combat, root_key, caster.id, original)

        waiting = await native(f'{cursor}-waiting-parent', '/ai-turn', original)
        assert waiting.get('pending_counterspell') and waiting.get('pending_defense')
        assert await native(f'{cursor}-exact-waiting-parent', '/ai-turn', original) == waiting
        public = await native(f'{cursor}-host-board')
        private = await native(f'{cursor}-guest-board', headers=guest)
        prompt = private['turn_states'][observer.id]['pending_spell_reaction']
        assert prompt['caster_id'] == enemy_id and prompt['reactor_character_id'] == observer.id
        assert prompt['context'].startswith(defenders[cursor]['name'])
        assert [option['spell_slot_level'] for option in prompt['options']] == [3]
        assert prompt['pending_reaction_id'] not in json.dumps([waiting, public])
        assert all(field not in json.dumps([waiting, public, private])
                   for field in ('area_sequence', 'ai_spell_continuation', 'pending_snapshot', 'resolved_saves'))

        if mode == 'second-counter':
            decision = counter_choice(observer, combat, prompt, 'counterspell', spell_slot_level=3)
        else:
            decision = counter_choice(observer, combat, prompt, 'decline')
        await native(f'{cursor}-host-cannot-use-guest-reaction', '/reaction', decision, status=403)
        await native(f'{cursor}-wrong-defender', '/reaction', {**decision, 'target_id': enemies[1 - cursor]},
                     headers=guest, status=409)
        assert await saved(db_session, session, combat, caster, observer) == current and rolls == draws

        if previous or mode == 'second-counter':
            # The prior command of a different defender is still an ancestor of this choice.
            protected_key = previous[-1][0] if previous else root_key
            game = read_gameplay_state(session)
            original_fingerprint = game.adjudication.combat_commands[protected_key].fingerprint
            game.adjudication.combat_commands[protected_key].fingerprint = '0' * 64
            write_gameplay_state(session, game)
            await db_session.commit()
            protected = await saved(db_session, session, combat, caster, observer)
            await native(f'{cursor}-wrong-ancestor', '/reaction', decision, headers=guest, status=409)
            assert await saved(db_session, session, combat, caster, observer) == protected and rolls == draws
            game = read_gameplay_state(session)
            game.adjudication.combat_commands[protected_key].fingerprint = original_fingerprint
            write_gameplay_state(session, game)
            await db_session.commit()

        if mode == 'second-departs':
            observer.concentration = 'Banishment'
            await begin_banishment(db_session, session=session, combat=combat, caster_id=observer.id,
                target_ids=[enemy_id], spell_level=4, cast_id='paid-fireball-defender-departure')
            await db_session.commit()
            assert enemy_id not in combat.entity_positions
        child = await native(f'{cursor}-original-counter-choice', '/reaction', decision, headers=guest)
        assert child['reaction_effect']['reactor_id'] == child['reaction_effect']['area_target_id'] == enemy_id
        assert child['reaction_effect']['counterspelled'] is (mode == 'second-counter')
        assert child['reaction_effect']['cancelled'] is (mode == 'second-departs')
        await db_session.refresh(session)
        key, actor, payload = reaction_origin(decision, observer.id)
        assert receipt_for(session, combat, key, actor, payload)
        previous.append((key, decision))

    terminal = await native('terminal-original-ai', '/ai-turn', original) if available else opening
    rows = terminal['target_results']
    assert [(row['target_id'], row['save']['d20'], row['damage']) for row in rows] == [
        (enemy, d20, damage) for enemy, d20, damage in zip(enemies, saves, expected) if damage is not None]
    assert not terminal.get('pending_counterspell') and not terminal.get('pending_defense')
    await db_session.refresh(combat)
    assert terminal['next_turn_index'] == combat.current_turn_index == 1
    detail = terminal['dice_result']['dice']
    assert detail['base_roll']['rolls'] == pool and detail['base_roll']['total'] == 24
    effects = detail.get('enemy_absorptions') or []
    assert [(effect['reactor_id'], effect['area_target_id'], effect['source'], effect['counterspelled'],
             effect['cancelled'], effect['original_damage'], effect.get('reduced_damage'))
            for effect in effects] == [
        (enemies[cursor], enemies[cursor], 'ai_enemy_spell_absorb', mode == 'second-counter',
         mode == 'second-departs', (24, 12)[cursor], expected[cursor]) for cursor in available]
    settled = await saved(db_session, session, combat, caster, observer)
    for cursor, enemy_id in enumerate(enemies):
        enemy = settled['enemies'][enemy_id]
        assert enemy['hp_current'] == 100 - (expected[cursor] or 0)
        assert enemy['spell_slots'] == {'1st': 0}
        # The first defender has already begun its next turn by this response.
        assert ('fire_resistance' in enemy['conditions']) is (
            cursor == 1 and cursor in available and mode == 'both-decline')
    if mode == 'second-departs':
        assert is_banished(settled['enemies'][second_id])
    assert settled['operator_slots'] == {'3rd': int(mode != 'second-counter')}
    assert settled['caster_slots'] == {'3rd': 1}
    assert not windows(session) and not settled['turn_states'][caster.id].get('ai_spell_continuation')
    if available:
        assert await native('exact-terminal-ai', '/ai-turn', original) == terminal
        for cursor, (_, decision) in zip(available, previous):
            once = await native(f'{cursor}-terminal-guest-choice', '/reaction', decision, headers=guest)
            assert once['reaction_effect']['reactor_id'] == enemies[cursor]
            assert once['target_results'] == rows and not once.get('pending_counterspell')
            assert await native(f'{cursor}-exact-terminal-choice', '/reaction', decision, headers=guest) == once
    assert await saved(db_session, session, combat, caster, observer) == settled
    assert rolls == draws and planner.await_count == 1
    capture(f'{mode}-observed-end', {
        'rolls': rolls, 'damages': [row['damage'] for row in rows],
        'hp': [settled['enemies'][enemy]['hp_current'] for enemy in enemies],
        'guest_slots': settled['operator_slots'], 'effects': effects,
    })