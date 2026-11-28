"""Confusion's compulsory direction obeys the normal grid and movement budget."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state
from tests.integration.test_banishment_return_order import confusion, logs
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(('mode', 'destination', 'cost'), [
    ('wall', {'x': 7, 'y': 5}, 1),
    ('corner', {'x': 6, 'y': 5}, 0),
    ('bounds', {'x': 7, 'y': 5}, 1),
    ('difficult', {'x': 8, 'y': 5}, 3),
    ('prone', {'x': 7, 'y': 5}, 2),
    ('elevation', {'x': 9, 'y': 5, 'z': 25}, 3),
    ('occupied', {'x': 7, 'y': 5}, 1),
])
async def test_confusion_direction_uses_ground_rules(client, db_session, fighter_battle,
        combat_turn_intent, recorded_dice, mode, destination, cost):
    session, hero, combat, headers = fighter_battle
    actor = {**session.game_state['enemies'][0], 'conditions': ['confused'], 'speed': 15,
        'condition_durations': confusion(1, direction_index=1 if mode == 'corner' else 2)}
    if mode == 'prone':
        actor['conditions'].append('prone')
    origin = {'x': 6, 'y': 5, **({'z': 25} if mode == 'elevation' else {})}
    combat.entity_positions = {actor['id']: origin, hero.id: {'x': 8 if mode == 'occupied' else 1, 'y': 5}}
    combat.grid_data = {
        'wall': {'8_5': 'wall'}, 'corner': {'7_5': 'wall'}, 'bounds': {'width': 8, 'height': 12},
        'difficult': {'7_5': 'difficult_terrain'},
    }.get(mode, {})
    session.game_state = {**session.game_state, 'enemies': [actor]}
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[], damage=[])
    url = f'/game/combat/{session.id}/end-turn'
    body = await combat_turn_intent(session.id)
    reply = await client.post(url, headers=headers, json=body)
    assert reply.status_code == 200, reply.text
    result = reply.json()
    move = result['confusion_turn']['movement']
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert move['from'] == origin and move['to'] == combat.entity_positions[actor['id']] == destination
    assert move['direction_index'] == (1 if mode == 'corner' else 2)
    assert move['steps'] == abs(origin['x'] - destination['x'])
    assert move['movement_cost'] == cost and move['applied'] is bool(cost)
    state = get_turn_state(combat, actor['id'])
    assert state['action_used'] and state['bonus_action_used'] and state['movement_used'] == state['movement_max']
    assert not rolls
    if mode == 'prone':
        assert 'prone' in session.game_state['enemies'][0]['conditions']
    assert (await client.post(url, headers=headers, json=body)).json() == result
    assert not rolls
    assert sum('confusion' in (log.dice_result or {}) for log in await logs(db_session, session)) == 1


@pytest.mark.parametrize('mode', ['spent', 'immobilized', 'sentinel'])
async def test_legacy_ai_confusion_respects_actual_remaining_speed(client, db_session, fighter_battle,
        recorded_dice, mode):
    session, hero, combat, headers = fighter_battle
    actor = {**session.game_state['enemies'][0], 'conditions': ['confused'], 'speed': 20,
        'condition_durations': confusion(1, end_save_d20=16)}
    if mode == 'immobilized':
        actor['conditions'].append('restrained')
    combat.turn_order = [combat.turn_order[1], combat.turn_order[0]]
    combat.entity_positions = {actor['id']: {'x': 6, 'y': 5}, hero.id: {'x': 1, 'y': 5}}
    state = {**get_turn_state(combat, actor['id']), 'movement_max': 4,
        'base_movement_max': 4, 'movement_used': 2}
    if mode == 'sentinel':
        state['sentinel_stop_turn_token'] = turn_token(combat)
    save_turn_state(combat, actor['id'], state)
    session.game_state = {**session.game_state, 'enemies': [actor]}
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[], damage=[])
    url = f'/game/combat/{session.id}/ai-turn'
    command = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    response = await client.post(url, headers=headers, json=command)
    assert response.status_code == 200, response.text
    await db_session.refresh(combat)
    movement = response.json()['confusion_turn']['movement']
    applied = 2 if mode == 'spent' else 0
    assert combat.entity_positions[actor['id']] == {'x': 6 + applied, 'y': 5}
    assert movement['movement_cost'] == applied
    assert (await client.post(url, headers=headers, json=command)).status_code == 409
    assert not rolls


async def test_character_confusion_rolls_direction_once_after_ai_turn(client, db_session, fighter_battle,
        recorded_dice, monkeypatch):
    from services import combat_confusion_service

    session, actor, combat, headers = fighter_battle
    actor.conditions = ['confused']
    actor.condition_durations = {'confused': {'remaining': 5, 'next_roll': 1}}
    combat.turn_order = [combat.turn_order[1], combat.turn_order[0]]
    combat.entity_positions = {actor.id: {'x': 6, 'y': 5, 'z': 10}, 'target': {'x': 1, 'y': 5}}
    combat.grid_data = {'6_3': 'wall'}
    await db_session.commit()

    choose = Mock(return_value=0)
    monkeypatch.setattr(combat_confusion_service, 'random', SimpleNamespace(randrange=choose))
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision',
        AsyncMock(return_value={'action_type': 'end_turn', '_planned': True}))
    queue, rolls = recorded_dice
    queue(d20=[], damage=[])
    url = f'/game/combat/{session.id}/ai-turn'
    command = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    opened = await client.post(url, headers=headers, json=command)
    assert opened.status_code == 200, opened.text
    moved = opened.json()['confusion_turn']['movement']
    assert moved['direction_label'] == 'north' and moved['movement_cost'] == 1
    await db_session.refresh(combat)
    assert moved['to'] == combat.entity_positions[actor.id] == {'x': 6, 'y': 4, 'z': 10}
    assert (await client.post(url, headers=headers, json=command)).status_code == 409
    choose.assert_called_once_with(8)
    assert not rolls
