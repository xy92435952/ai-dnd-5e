"""Run delegated area damage and enemy Absorb Elements through native HTTP."""
from copy import deepcopy
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.character_control_service import is_ai_controlled
from services.combat_death_save_service import turn_token
from services.combat_ice_storm_terrain_service import SOURCE_KEY
from services.dnd_rules import calc_derived
from services.instant_counterspell_service import windows
from tests.integration.test_enemy_absorb_direct_or_ray_218 import (  # noqa: F401
    authentic_absorber, upload_env,
)
from tests.integration.test_enemy_spell_shield_counters_188 import saved
from tests.integration.test_ice_storm_152_acceptance import assert_public
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('spell, answer', [
    ('Ice Storm', 'decline'),
    ('Ice Storm', 'counterspell'),
    ('Ice Storm', 'exhausted'),
    ('Thunderwave', 'decline'),
])
async def test_delegated_area_preserves_typed_damage_saves_and_effect(
        client, db_session, monkeypatch, authentic_absorber, spell, answer):
    session, combat, caster, observer, defender_id, host, guest, queue_dice, rolls = authentic_absorber
    ice = spell == 'Ice Storm'
    spell_level, slot = (4, '4th') if ice else (1, '1st')
    caster.level = 9
    caster.derived = calc_derived('Wizard', caster.level, caster.ability_scores)
    caster.cantrips = []
    caster.known_spells = caster.prepared_spells = [spell]
    caster.spell_slots = {slot: 2}
    caster.equipment = {'gear': ['Dust', 'Water']} if ice else {}
    defender, = deepcopy(session.game_state['enemies'])
    defender['spell_slots'] = {'1st': int(answer != 'exhausted')}
    second_id = 'non-absorbing-archivist'
    second = {**deepcopy(defender), 'id': second_id, 'name': 'Other archivist',
              'spell_slots': {'1st': 0}}
    session.game_state = {**session.game_state, 'enemies': [defender, second]}
    target_positions = {
        defender_id: {'x': 8 if ice else 4, 'y': 5, 'z': 0},
        second_id: {'x': 9 if ice else 5, 'y': 6, 'z': 0},
    }
    combat.entity_positions = {**combat.entity_positions, **target_positions}
    combat.turn_order = [*combat.turn_order[:2],
                         {'character_id': second_id, 'name': second['name'], 'is_enemy': True},
                         *combat.turn_order[2:]]
    await db_session.commit()

    label = f"{'ice' if ice else 'thunder'}-{answer}"
    controller = await request(client, label + '-controller',
        f'/game/sessions/{session.id}/characters/{caster.id}/controller', host,
        {'kind': 'ai', 'policy': 'assist'})
    assert controller['controller']['kind'] == 'ai'
    await db_session.refresh(session)
    assert is_ai_controlled(session, caster) and not is_ai_controlled(session, observer)

    selected = []

    async def choose(messages):
        line = next(line for line in messages[-1].content.splitlines() if line.startswith('本轮候选行动'))
        options = json.loads(line.partition('：')[2])
        option = next(row for row in options if row['action_type'] == 'spell'
                      and row['target_id'] == defender_id and row['spell_level'] == spell_level)
        selected.append(option)
        return SimpleNamespace(content=json.dumps({'option_id': option['option_id']}))

    planner = AsyncMock(side_effect=choose)
    monkeypatch.setattr('services.ai_combat_agent.get_llm', lambda **_: SimpleNamespace(ainvoke=planner))
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    damage = [4, 4, 3, 3, 3, 3] if ice else [5, 5]
    damage_faces = [8, 8, 6, 6, 6, 6] if ice else [8, 8]
    components = [('bludgeoning', 8), ('cold', 12)] if ice else [('thunder', 10)]
    total = sum(damage)
    queue_dice(d20=[4, 17], damage=damage)
    rolls.clear()
    original_dice = [(20, 4), (20, 17), *zip(damage_faces, damage)]
    url = f'/game/combat/{session.id}'
    original = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}

    async def native(name, route='', headers=host, payload=None, *, status=200):
        result = await request(client, label + '-' + name, url + route, headers, payload, status=status)
        if status == 200:
            assert_public(result)
        return result

    def evidence(name, facts):
        if directory := os.environ.get('A230_EVIDENCE_DIR'):
            with monkeypatch.context() as env:
                env.setenv('C189_EVIDENCE_DIR', directory)
                capture(label + '-' + name, facts)

    opening = await native('original-ai', '/ai-turn', payload=original)
    held = await saved(db_session, session, combat, caster, observer)
    held_hp = [held['enemies'][key]['hp_current'] for key in (defender_id, second_id)]
    evidence('checkpoint', {
        'selections': selected, 'hp': held_hp, 'rolled': rolls,
        'caster_slots': held['caster_slots'], 'enemy_slots': held['enemies'][defender_id]['spell_slots'],
        'pending': bool(opening.get('pending_counterspell')),
    })
    assert rolls == original_dice and planner.await_count == 1 and held['caster_slots'] == {slot: 1}

    terminal = opening
    if answer != 'exhausted':
        assert opening.get('pending_counterspell') and opening.get('pending_defense'), held_hp
        assert held_hp == [100, 100] and held['enemies'][defender_id]['spell_slots'] == {'1st': 0}
        assert held['turn_states'][defender_id]['reaction_used'] and not opening.get('reaction_prompt')
        assert not held['game_state'].get(SOURCE_KEY)
        assert all(combat.entity_positions[key] == point for key, point in target_positions.items())
        assert await native('opening-replay', '/ai-turn', payload=original) == opening

        window, = windows(session).values()
        assert window.caster_id == defender_id and window.reactor_id == observer.id
        frame = window.pending_snapshot
        sequence = frame['area_sequence']
        assert sequence['phase'] == 'defenses' and sequence['shared_damage']['raw'] == total
        assert not any(row.get('application') for row in sequence['checkpoints'].values())
        assert [frame['resolved_saves'][key]['d20'] for key in (defender_id, second_id)] == [4, 17]
        assert [(row['damage_type'], row['damage']) for row in frame['area_damage']['components']] == components

        board = await native('guest-board', headers=guest)
        prompt = board['turn_states'][observer.id]['pending_spell_reaction']
        assert prompt['caster_id'] == defender_id and prompt['trigger'] == 'spell_cast'
        command = choice(observer, combat, prompt, answer,
            **({'spell_slot_level': 3} if answer == 'counterspell' else {}))
        terminal_child = await native('answer', '/reaction', guest, command)
        assert not terminal_child.get('pending_counterspell')
        assert await native('child-replay', '/reaction', guest, command) == terminal_child
        terminal = await native('terminal-ai', '/ai-turn', payload=original)
    else:
        assert not opening.get('pending_counterspell')

    expected = 14 if ice and answer == 'decline' else 5 if not ice and answer == 'decline' else total
    targets = {row['target_id']: row for row in terminal['target_results']}
    assert [targets[key]['save']['d20'] for key in (defender_id, second_id)] == [4, 17]
    assert [targets[key]['damage'] for key in (defender_id, second_id)] == [expected, total // 2]
    assert [(row['damage_type'], row['damage']) for row in targets[defender_id]['damage_components']] == (
        [('bludgeoning', 8), ('cold', expected - 8)] if ice else [('thunder', expected)])
    dice = terminal['dice_result']['dice']
    if answer != 'exhausted':
        effect, = dice['enemy_absorptions']
        assert (effect['reactor_id'], effect['damage_type'], effect['reduced_damage']) == (
            defender_id, 'cold' if ice else 'thunder', expected)
        assert effect['counterspelled'] is (answer == 'counterspell')

    settled = await saved(db_session, session, combat, caster, observer)
    assert settled['operator_slots'] == {'3rd': int(answer != 'counterspell')}
    assert settled['caster_slots'] == {slot: 1}
    assert [settled['enemies'][key]['hp_current'] for key in (defender_id, second_id)] == [100 - expected, 100 - total // 2]
    if ice:
        record, = settled['game_state'][SOURCE_KEY]['applications'].values()
        assert record['caster_id'] == caster.id and record['active']
        assert record['applied_turn_token'] == original['expected_turn_token']
        assert record['clock'] == 'caster_next_turn_end' and dice['terrain_effect'] == record['result']
        assert {'8_5', '9_6'} <= set(record['cells'])
        board = await native('terminal-board')
        terrain, = [row for row in board['grid_data']['_terrain_overlays'] if row['effect'] == 'ice_storm']
        assert set(terrain['cells']) == set(record['cells'])
    else:
        assert combat.entity_positions[defender_id]['x'] == target_positions[defender_id]['x'] + 2
        assert combat.entity_positions[second_id] == target_positions[second_id]
        assert dice['sound_effect']['range_ft'] == 300
    assert not windows(session)
    if answer == 'exhausted':
        stale = await native('stale-root-control', '/ai-turn', payload=original, status=409)
        assert 'stale' in stale['detail']
    else:
        assert await native('exact-root-again', '/ai-turn', payload=original) == terminal
    assert await saved(db_session, session, combat, caster, observer) == settled
    assert rolls == original_dice and planner.await_count == 1
    evidence('terminal', {
        'rolled': rolls,
        'targets': [{key: row[key] for key in ('target_id', 'damage', 'save', 'damage_components')}
                    for row in targets.values()],
        'area_effect': (dice['terrain_effect'] if ice else dice['sound_effect']),
        'absorptions': dice.get('enemy_absorptions', []),
        'caster_slots': settled['caster_slots'], 'counter_slots': settled['operator_slots'],
    })
