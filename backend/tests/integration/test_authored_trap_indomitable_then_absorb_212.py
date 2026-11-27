"""The same authored fire injury moves from Indomitable to Absorb Elements."""
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.auth import create_token
from services.dnd_rules import calc_derived
from services.langgraph_client import langgraph_client
from tests.integration.test_mending_targets import scene
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize(('case', 'decision', 'half', 'before', 'after'), [
    ('saved-half', 'indomitable', True, 3, 1),
    ('kept-failed', 'decline', True, 6, 3),
    ('saved-zero', 'indomitable', False, 0, 0),
])
async def test_real_trap_save_selection_precedes_absorb(
        client, db_session, sample_user, sample_session, sample_character, recorded_dice,
        monkeypatch, case, decision, half, before, after):
    session, hero = sample_session, sample_character
    hero.char_class, hero.subclass, hero.level = 'Fighter', 'Eldritch Knight', 13
    hero.ability_scores = {'str': 16, 'dex': 10, 'con': 14, 'int': 14, 'wis': 10, 'cha': 10}
    hero.derived = {**calc_derived(hero.char_class, hero.level, hero.ability_scores), 'hp_max': 30}
    hero.hp_current = 30
    hero.conditions, hero.equipment = [], {}
    hero.class_resources = {'indomitable_remaining': 1}
    hero.known_spells, hero.prepared_spells = ['Absorb Elements'], []
    hero.spell_slots = {'1st': 2}
    scene(session, hero, {hero.id: {'x': 5, 'y': 5}})
    await db_session.commit()

    trap_id = str(uuid4())
    trap = {'id': trap_id, 'name': 'Valve fire trap', 'save_ability': 'dex', 'save_dc': 15,
        'half_on_save': half, 'damage_dice': '1d6', 'damage_type': 'fire'}
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'The released valve creates a brief flare.',
        'needs_check': {'required': False}, 'state_delta': {'trap_triggers': [{
            'target_id': hero.id, 'trap': trap}]},
        'player_choices': [{'text': 'Inspect the valve', 'kind': 'explore'}],
    })})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    choose_dice, rolls = recorded_dice
    choose_dice(d20=[1, 20] if decision == 'indomitable' else [1], damage=[6])
    host = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    action = {'session_id': session.id, 'character_id': hero.id,
        'action_text': 'I unlatch the iron valve.', 'idempotency_key': str(uuid4())}
    first = await request(client, f'{case}-action', '/game/action', host, action)
    initial = first['exploration_reaction_prompt']
    assert initial['type'] == 'indomitable'
    assert (hero.hp_current, hero.spell_slots, rolls) == (30, {'1st': 2}, [(20, 1), (6, 6)])
    endpoint = f'/game/sessions/{session.id}/exploration-reaction'
    save = {'prompt_id': initial['id'], 'character_id': hero.id, 'reaction_type': decision}
    saved = await request(client, f'{case}-save', endpoint, host, save)
    await db_session.refresh(hero)
    await db_session.refresh(session)
    expected_rolls = [(20, 1), (6, 6)] + ([(20, 20)] if decision == 'indomitable' else [])
    assert rolls == expected_rolls
    assert hero.class_resources['indomitable_remaining'] == int(decision == 'decline')
    absorb = saved.get('exploration_reaction_prompt')
    capture(f'{case}-after-save-observed', {'hp': hero.hp_current, 'slots': hero.spell_slots,
        'rolls': rolls, 'prompt_type': (absorb or {}).get('type'), 'dice_display': saved['dice_display']})
    assert hero.hp_current == 30 and hero.spell_slots == {'1st': 2}
    assert saved == await request(client, f'{case}-save-replay', endpoint, host, save)
    if before:
        assert absorb and absorb['type'] == 'absorb_elements'
        assert (absorb['damage_before'], absorb['damage_after']) == (before, after)
        assert absorb['reactor_character_id'] == hero.id and absorb['id'] != initial['id']
        command = {'prompt_id': absorb['id'], 'character_id': hero.id,
            'reaction_type': 'absorb_elements', 'spell_slot_level': 1}
        done = await request(client, f'{case}-absorb', endpoint, host, command)
        assert done == await request(client, f'{case}-absorb-replay', endpoint, host, command)
        assert not done.get('exploration_reaction_prompt')
    else:
        assert not absorb
    await db_session.refresh(hero)
    await db_session.refresh(session)
    last = session.game_state['trap_states'][trap_id]['last_trigger']
    assert (last['damage'], last['damage_type']) == (after, 'fire')
    assert hero.hp_current == 30 - after
    assert hero.spell_slots == {'1st': 1 if before else 2}
    assert rolls == expected_rolls
    assert not session.game_state.get('pending_exploration_reaction')
    dm.assert_awaited_once()
