"""The real attack and failed-disarm trap paths may offer Absorb Elements before injury."""
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.auth import create_token
from services.dnd_rules import calc_derived
from services.langgraph_client import langgraph_client
from tests.integration.test_mending_targets import scene
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request as native_request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('kind,element,original_d20,damage_dice,expected_damage,may_absorb', [
    ('attack', 'fire', [15], [6], 3, True),
    ('attack', 'fire', [1], [], 0, False),
    ('attack', 'piercing', [15], [6], 6, False),
    ('disarm', 'fire', [1, 1], [6], 3, True),
    ('disarm', 'fire', [20], [], 0, False),
    ('disarm', 'piercing', [1, 1], [6], 6, False),
], ids=['attack-fire-hit', 'attack-miss', 'attack-piercing', 'failed-disarm', 'successful-disarm', 'disarm-piercing'])
async def test_attack_and_disarm_traps_preserve_original_roll_and_native_receipt(
        client, db_session, sample_user, sample_session, sample_character, recorded_dice,
        monkeypatch, request, kind, element, original_d20, damage_dice, expected_damage, may_absorb):
    session, wizard = sample_session, sample_character
    label = request.node.callspec.id
    wizard.char_class, wizard.subclass, wizard.level = 'Wizard', None, 5
    wizard.ability_scores = {'str': 10, 'dex': 10, 'con': 14, 'int': 16, 'wis': 10, 'cha': 10}
    wizard.derived = {**calc_derived('Wizard', 5, wizard.ability_scores), 'hp_max': 30}
    wizard.hp_current = 30
    wizard.equipment, wizard.class_resources, wizard.conditions = {}, {}, []
    wizard.known_spells = wizard.prepared_spells = ['Absorb Elements']
    wizard.spell_slots = {'1st': 2, '3rd': 1}
    scene(session, wizard, {wizard.id: {'x': 5, 'y': 5}})
    await db_session.commit()

    trap_id = str(uuid4())
    trap = {'id': trap_id, 'name': 'Furnace lance', 'attack_bonus': 8, 'save_ability': 'dex',
        'save_dc': 15, 'disarm_dc': 15, 'trigger_on_failed_disarm': True, 'half_on_save': False,
        'damage_type': element, 'damage_dice': '1d6'}
    key = 'trap_attacks' if kind=='attack' else 'trap_disarms'
    next_choice = {'text': 'Check the furnace latch', 'kind': 'explore'}
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration',
        'narrative': 'The furnace lance swings as you handle the latch.',
        'needs_check': {'required': False},
        'state_delta': {key: [{'actor_id': wizard.id, 'target_id': wizard.id, 'trap': trap}]},
        'player_choices': [next_choice],
    })})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    choose, rolls = recorded_dice
    choose(d20=original_d20, damage=damage_dice)
    auth = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    action = {'session_id': session.id, 'character_id': wizard.id,
        'action_text': 'I try the furnace latch.', 'idempotency_key': str(uuid4())}
    first = await native_request(client, f'{label}-actual-action', '/game/action', auth, action)
    assert await native_request(client, f'{label}-waiting-replay', '/game/action', auth, action) == first
    await db_session.refresh(wizard)
    await db_session.refresh(session)
    prompt = first['exploration_reaction_prompt']
    capture(f'{label}-original', {'hp': wizard.hp_current, 'dice': rolls,
        'trap_state': session.game_state.get('trap_states', {}).get(trap_id), 'prompt': prompt})
    expected_dice = [(20, result) for result in original_d20] + [(6, result) for result in damage_dice]
    assert rolls == expected_dice
    assert wizard.spell_slots == {'1st': 2, '3rd': 1}
    if may_absorb:
        assert wizard.hp_current == 30 and (prompt or {}).get('type') == 'absorb_elements'
        assert (prompt['damage_before'], prompt['damage_after']) == (6, 3)
        assert sorted(option['spell_slot_level'] for option in prompt['options']) == [1, 3]
        child = f'/game/sessions/{session.id}/exploration-reaction'
        command = {'prompt_id': prompt['id'], 'character_id': wizard.id, 'reaction_type': 'absorb_elements',
            'spell_slot_level': 3}
        resolved = await native_request(client, f'{label}-choose-three', child, auth, command)
        assert resolved['exploration_reaction_prompt'] is None
        assert await native_request(client, f'{label}-choice-replay', child, auth, command) == resolved
        first = await native_request(client, f'{label}-terminal-root', '/game/action', auth, action)
        assert await native_request(client, f'{label}-terminal-root-replay', '/game/action', auth, action) == first
        await db_session.refresh(wizard)
        assert wizard.spell_slots == {'1st': 2, '3rd': 0}
    assert first['exploration_reaction_prompt'] is None
    assert first['player_choices'] == [next_choice]
    if damage_dice:
        damage, = [row for row in first['dice_display'] if row['kind'] == 'damage']
        assert damage['rolls'] == damage_dice and damage['total'] == expected_damage
    assert wizard.hp_current == 30 - expected_damage
    assert rolls == expected_dice
    dm.assert_awaited_once()
