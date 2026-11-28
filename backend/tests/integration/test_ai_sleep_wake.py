"""Native AI combat turns for the 2014 contact Wake action."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from models import Character, GameLog
from sqlalchemy import select
from services.combat_turn_state_service import get_turn_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_sleep_equipment import sleep_targets  # noqa: F401
from tests.integration.test_slow_ai_spell_delay import post, turn


pytestmark = pytest.mark.integration


@pytest.mark.parametrize(('enemy_actor', 'fault'), [
    pytest.param(False, None, id='False'),
    pytest.param(True, None, id='True'),
    pytest.param(False, 'before_commit', id='ally-before-commit'),
    pytest.param(True, 'after_commit', id='enemy-after-commit'),
])
async def test_ai_turn_wakes_adjacent_friendly_sleeper_once(
        client, db_session, sleep_targets, combat_server_dice, monkeypatch, enemy_actor, fault):
    session, caster, combat, headers, body, ward = sleep_targets
    enemies = deepcopy(session.game_state['enemies'])
    enemies[1]['hp_current'] = 20
    enemies[1]['derived']['hp_max'] = 20
    if enemy_actor:
        waker_id = 'immune'
        sleeper_id, other_id = 'target', ward.id
    else:
        waker_id = str(uuid4())
        aide = Character(id=waker_id, session_id=session.id, name='Aide', race='Human', char_class='Fighter',
            level=3, is_player=False, hp_current=20, ability_scores=caster.ability_scores,
            derived={'hp_max': 20, 'ac': 12})
        db_session.add(aide)
        sleeper_id, other_id = ward.id, 'target'
    session.game_state = {**session.game_state, 'enemies': enemies,
        'companion_ids': [ward.id, *([] if enemy_actor else [waker_id])]}
    first, foe = combat.turn_order
    combat.turn_order = [first,
        {'character_id': waker_id, 'name': 'Waker', 'is_enemy': enemy_actor, 'is_player': False},
        {'character_id': ward.id, 'name': ward.name, 'is_player': False}, foe]
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, ward.id: {'x': 5, 'y': 6},
        'target': {'x': 6, 'y': 5}, waker_id: {'x': 6, 'y': 6}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    if not enemy_actor:
        await post(client, f'/game/sessions/{session.id}/characters/{waker_id}', headers, 'controller',
            {'kind': 'ai', 'policy': 'automatic'})
    combat_server_dice(damage=[3], d20=[8])
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    mock_model = SimpleNamespace(ainvoke=AsyncMock(return_value=SimpleNamespace(content='{"option_id":"c1"}')))
    monkeypatch.setattr('services.ai_combat_agent.get_llm', lambda **_: mock_model)
    spell = await post(client, url, headers, 'spell', {**body, 'spell_name': 'Sleep', 'aoe_center': '6_5'})
    assert spell['dice_detail']['pool_remaining'] == 5
    await db_session.refresh(combat)
    await post(client, url, headers, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
    await db_session.refresh(combat)
    scout = (await client.get(url, headers=headers)).json()
    assert 'unconscious' in scout['entities'][sleeper_id]['conditions']
    assert 'unconscious' in scout['entities'][other_id]['conditions']
    drops = deepcopy(scout['ground_items'])
    spy = dice_spy(monkeypatch)
    intent = turn(combat)
    if fault:
        from api.combat import ai_turn

        commit = ai_turn.commit_revisioned

        async def interrupted(*args, **kwargs):
            if fault == 'after_commit':
                await commit(*args, **kwargs)
            raise RuntimeError('injected AI wake commit interruption')

        with monkeypatch.context() as patch:
            patch.setattr(ai_turn, 'commit_revisioned', interrupted)
            with pytest.raises(RuntimeError, match='injected AI wake commit interruption'):
                await client.post(url+'/ai-turn', headers=headers, json=intent)
        for entity in (session, combat, ward):
            await db_session.refresh(entity)
        saved_view = (await client.get(url, headers=headers)).json()
        if fault == 'before_commit':
            assert not get_turn_state(combat, waker_id)['action_used']
            assert 'unconscious' in saved_view['entities'][sleeper_id]['conditions']
            assert combat.current_turn_index == 1
        else:
            assert get_turn_state(combat, waker_id)['action_used']
            assert saved_view['entities'][sleeper_id]['conditions'] == ['prone']
            assert combat.current_turn_index == 2
        assert saved_view['ground_items'] == drops
    result = await post(client, url, headers, 'ai-turn', intent)
    assert result['target_id'] == sleeper_id and result['target_state']['conditions'] == ['prone'], result
    assert result['damage'] == 0 and not result.get('attack_result')
    assert not spy.call_count
    assert await post(client, url, headers, 'ai-turn', intent) == result
    for entity in (session, combat, ward):
        await db_session.refresh(entity)
    assert get_turn_state(combat, waker_id)['action_used']
    assert combat.current_turn_index == 2
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['entities'][sleeper_id]['conditions'] == ['prone']
    assert 'unconscious' in snapshot['entities'][other_id]['conditions']
    assert snapshot['ground_items'] == drops
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    assert len([line for line in logs if '唤醒了' in line.content]) == 1


@pytest.mark.parametrize('invalid', ['opponent', 'wall', 'height', 'plane'])
async def test_invalid_ai_wake_does_not_awaken_or_spend_an_action(
        client, db_session, sleep_targets, monkeypatch, invalid):
    session, caster, combat, headers, _, ward = sleep_targets
    ward.conditions = ['unconscious', 'prone']
    ward.condition_durations = {'unconscious': 10, 'magical_sleep': {'source_id': 'target'}}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[1].update(hp_current=20, derived={'hp_max': 20, 'ac': 11})
    if invalid == 'plane':
        enemies[0]['class_resources'] = {'current_plane': 'ethereal'}
    enemies[0].update(conditions=['unconscious', 'prone'], condition_durations={
        'unconscious': 10, 'magical_sleep': {'source_id': caster.id}})
    session.game_state = {**session.game_state, 'enemies': enemies}
    player, foe = combat.turn_order
    combat.turn_order = [
        {'character_id': 'immune', 'name': 'Skeleton', 'is_enemy': True}, player, foe,
        {'character_id': ward.id, 'name': ward.name, 'is_player': False}]
    combat.entity_positions = {caster.id: {'x': 3, 'y': 5}, ward.id: {'x': 4, 'y': 5},
        'target': {'x': 5, 'y': 4, 'z': 6 if invalid == 'height' else 0}, 'immune': {'x': 5, 'y': 5}}
    combat.grid_data = {'5_4': 'wall'} if invalid == 'wall' else {}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'wake',
        'target_id': ward.id if invalid == 'opponent' else 'target', '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decision)
    original = turn(combat)
    result = await post(client, f'/game/combat/{session.id}', headers, 'ai-turn', original)
    assert result['damage'] == 0 and not result.get('attack_result'), result
    assert '唤醒' in result['narration'], result
    for entity in (session, combat, ward):
        await db_session.refresh(entity)
    assert not get_turn_state(combat, 'immune')['action_used']
    assert 'unconscious' in session.game_state['enemies'][0]['conditions'] and 'unconscious' in ward.conditions
    assert combat.current_turn_index == 1
