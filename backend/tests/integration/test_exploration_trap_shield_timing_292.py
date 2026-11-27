"""A paid exploration Shield uses the same six-second boundary as other conditions."""
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.auth import create_token
from services.dnd_rules import get_effective_derived
from services.exploration_counter_context import budget
from services.langgraph_client import langgraph_client
from services.long_casting_clock_service import world_tick
from tests.integration.test_exploration_trap_attack_disarm_absorb_receipts_213 import setup_wizard
from tests.integration.test_mage_armor_commands import command
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


async def test_shield_blocks_later_attack_until_real_world_interval(
        client, db_session, sample_session, sample_character, sample_user, monkeypatch, recorded_dice):
    session, actor = sample_session, sample_character
    setup_wizard(actor, ['Shield', 'Mage Armor'])
    actor.derived = {**actor.derived, 'ac': 10, 'calculated_ac': 10}
    actor.spell_slots = {'1st': 3}
    actor.equipment = {'gear': ['Component Pouch']}
    session.combat_active = False
    await db_session.commit()
    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    reaction_path = f'/game/sessions/{session.id}/exploration-reaction'
    roll, rolled = recorded_dice
    original_tick = world_tick(session)

    async def attack(name, dice):
        trap = {'id': name, 'name': name, 'attack_bonus': 8, 'damage_dice': '1d6',
            'damage_type': 'piercing', 'conditions_on_hit': ['poisoned']}
        monkeypatch.setattr(langgraph_client, 'call_dm_agent', AsyncMock(return_value={'success': True,
            'result': json.dumps({'action_type': 'exploration', 'narrative': name, 'needs_check': {'required': False},
                'state_delta': {'trap_attacks': [{'target_id': actor.id, 'trap': trap}]}})}))
        roll(d20=[6], damage=dice)
        response = await client.post('/game/action', headers=headers, json={'session_id': session.id,
            'character_id': actor.id, 'action_text': name, 'idempotency_key': str(uuid4())})
        assert response.status_code == 200, response.text
        return response.json()

    first = await attack('First dart', [6])
    prompt = first['exploration_reaction_prompt']
    assert prompt['attack_total'] == 14 and prompt['target_ac'] == 10
    decision = {'character_id': actor.id, 'prompt_id': prompt['id'], 'reaction_type': 'shield', 'spell_slot_level': 1}
    resolved = await client.post(reaction_path, headers=headers, json=decision)
    assert resolved.status_code == 200 and resolved.json()['reaction_effect']['blocked_attack']
    await db_session.refresh(actor)
    assert actor.conditions == ['shield_spell'] and actor.hp_current == 30
    assert rolled == [(20, 6), (6, 6)]

    later = await attack('Second dart', [])
    assert not later['exploration_reaction_prompt']
    saved_attack, = [row for row in later['dice_display'] if row.get('kind') == 'attack_roll']
    assert saved_attack['target_ac'] == 15 and not saved_attack['hit']
    assert rolled == [(20, 6), (6, 6), (20, 6)]
    await db_session.refresh(session)
    assert world_tick(session) == original_tick and budget(session).used == [actor.id]

    advanced = await command(client, f'/characters/{actor.id}/mage-armor', headers,
        operation='cast', target_id=actor.id, spell_level=1)
    assert advanced.status_code == 200, advanced.text
    await db_session.refresh(actor)
    await db_session.refresh(session)
    assert world_tick(session) == original_tick + 1 and not budget(session).used
    assert 'shield_spell' not in actor.conditions and 'shield_spell' not in actor.condition_durations
    assert get_effective_derived(actor)['ac'] == 13
    final = await attack('Third dart', [6])
    assert final['exploration_reaction_prompt']['target_ac'] == 13
    assert rolled == [(20, 6), (6, 6), (20, 6), (20, 6), (6, 6)] and actor.hp_current == 30
