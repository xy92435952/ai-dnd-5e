"""A failed disarm retains its own check and ensuing save through both choices."""
import json
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.orm.attributes import flag_modified

from api.auth import create_token
from services.dnd_rules import calc_derived
from services.langgraph_client import langgraph_client
from tests.integration.test_mending_targets import scene
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize(('decision', 'half_on_save', 'before', 'after', 'wrong_actor'), [
    ('indomitable', True, 3, 1, False),
    ('decline', True, 6, 3, False),
    ('indomitable', False, 0, 0, False),
    ('indomitable', True, 3, 1, True),
], ids=['saved-half', 'kept-failure', 'saved-zero', 'changed-disarm-actor'])
async def test_disarm_save_keeps_one_authored_injury(
        client, db_session, sample_user, sample_session, sample_character, recorded_dice,
        monkeypatch, decision, half_on_save, before, after, wrong_actor):
    session, fighter = sample_session, sample_character
    fighter.char_class, fighter.subclass, fighter.level = 'Fighter', 'Eldritch Knight', 13
    fighter.ability_scores = {'str': 16, 'dex': 10, 'con': 14, 'int': 14, 'wis': 10, 'cha': 10}
    fighter.derived = {**calc_derived(fighter.char_class, fighter.level, fighter.ability_scores), 'hp_max': 30}
    fighter.hp_current = 30
    fighter.conditions, fighter.equipment = [], {}
    fighter.class_resources = {'indomitable_remaining': 1}
    fighter.known_spells, fighter.prepared_spells = ['Absorb Elements'], []
    fighter.spell_slots = {'1st': 2}
    scene(session, fighter, {fighter.id: {'x': 5, 'y': 5}})
    await db_session.commit()

    trap_id = str(uuid4())
    trap = {'id': trap_id, 'name': 'Furnace latch', 'save_ability': 'dex', 'save_dc': 15,
        'disarm_dc': 15, 'trigger_on_failed_disarm': True, 'half_on_save': half_on_save,
        'damage_dice': '1d6', 'damage_type': 'fire'}
    next_choice = {'text': 'Inspect the sprung latch', 'kind': 'explore'}
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'The jammed latch throws a burst of flame.',
        'needs_check': {'required': False}, 'state_delta': {'trap_disarms': [{
            'actor_id': fighter.id, 'target_id': fighter.id, 'trap': trap}]},
        'player_choices': [next_choice],
    })})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    choose, rolls = recorded_dice
    choose(d20=[1, 5, 20] if decision == 'indomitable' else [1, 5], damage=[6])
    initial_rolls = [(20, 1), (20, 5), (6, 6)]
    auth = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    action = {'session_id': session.id, 'character_id': fighter.id,
        'action_text': 'I disarm the jammed furnace latch.', 'idempotency_key': str(uuid4())}
    label = 'changed-actor' if wrong_actor else f'{decision}-{half_on_save}'
    initial = await request(client, f'{label}-action', '/game/action', auth, action)
    assert initial == await request(client, f'{label}-action-replay', '/game/action', auth, action)
    choice = initial['exploration_reaction_prompt']
    assert choice['type'] == 'indomitable' and choice['reactor_character_id'] == fighter.id
    check, = initial['dice_display']
    assert check['kind'] == 'ability_check' and check['raw'] == 1 and check['triggered']
    save = choice['save_result']
    assert save['d20'] == 5 and not save['success']
    await db_session.refresh(fighter)
    await db_session.refresh(session)
    assert (fighter.hp_current, fighter.spell_slots, rolls) == (30, {'1st': 2}, initial_rolls)
    saved_state = deepcopy(session.game_state)
    disarm = saved_state['trap_states'][trap_id]
    assert not disarm['disarmed'] and disarm['triggered'] and disarm['last_actor_id'] == fighter.id
    assert 'last_trigger' not in disarm
    endpoint = f'/game/sessions/{session.id}/exploration-reaction'
    save_command = {'prompt_id': choice['id'], 'character_id': fighter.id, 'reaction_type': decision}
    if wrong_actor:
        altered = deepcopy(saved_state)
        altered['trap_states'][trap_id]['last_actor_id'] = str(uuid4())
        session.game_state = altered
        flag_modified(session, 'game_state')
        await db_session.commit()
        await request(client, f'{label}-rejected', endpoint, auth, save_command, status=409)
        await db_session.refresh(fighter)
        await db_session.refresh(session)
        assert (fighter.hp_current, fighter.spell_slots, rolls) == (30, {'1st': 2}, initial_rolls)
        assert fighter.class_resources['indomitable_remaining'] == 1
        session.game_state = saved_state
        flag_modified(session, 'game_state')
        await db_session.commit()

    saved = await request(client, f'{label}-save-choice', endpoint, auth, save_command)
    assert saved == await request(client, f'{label}-save-choice-replay', endpoint, auth, save_command)
    absorb = saved['exploration_reaction_prompt']
    expected_rolls = initial_rolls + ([(20, 20)] if decision == 'indomitable' else [])
    await db_session.refresh(fighter)
    await db_session.refresh(session)
    capture(f'{label}-after-save', {'hp': fighter.hp_current, 'slots': fighter.spell_slots,
        'rolls': rolls, 'prompt': absorb, 'trap_state': session.game_state['trap_states'][trap_id]})
    assert (fighter.hp_current, fighter.spell_slots, rolls) == (30, {'1st': 2}, expected_rolls)
    assert fighter.class_resources['indomitable_remaining'] == int(decision == 'decline')

    if before:
        assert absorb['type'] == 'absorb_elements' and absorb['reactor_character_id'] == fighter.id
        assert (absorb['damage_before'], absorb['damage_after']) == (before, after)
        waiting = await request(client, f'{label}-absorb-root-replay', '/game/action', auth, action)
        assert waiting['exploration_reaction_prompt'] == absorb
        absorb_command = {'prompt_id': absorb['id'], 'character_id': fighter.id,
            'reaction_type': 'absorb_elements', 'spell_slot_level': 1}
        terminal = await request(client, f'{label}-absorb-choice', endpoint, auth, absorb_command)
        assert terminal == await request(client, f'{label}-absorb-choice-replay', endpoint, auth, absorb_command)
        root = await request(client, f'{label}-terminal-root', '/game/action', auth, action)
        assert root == await request(client, f'{label}-terminal-root-replay', '/game/action', auth, action)
        assert root['exploration_reaction_prompt'] is None and root['player_choices'] == [next_choice]
        checks = [row for row in root['dice_display'] if row['kind'] == 'ability_check']
        injuries = [row for row in root['dice_display'] if row['kind'] == 'damage']
        assert len(checks) == len(injuries) == 1
        assert (injuries[0]['rolls'], injuries[0]['total']) == ([6], after)
    else:
        assert absorb is None and saved['player_choices'] == [next_choice]
    await db_session.refresh(fighter)
    await db_session.refresh(session)
    trap_state = session.game_state['trap_states'][trap_id]
    assert trap_state['last_actor_id'] == fighter.id and not trap_state['disarmed'] and trap_state['triggered']
    assert trap_state['last_trigger']['damage'] == after
    assert (fighter.hp_current, fighter.spell_slots, rolls) == (
        30 - after, {'1st': 1 if before else 2}, expected_rolls)
    dm.assert_awaited_once()
