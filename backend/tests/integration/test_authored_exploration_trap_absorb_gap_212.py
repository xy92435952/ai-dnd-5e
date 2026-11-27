"""An eligible Wizard can respond before authored exploration fire damage."""
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.auth import create_token
from services.combat_action_rules_service import can_take_reaction
from services.combat_reaction_component_service import reaction_component_error
from services.combat_reaction_service import character_knows_absorb_elements
from services.dnd_rules import calc_derived
from services.langgraph_client import langgraph_client
from tests.integration.test_mending_targets import scene
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('case', ('prepared-fire', 'exhausted-fire', 'prepared-piercing', 'saved-fire'))
async def test_trusted_exploration_trap_preserves_original_elemental_injury(
        client, db_session, sample_user, sample_session, sample_character,
        recorded_dice, monkeypatch, case):
    session, wizard = sample_session, sample_character
    element = 'piercing' if case == 'prepared-piercing' else 'fire'
    slots = {'1st': 0, '3rd': 0} if case == 'exhausted-fire' else {'1st': 2, '3rd': 1}
    save_roll = 20 if case == 'saved-fire' else 1
    wizard.char_class, wizard.subclass, wizard.level = 'Wizard', None, 5
    wizard.ability_scores = {'str': 10, 'dex': 10, 'con': 14, 'int': 16, 'wis': 10, 'cha': 10}
    wizard.derived = {**calc_derived('Wizard', 5, wizard.ability_scores), 'hp_max': 30}
    wizard.hp_current = 30
    wizard.equipment, wizard.class_resources, wizard.conditions = {}, {}, []
    wizard.known_spells = wizard.prepared_spells = ['Absorb Elements']
    wizard.spell_slots = slots
    scene(session, wizard, {wizard.id: {'x': 5, 'y': 5}})
    await db_session.commit()
    assert not session.combat_active and can_take_reaction(wizard)
    assert character_knows_absorb_elements(wizard)
    assert not reaction_component_error(wizard, 'absorb_elements')

    trap_id = str(uuid4())
    trap = {'id': trap_id, 'name': 'Furnace valve trap', 'save_ability': 'dex', 'save_dc': 15,
        'half_on_save': False, 'damage_dice': '1d6', 'damage_type': element}
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'Turning the stuck furnace valve triggers a trap.',
        'needs_check': {'required': False}, 'state_delta': {'trap_triggers': [{
            'target_id': wizard.id, 'trap': trap}]},
        'player_choices': [{'text': 'Inspect the sprung valve', 'kind': 'explore'}],
    })})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    choose_dice, rolls = recorded_dice
    choose_dice(d20=[save_roll], damage=[6])
    host = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    action = {'session_id': session.id, 'character_id': wizard.id,
        'action_text': 'I carefully turn the closed furnace valve.', 'idempotency_key': str(uuid4())}
    first = await request(client, f'{case}-action', '/game/action', host, action)
    replay = await request(client, f'{case}-action-replay', '/game/action', host, action)
    assert first == replay
    await db_session.refresh(wizard)
    await db_session.refresh(session)
    stored = session.game_state.get('trap_states', {}).get(trap_id, {})
    prompt = first.get('exploration_reaction_prompt')
    observed = {'hp': wizard.hp_current, 'slot_counts': wizard.spell_slots, 'dice': rolls,
        'trap': stored, 'choice': (prompt or {}).get('type'), 'body_received': first['type']}
    capture(f'{case}-observed', observed)
    dm.assert_awaited_once()
    assert rolls == [(20, save_roll), (6, 6)] and wizard.spell_slots == slots
    assert not session.combat_active
    if case == 'prepared-fire':
        assert prompt and prompt['type'] == 'absorb_elements', observed
        assert wizard.hp_current == 30
        assert prompt['reactor_character_id'] == wizard.id
        assert sorted(option['spell_slot_level'] for option in prompt['options']
            if option['type'] == 'absorb_elements') == [1, 3]
    else:
        assert not prompt
        expected = 0 if save_roll == 20 else 6
        assert stored['last_trigger']['damage'] == expected
        assert stored['last_trigger']['damage_type'] == element
        assert wizard.hp_current == 30 - expected
