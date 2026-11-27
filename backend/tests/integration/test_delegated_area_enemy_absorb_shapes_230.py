"""Verify the other native delegated area shapes use their saved Absorb Elements damage."""

from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.combat_death_save_service import turn_token
from tests.integration.test_enemy_absorb_direct_or_ray_218 import authentic_absorber, upload_env  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import saved
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('spell,level,slot,type_,die,count,line_x,witness,wait', [
    ('Burning Hands', 1, '1st', 'fire', 6, 3, 4, (15, 6), True),
    ('Shatter', 2, '2nd', 'thunder', 8, 3, 5, (19, 11), False),
    ('Lightning Bolt', 3, '3rd', 'lightning', 6, 8, 8, (15, 6), True),
])
async def test_delegated_area_native_absorb_preserves_saved_typed_roll(
        client, db_session, monkeypatch, authentic_absorber, spell, level, slot, type_, die, count, line_x,
        witness, wait):
    session, combat, caster, observer, enemy_id, host, guest, queue_dice, rolls = authentic_absorber
    caster.cantrips = []
    caster.known_spells = caster.prepared_spells = [spell]
    caster.spell_slots = {slot: 2}
    caster.equipment = {'gear': ['Component Pouch']}
    enemy, = deepcopy(session.game_state['enemies'])
    enemy['spell_slots'] = {'1st': 1}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 2, 'y': 5},
        enemy_id: {'x': line_x, 'y': 5}, observer.id: {'x': witness[0], 'y': witness[1]}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    await request(client, 'shape-controller', f'/game/sessions/{session.id}/characters/{caster.id}/controller',
        host, {'kind': 'ai', 'policy': 'assist'})

    async def choose(messages):
        line = next(row for row in messages[-1].content.splitlines() if row.startswith('本轮候选行动'))
        (selected,) = [row for row in json.loads(line.partition('：')[2]) if row['action_type'] == 'spell'
            and row['target_id'] == enemy_id and row['spell_level'] == level]
        return SimpleNamespace(content=json.dumps({'option_id': selected['option_id']}))

    planner = AsyncMock(side_effect=choose)
    monkeypatch.setattr('services.ai_combat_agent.get_llm', lambda **_: SimpleNamespace(ainvoke=planner))
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    queue_dice(d20=[4], damage=[3] * count)
    rolls.clear()
    original = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    terminal = await request(client, 'shape-original', url + '/ai-turn', host, original)
    assert bool(terminal.get('pending_counterspell')) is wait and planner.await_count == 1
    expected_dice = [(20, 4), *([(die, 3)] * count)]
    assert rolls == expected_dice
    if wait:
        before = await saved(db_session, session, combat, caster, observer)
        assert before['enemies'][enemy_id]['hp_current'] == 100 and before['caster_slots'] == {slot: 1}
        board = await request(client, 'shape-guest-board', url, guest)
        prompt = board['turn_states'][observer.id]['pending_spell_reaction']
        assert prompt['caster_id'] == enemy_id and '吸收元素' in prompt['spell_name']
        command = choice(observer, combat, prompt, 'decline')
        child = await request(client, 'shape-guest-choice', url + '/reaction', guest, command)
        assert await request(client, 'shape-child-replay', url + '/reaction', guest, command) == child
        terminal = await request(client, 'shape-original-replay', url + '/ai-turn', host, original)
    raw = 3 * count
    row, = terminal['target_results']
    assert (row['target_id'], row['damage'], row['save']['d20']) == (enemy_id, raw // 2, 4)
    effect, = terminal['dice_result']['dice']['enemy_absorptions']
    assert (effect['area_target_id'], effect['damage_type'], effect['original_damage'], effect['reduced_damage']) == (
        enemy_id, type_, raw, raw // 2)
    after = await saved(db_session, session, combat, caster, observer)
    assert after['caster_slots'] == {slot: 1} and after['enemies'][enemy_id]['spell_slots'] == {'1st': 0}
    assert after['enemies'][enemy_id]['hp_current'] == 100 - raw // 2 and after['operator_slots'] == {'3rd': 1}
    assert rolls == expected_dice and planner.await_count == 1
