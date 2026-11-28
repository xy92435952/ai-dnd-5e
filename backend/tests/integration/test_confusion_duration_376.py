"""Confusion's minute is measured by the shared combat and world clock."""
from copy import deepcopy
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import CombatState, Module
from services.long_casting_clock_service import enter_combat_clock, world_tick
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_confusion_cast_375 import confusion_field  # noqa: F401

pytestmark = pytest.mark.integration


def target(session, identity='target'):
    return next(row for row in session.game_state['enemies'] if row['id'] == identity)


async def test_real_turns_clear_original_concentration_at_the_minute_boundary(
        client, db_session, confusion_field, combat_turn_intent, combat_server_dice, monkeypatch):
    from services import ai_combat_agent

    session, caster, combat, headers, body = confusion_field
    combat.turn_order = [combat.turn_order[0], combat.turn_order[1],
        next(row for row in combat.turn_order if row['character_id'] == 'outside')]
    combat.entity_positions = {key: value for key, value in combat.entity_positions.items()
        if key in {caster.id, 'target', 'outside'}}
    session.game_state = {**session.game_state,
        'enemies': [target(session), target(session, 'outside')]}
    enter_combat_clock(session, combat)
    await db_session.commit()
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', AsyncMock(return_value={
        'action_type': 'defend', 'action_name': 'Dodge', 'target_id': None}))
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(d20=[1], damage=[3])
    url = f'/game/combat/{session.id}'
    cast = await client.post(url + '/spell', headers=headers, json=body)
    assert cast.status_code == 200, cast.text

    async def advance(route):
        command = await combat_turn_intent(session.id)
        reply = await client.post(url + route, headers=headers, json=command)
        assert reply.status_code == 200, reply.text
        await db_session.refresh(session)
        return reply, command

    for tick in range(10):
        await advance('/end-turn')
        outcome, _ = await advance('/ai-turn')
        assert outcome.json()['confusion_end_save']['ended'] is False
        assert world_tick(session) == tick
        assert target(session)['condition_durations']['confused']['duration_rounds'] == 10 - tick
        await advance('/ai-turn')
        assert world_tick(session) == tick + 1
        if tick < 9:
            assert target(session)['condition_durations']['confused']['duration_rounds'] == 9 - tick
    await db_session.refresh(caster)
    assert 'confused' not in target(session).get('conditions', [])
    assert caster.concentration is None and caster.spell_slots == {'4th': 1, '5th': 1}
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200 and '_concentration_instance' not in snapshot.text
    assert world_tick(session) == 10


@pytest.mark.parametrize('all_saved', [False, True])
async def test_confusion_duration_survives_early_exit_and_expires_after_world_time(
        client, db_session, confusion_field, combat_server_dice, monkeypatch, all_saved):
    from schemas.gameplay import WorldEntity
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    from services.langgraph_client import langgraph_client
    from services.location_graph_service import build_location_graph_from_module

    session, caster, combat, headers, body = confusion_field
    module = await db_session.get(Module, session.module_id)
    module.parsed_content = {'setting': 'Confusion courtyard', 'scenes': [
        {'id': 'courtyard', 'title': 'Courtyard', 'description': 'A familiar courtyard.'}],
        'monsters': [{'id': 'court-guard', 'name': 'Target', 'hp': 100, 'ac': 10,
            'ability_scores': {'str': 10, 'dex': 10, 'con': 10, 'int': 10, 'wis': 10, 'cha': 10}}]}
    session.current_scene = 'Courtyard'
    enemies = [deepcopy(target(session))]
    enemies[0]['source_monster_id'] = 'court-guard'
    session.game_state = {**session.game_state, 'enemies': enemies, 'current_plane': 'material',
        'location_graph': build_location_graph_from_module(module.parsed_content)}
    state = read_gameplay_state(session)
    state.world.entities['court-guard'] = WorldEntity(id='court-guard', name='Target',
        kind='npc', state={'hp_current': 100})
    write_gameplay_state(session, state)
    combat.turn_order = combat.turn_order[:2]
    combat.entity_positions = {caster.id: {'x': 7, 'y': 1}, 'target': {'x': 7, 'y': 5}}
    enter_combat_clock(session, combat)
    await db_session.commit()
    combat_server_dice(d20=[20 if all_saved else 1])
    url = f'/game/combat/{session.id}'
    cast = await client.post(url + '/spell', headers=headers, json=body)
    assert cast.status_code == 200, cast.text
    close = await client.post(url + '/end', headers=headers, json={
        'combat_id': combat.id, 'request_id': str(uuid4())})
    assert close.status_code == 200 and close.json()['combat_over'], close.text
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert caster.concentration == '混乱术' and world_tick(session) == 1
    if not all_saved:
        assert target(session)['condition_durations']['confused']['duration_rounds'] == 9

    async def action(*, combat_trigger=False, minutes=0):
        delta = {'time_cost_minutes': minutes}
        if combat_trigger:
            delta.update(combat_trigger=True, initial_enemies=[{'monster_id': 'court-guard'}])
        dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
            'action_type': 'exploration', 'narrative': 'A moment in the courtyard.',
            'player_choices': [], 'companion_reactions': '', 'needs_check': {'required': False},
            'state_delta': delta})})
        monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
        command = {'session_id': session.id, 'character_id': caster.id,
            'action_text': 'Watch the courtyard.', 'idempotency_key': str(uuid4())}
        result = await client.post('/game/action', headers=headers, json=command)
        assert result.status_code == 200, result.text
        await db_session.refresh(session)
        await db_session.refresh(caster)
        return command, result

    _, entered = await action(combat_trigger=True)
    assert entered.json()['combat_triggered']
    reentered = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    assert reentered.id != combat.id and world_tick(session) == 1
    if not all_saved:
        assert target(session)['condition_durations']['confused']['duration_rounds'] == 9
    again = await client.post(url + '/end', headers=headers, json={
        'combat_id': reentered.id, 'request_id': str(uuid4())})
    assert again.status_code == 200 and again.json()['combat_over'], again.text
    await db_session.refresh(session)
    assert world_tick(session) == 1

    command, elapsed = await action(minutes=1)
    assert world_tick(session) == 11
    assert caster.concentration is None
    assert not any('confused' in row.get('conditions', []) for row in session.game_state['enemies'])
    assert caster.spell_slots == {'4th': 1, '5th': 1}
    retry = await client.post('/game/action', headers=headers, json=command)
    assert retry.status_code == 200 and retry.json() == elapsed.json()
    await db_session.refresh(session)
    assert world_tick(session) == 11


async def test_overlapping_confusion_sources_age_independently_and_restore_weaker_dc(
        client, db_session, confusion_field, combat_turn_intent, combat_server_dice, monkeypatch):
    from services import ai_combat_agent

    session, caster, combat, headers, body = confusion_field
    other = deepcopy(target(session, 'outside'))
    other.update(level=9, known_spells=['Confusion'], spell_slots={'4th': 1},
        equipment={'gear': ['Component Pouch']},
        derived={'hp_max': 100, 'ac': 10, 'spell_save_dc': 9, 'spell_ability': 'int'})
    session.game_state = {**session.game_state, 'enemies': [target(session), other]}
    combat.turn_order = [combat.turn_order[0],
        next(row for row in combat.turn_order if row['character_id'] == 'outside'), combat.turn_order[1]]
    combat.entity_positions = {caster.id: {'x': 7, 'y': 1}, 'target': {'x': 7, 'y': 5},
        'outside': {'x': 7, 'y': 9}}
    enter_combat_clock(session, combat)
    await db_session.commit()
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', AsyncMock(return_value={
        'action_type': 'defend', 'action_name': 'Dodge', 'target_id': None}))
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(d20=[1], damage=[3])
    url = f'/game/combat/{session.id}'
    cast = await client.post(url + '/spell', headers=headers, json=body)
    assert cast.status_code == 200, cast.text
    strong_dc = cast.json()['target_results'][0]['save']['dc']
    assert strong_dc > 9

    async def advance(route):
        result = await client.post(url + route, headers=headers, json=await combat_turn_intent(session.id))
        assert result.status_code == 200, result.text
        await db_session.refresh(session)
        return result.json()

    await advance('/end-turn')
    await advance('/ai-turn')
    await advance('/ai-turn')
    assert world_tick(session) == 1
    await advance('/end-turn')
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': 'Confusion',
        'target_id': caster.id, 'aoe_center': '7_5', 'spell_level': 4, '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    second = await advance('/ai-turn')
    assert [(row['target_id'], row['save']['dc']) for row in second['target_results']] == [('target', 9)], second
    assert target(session)['condition_durations']['confused']['save_dc'] == strong_dc

    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', AsyncMock(return_value={
        'action_type': 'defend', 'action_name': 'Dodge', 'target_id': None}))
    from tests.integration.test_burning_hands_147_acceptance import dice_spy
    rolls = dice_spy(monkeypatch)
    for tick in range(1, 10):
        if tick > 1:
            await advance('/end-turn')
            await advance('/ai-turn')
        calls_before = rolls.call_count
        result = await advance('/ai-turn')
        assert result['confusion_end_save']['save']['dc'] == strong_dc
        assert [call.args for call in rolls.call_args_list[calls_before:]].count((1, 20)) == 1
        assert world_tick(session) == tick + 1
    await db_session.refresh(caster)
    remaining = target(session)['condition_durations']['confused']
    assert caster.concentration is None
    assert remaining['source_id'] == 'outside' and remaining['save_dc'] == 9 and remaining['duration_rounds'] == 1

    await advance('/end-turn')
    await advance('/ai-turn')
    last = await advance('/ai-turn')
    assert last['confusion_end_save']['save']['dc'] == 9
    assert world_tick(session) == 11 and target(session, 'outside')['concentration'] is None
    assert 'confused' not in target(session).get('conditions', [])


async def test_npc_cast_with_no_affected_targets_expires_after_roster_replacement(
        client, db_session, confusion_field, combat_turn_intent, combat_server_dice, monkeypatch):
    from services import ai_combat_agent
    from services.langgraph_client import langgraph_client
    from services.stoneskin_presence_service import LEDGER
    from tests.integration.test_stoneskin_presence import next_encounter

    session, hero, combat, headers, _ = confusion_field
    npc = deepcopy(target(session))
    npc.update(level=9, known_spells=['Confusion'], spell_slots={'4th': 1},
        equipment={'gear': ['Component Pouch']},
        derived={'hp_max': 100, 'ac': 10, 'spell_save_dc': 15, 'spell_ability': 'int'})
    session.game_state = {**session.game_state, 'enemies': [npc]}
    combat.turn_order = combat.turn_order[:2]
    combat.current_turn_index = 1
    combat.entity_positions = {hero.id: {'x': 7, 'y': 1}, 'target': {'x': 7, 'y': 5}}
    enter_combat_clock(session, combat)
    await db_session.commit()
    combat_server_dice(d20=[20])
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', AsyncMock(return_value={
        'action_type': 'spell', 'action_name': 'Confusion', 'target_id': hero.id,
        'spell_level': 4, '_planned': True}))
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    url = f'/game/combat/{session.id}'
    cast = await client.post(url + '/ai-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert cast.status_code == 200, cast.text
    row, = cast.json()['target_results']
    assert row['target_id'] == hero.id and row['save']['success']
    await db_session.refresh(session)
    assert target(session)['concentration'] in {'Confusion', '混乱术'}

    async def close(encounter):
        ended = await client.post(url + '/end', headers=headers, json={
            'combat_id': encounter.id, 'request_id': str(uuid4())})
        assert ended.status_code == 200 and ended.json()['combat_over'], ended.text
        await db_session.refresh(session)
        assert world_tick(session) == 1

    await close(combat)
    encounter = await next_encounter(db_session, session)
    assert session.game_state[LEDGER]['target']['actor']['concentration']
    assert 'target' not in encounter.entity_positions
    await close(encounter)
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'The minute passes.',
        'player_choices': [], 'companion_reactions': '', 'needs_check': {'required': False},
        'state_delta': {'time_cost_minutes': 1}})})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    elapsed = await client.post('/game/action', headers=headers, json={
        'session_id': session.id, 'character_id': hero.id,
        'action_text': 'Let the minute pass.', 'idempotency_key': str(uuid4())})
    assert elapsed.status_code == 200, elapsed.text
    await db_session.refresh(session)
    assert world_tick(session) == 11 and 'target' not in session.game_state.get(LEDGER, {})
