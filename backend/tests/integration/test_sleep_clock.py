from copy import deepcopy
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.exploration_interval_service import advance_exploration_interval
from services.long_casting_clock_service import enter_combat_clock, world_tick
from tests.integration.test_sleep_equipment import sleep_targets, spell_battle  # noqa: F401
from tests.integration.test_slow_ai_spell_delay import post, turn

pytestmark = pytest.mark.integration


async def test_cast_sleep_counts_battle_and_exploration_time_once(
        client, db_session, sleep_targets, combat_server_dice, monkeypatch):
    session, caster, combat, headers, body, ward = sleep_targets
    url = f'/game/combat/{session.id}'
    enter_combat_clock(session, combat)
    await db_session.commit()
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', AsyncMock(return_value={
        'action_type': 'end_turn', '_planned': True}))
    combat_server_dice(d20=[20], damage=[2])
    cast_request = {**body, 'spell_name': 'Sleep', 'aoe_center': '6_5'}
    cast = await post(client, url, headers, 'spell', cast_request)
    assert cast['dice_detail']['sleep_pool'] == 10

    async def assert_sleep(tick, rounds):
        for entity in (session, combat, ward):
            await db_session.refresh(entity)
        assert world_tick(session) == tick
        npc = session.game_state['enemies'][0]
        for conditions, durations in ((npc['conditions'], npc['condition_durations']),
                                      (ward.conditions, ward.condition_durations)):
            assert ('unconscious' in conditions) == bool(rounds)
            assert 'prone' in conditions
            assert durations.get('unconscious') == rounds
            assert ('magical_sleep' in durations) == bool(rounds)

    await assert_sleep(0, 10)
    boundary = {**turn(combat), 'request_id': str(uuid4())}
    first_turn = await post(client, url, headers, 'end-turn', boundary)
    assert await post(client, url, headers, 'end-turn', boundary) == first_turn
    await db_session.refresh(combat)
    if world_tick(session) == 0:
        await post(client, url, headers, 'ai-turn', turn(combat))
    await assert_sleep(1, 9)
    end = {'combat_id': combat.id, 'request_id': str(uuid4())}
    closed = await post(client, url, headers, 'end', end)
    assert await post(client, url, headers, 'end', end) == closed
    await db_session.refresh(session)
    await db_session.refresh(ward)
    assert world_tick(session) == 1
    assert ward.condition_durations['unconscious'] == session.game_state['enemies'][0]['condition_durations']['unconscious'] == 9
    for index in range(1, 10):
        timing = await advance_exploration_interval(db_session, session, f'test-sleep-{index}')
        assert timing['world_tick'] == index + 1
        await db_session.commit()
        await db_session.refresh(ward)
        npc = session.game_state['enemies'][0]
        for conditions, durations in ((npc['conditions'], npc['condition_durations']),
                                      (ward.conditions, ward.condition_durations)):
            assert 'prone' in conditions
            assert durations.get('unconscious') == (9 - index or None)
            assert ('unconscious' in conditions) == (index < 9)
            assert ('magical_sleep' in durations) == (index < 9)
    assert (await client.post(url+'/spell', headers=headers, json=cast_request)).json() == cast
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st': 2}
    assert len(session.game_state['ground_items']) == 2


@pytest.mark.parametrize('legacy_name', ['Sleep', '睡眠术', None])
async def test_saved_remaining_sleep_ages_at_world_time_without_waking_zero_hp(
        client, db_session, sleep_targets, monkeypatch, legacy_name):
    session, caster, combat, headers, _, ward = sleep_targets
    url = f'/game/combat/{session.id}'
    await post(client, url, headers, 'end', {'combat_id': combat.id, 'request_id': str(uuid4())})
    await db_session.refresh(session)
    meta = {'source_id': str(caster.id), 'spell_level': 1}
    if legacy_name:
        meta['spell_name'] = legacy_name
    npc = deepcopy(session.game_state['enemies'][0])
    npc.update(conditions=['unconscious','prone'], condition_durations={'unconscious': 1, 'magical_sleep': dict(meta)})
    ward.hp_current, ward.conditions = 0, ['unconscious','prone']
    ward.condition_durations = {'unconscious': 1, 'magical_sleep': dict(meta)}
    session.game_state = {**session.game_state, 'enemies': [npc, *session.game_state['enemies'][1:]]}
    await db_session.commit()

    from services.langgraph_client import langgraph_client
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', AsyncMock(return_value={
        'success': True, 'result': json.dumps({'action_type': 'narrative',
            'narrative': 'A minute passes.', 'needs_check': {'required': False},
            'state_delta': {'time_cost_minutes': 1}})}))
    wait = {'session_id': session.id, 'character_id': caster.id,
        'action_text': 'Wait for one minute.', 'idempotency_key': str(uuid4())}
    advanced = await client.post('/game/action', headers=headers, json=wait)
    assert advanced.status_code == 200, advanced.text
    await db_session.refresh(session)
    await db_session.refresh(ward)
    assert world_tick(session) == 10
    npc = session.game_state['enemies'][0]
    assert npc['conditions'] == ['prone'] and not npc['condition_durations']
    assert ward.conditions == ['unconscious','prone'] and not ward.condition_durations and ward.hp_current == 0
    assert (await client.post('/game/action', headers=headers, json=wait)).json() == advanced.json()
    await db_session.refresh(session)
    assert world_tick(session) == 10



def test_sleep_legacy_turn_bookmark_prevents_second_tick_and_wake_clears_it():
    from services.combat_condition_duration_service import tick_enemy_conditions
    from services.combat_core_spell_service import wake_magical_sleep
    from services.condition_time_service import advance_ordinary_condition_time

    target = {'id': 'old-sleeper', 'hp_current': 5, 'conditions': ['unconscious', 'prone'],
        'condition_durations': {'unconscious': 2, 'magical_sleep': {'source_id': 'mage'}}}
    tick_enemy_conditions(target, period='combat:old:1')
    assert target['condition_durations']['unconscious'] == 1
    assert not advance_ordinary_condition_time(target, elapsed_rounds=1, period='combat:old:1', combat_boundary=True)
    assert target['condition_durations']['unconscious'] == 1
    assert wake_magical_sleep(target)
    assert target['conditions'] == ['prone'] and not target['condition_durations']
    assert not (target.get('class_resources') or {}).get('_condition_time_bookmarks')


def test_sleep_wake_preserves_a_separate_unconscious_source():
    from services.combat_concentration_effect_service import track_concentration_condition
    from services.combat_core_spell_service import wake_magical_sleep

    target = {'id': 'sleeper', 'hp_current': 5, 'conditions': ['unconscious', 'prone'],
        'condition_durations': {'unconscious': 5, 'magical_sleep': {'source_id': 'mage'}}}
    track_concentration_condition(target, 'unconscious', caster_id='other', spell_name='Other source',
        condition_preexisting=True, previous_duration=5, had_previous_duration=True,
        source_type='spell', duration_value=8)
    assert wake_magical_sleep(target) and target['conditions'] == ['unconscious', 'prone']
    assert target['condition_durations'] == {'unconscious': 8}
    from services.condition_time_service import advance_ordinary_condition_time
    assert advance_ordinary_condition_time(target, elapsed_rounds=8) == ['unconscious']
    assert target['conditions'] == ['prone'] and not target['condition_durations']
