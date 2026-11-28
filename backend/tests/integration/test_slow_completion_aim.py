"""The server validates a delayed spell's final targets at completion."""
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.combat_slow_spell_delay_service import DELAYED_SPELL
from services.combat_turn_state_service import get_turn_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_slow_ai_spell_delay import post, turn
from tests.integration.test_slow_turn_budget_380 import slowed_fighter  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('slowed_fighter', ['knight'], indirect=True)
@pytest.mark.parametrize('kind', ['missile', 'rays', 'area', 'handoff'])
async def test_slow_keeps_the_paid_cast_but_can_choose_a_new_aim(
        client, db_session, slowed_fighter, combat_server_dice, monkeypatch, kind):
    session, caster, combat, headers, url, _ = slowed_fighter
    names = {'missile': ('Magic Missile', 1, '1st'),
        'rays': ('Scorching Ray', 2, '2nd'), 'area': ('Shatter', 2, '2nd')}
    name, level, slot = names['missile' if kind == 'handoff' else kind]
    caster.known_spells = caster.prepared_spells = [name]
    caster.equipment = {'gear': ['Component Pouch']}
    original_enemy = session.game_state['enemies'][0]
    replacement = {'id': 'replacement', 'name': 'Replacement', 'hp_current': 100,
        'derived': {'hp_max': 100, 'ac': 10}, 'ability_scores': {'con': 10}}
    session.game_state = {**session.game_state, 'enemies': [original_enemy, replacement]}
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, 'target': {'x': 7, 'y': 5},
        'replacement': {'x': 4, 'y': 9}}
    await db_session.commit()
    combat_server_dice(d20=[11, 20, 15, 15, 15, 15, 15, 15], damage=[3])
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    decide = AsyncMock(return_value={'action_type': 'end_turn', '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decide)
    declaration = {**turn(combat), 'caster_id': caster.id, 'request_id': str(uuid4()),
        'spell_name': name, 'spell_level': level, 'target_id': 'target'}
    if kind == 'area':
        declaration['aoe_center'] = '7_5'
    rolled = await post(client, url, headers, 'spell-roll', declaration)
    original = {'pending_spell_id': rolled['pending_spell_id']}
    delayed = await post(client, url, headers, 'spell-confirm', original)
    assert delayed['dice_detail']['slow_spell_delayed']
    await post(client, url, headers, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
    await db_session.refresh(combat)
    await post(client, url, headers, 'ai-turn', turn(combat))
    await db_session.refresh(combat)
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 7, 'y': 5},
        'replacement': {'x': 4, 'y': 7}}
    combat.grid_data = {'6_5': 'wall'}  # Original creature now has total cover.
    if kind == 'handoff':
        combat.entity_positions = {identity: point for identity, point in combat.entity_positions.items()
            if identity != 'replacement'}
    await db_session.commit()
    snapshot = (await client.get(url, headers=headers)).json()
    choice, = snapshot['turn_states'][caster.id]['slow_spell_completions']
    assert choice['available']
    completion = {'pending_spell_id': choice['pending_spell_id']}
    if kind == 'handoff':
        controller_url = f'/game/sessions/{session.id}/characters/{caster.id}'
        await post(client, controller_url, headers, 'controller', {'kind': 'ai', 'policy': 'automatic'})
        original_turn = turn(combat)
        await post(client, url, headers, 'ai-turn', original_turn)
        await db_session.refresh(combat)
        await db_session.refresh(caster)
        await db_session.refresh(session)
        assert all(enemy['hp_current'] == 100 for enemy in session.game_state['enemies'])
        assert turn(combat) != original_turn and decide.await_count == 2
        assert caster.spell_slots[slot] == 1
        assert not get_turn_state(combat, caster.id).get(DELAYED_SPELL)
        duplicate = await client.post(url + '/ai-turn', headers=headers, json=original_turn)
        assert duplicate.status_code == 409, duplicate.text
        return
    if kind == 'area':
        completion['completion_aoe_center'] = '4_7'
        combat_server_dice(d20=[1], damage=[3])
    else:
        blocked = await client.post(url + '/spell-confirm', headers=headers, json=completion)
        assert blocked.status_code == 400, blocked.text
        await db_session.refresh(caster)
        await db_session.refresh(combat)
        assert not get_turn_state(combat, caster.id)['action_used'] and caster.spell_slots[slot] == 1
        completion['completion_target_ids'] = ['replacement']
    final = await post(client, url, headers, 'spell-confirm', completion)
    assert final['damage'] == {'missile': 12, 'rays': 18, 'area': 9}[kind], final
    assert {row['target_id'] for row in final['target_results']} == {'replacement'}
    assert await post(client, url, headers, 'spell-confirm', completion) == final
    conflict = await client.post(url + '/spell-confirm', headers=headers, json={
        'pending_spell_id': completion['pending_spell_id']})
    assert conflict.status_code == 409, conflict.text
    assert await post(client, url, headers, 'spell-confirm', original) == delayed
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert caster.spell_slots[slot] == 1
    assert session.game_state['enemies'][0]['hp_current'] == 100
