"""A real exploration Shield carries its original protection to the caster's first turn."""
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.auth import create_token
from services.exploration_counter_context import budget
from services.langgraph_client import langgraph_client
from services.long_casting_clock_service import world_tick
from services.location_graph_service import build_location_graph_from_module
from tests.integration.test_exploration_trap_attack_disarm_absorb_receipts_213 import setup_wizard
from tests.integration.test_mending_targets import scene
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('caster_first', [False, True], ids=['ally-waits', 'caster-starts'])
async def test_paid_exploration_shield_until_actual_first_own_turn(
        client, db_session, sample_session, sample_character, sample_user, sample_module, monkeypatch,
        recorded_dice, caster_first):
    session, actor = sample_session, sample_character
    setup_wizard(actor, ['Shield'])
    actor.derived = {**actor.derived, 'ac': 10, 'calculated_ac': 10}
    actor.spell_slots = {'1st': 1}
    content = {**sample_module.parsed_content, 'scenes': [{
        'id': 'arch', 'name': 'Arch', 'description': 'A quiet stone arch.',
        'combat_start': {'party': [{'x': 5, 'y': 5}], 'enemies': {'arch-guard': [{'x': 6, 'y': 5}]}},
    }], 'monsters': [{'id': 'arch-guard', 'name': 'Arch guard', 'hp': 30, 'ac': 12, 'actions': [
        {'name': 'Staff', 'attack_bonus': 3, 'damage_dice': '1d6', 'damage_type': 'bludgeoning'},
    ]}]}
    sample_module.parsed_content = content
    graph = build_location_graph_from_module(content)
    graph['current_location_id'] = 'arch'
    session.game_state = {**session.game_state, 'location_graph': graph}
    scene(session, actor, {})
    await db_session.commit()

    actor_id = actor.id
    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    reaction_url = f'/game/sessions/{session.id}/exploration-reaction'
    combat_url = f'/game/combat/{session.id}'
    initial_tick = world_tick(session)
    trap = {'id': 'arch-dart', 'name': 'Arch dart', 'attack_bonus': 8, 'damage_dice': '1d6',
        'damage_type': 'piercing'}

    def narrative(action_type, delta):
        monkeypatch.setattr(langgraph_client, 'call_dm_agent', AsyncMock(return_value={'success': True,
            'result': json.dumps({'action_type': action_type, 'narrative': action_type,
                'needs_check': {'required': False}, 'state_delta': delta})}))

    def action(text):
        return {'session_id': session.id, 'character_id': actor_id,
            'action_text': text, 'idempotency_key': str(uuid4())}

    rolls, rolled = recorded_dice
    narrative('exploration', {'trap_attacks': [{'target_id': actor_id, 'trap': trap}]})
    rolls(d20=[6], damage=[6])
    opening = await request(client, 'exploration-trap-original', '/game/action', headers, action('Inspect the arch'))
    prompt = opening['exploration_reaction_prompt']
    assert prompt['attack_total'] == 14 and prompt['target_ac'] == 10
    choice = {'character_id': actor_id, 'prompt_id': prompt['id'], 'reaction_type': 'shield', 'spell_slot_level': 1}
    cast = await request(client, 'exploration-shield-original', reaction_url, headers, choice)
    assert cast['reaction_effect']['blocked_attack']
    await db_session.refresh(session)
    await db_session.refresh(actor)
    assert actor.conditions == ['shield_spell'] and actor.spell_slots == {'1st': 0}
    assert actor.hp_current == 30 and budget(session).used == [actor_id]
    assert world_tick(session) == initial_tick

    initiative = [18, 2] if caster_first else [2, 18]
    rolls(d20=initiative, damage=[])
    narrative('combat_start', {'combat_trigger': True, 'combat_trigger_reason': 'The arch guard attacks.',
        'initial_enemies': [{'monster_id': 'arch-guard'}]})
    start = action('Face the arch guard')
    joined = await request(client, 'enter-combat-original', '/game/action', headers, start)
    assert joined['combat_triggered'] and joined.get('exploration_reaction_prompt') is None
    board = await request(client, 'read-first-initiative', combat_url, headers)
    player = board['entities'][actor_id]
    enemy_id, = [identity for identity, entity in board['entities'].items() if entity['is_enemy']]
    first = board['turn_order'][board['current_turn_index']]['character_id']
    assert first == (actor_id if caster_first else enemy_id)
    assert ('shield_spell' in player['conditions']) is not caster_first
    assert bool(board['turn_states'].get(actor_id, {}).get('reaction_used')) is not caster_first
    await db_session.refresh(session)
    assert world_tick(session) == initial_tick

    if not caster_first:
        planner = AsyncMock(return_value={'action_type': 'attack', 'target_id': actor_id})
        monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', planner)
        monkeypatch.setattr('services.ai_combat_agent.calc_difficulty', lambda _: 'normal')
        rolls(d20=[10], damage=[])
        token = f"1:0:{enemy_id}"
        attack = await request(client, 'enemy-attacks-before-own-turn', combat_url + '/ai-turn', headers,
            {'combat_id': board['combat_id'], 'expected_turn_token': token})
        assert (attack['attack_result']['attack_total'], attack['attack_result']['target_ac'],
            attack['attack_result']['hit']) == (13, 15, False)
        assert attack['damage'] == 0 and planner.await_count == 1
        board = await request(client, 'read-caster-own-turn', combat_url, headers)
        assert board['turn_order'][board['current_turn_index']]['character_id'] == actor_id
        assert not board['turn_states'][actor_id].get('reaction_used')

    assert 'shield_spell' not in board['entities'][actor_id]['conditions']
    replay = await request(client, 'read-original-trap-shield-receipt', reaction_url, headers, choice)
    assert replay['reaction_effect'] == cast['reaction_effect']
    assert await request(client, 'replay-combat-entry', '/game/action', headers, start) == joined
    await db_session.refresh(actor)
    await db_session.refresh(session)
    assert 'shield_spell' not in actor.condition_durations and actor.hp_current == 30
    assert actor.spell_slots == {'1st': 0} and world_tick(session) == initial_tick
    assert rolled == [(20, 6), (6, 6), *((20, die) for die in initiative),
        *([] if caster_first else [(20, 10)])]
