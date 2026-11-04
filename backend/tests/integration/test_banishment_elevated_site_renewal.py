"""A valid elevated review can become stale through an ordinary player action."""
from copy import deepcopy
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.banishment_continuation_service import records
from services.world_banishment_return_service import journal
from tests.integration.test_banishment_height_occupancy import elevated
from tests.integration.test_banishment_site_review import view, body, review, return_target
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def test_reviewed_elevated_private_npc_can_be_renewed_after_actual_movement(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice):
    session, hero, _, headers = fighter_battle
    # The current trusted elevated scene is the initial fixture. All subsequent
    # review, movement, renewal and return writes go through production HTTP.
    key, target, identity = await elevated(db_session, fighter_battle)
    snapshot = await view(client, fighter_battle, identity)
    original_request = body(snapshot.json())
    accepted = await review(client, fighter_battle, original_request)
    assert accepted.status_code == 200, accepted.text
    await db_session.refresh(session)
    original = deepcopy(records(session)['casts'][key])
    assert original['arena']['valid'] and original['arena']['positions']['secret'] == {'x': 6, 'y': 5, 'z': 10}
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'narrative': 'The party moves within the mine.', 'action_type': 'movement',
        'needs_check': {'required': False}, 'state_delta': {'time_cost_minutes': 0}})})
    monkeypatch.setattr('services.langgraph_client.langgraph_client.call_dm_agent', dm)
    action = {'session_id': session.id, 'character_id': hero.id,
        'action_text': 'Walk across the mine.', 'idempotency_key': str(uuid4())}
    moved = await client.post('/game/action', headers=headers, json=action)
    assert moved.status_code == 200, moved.text
    await db_session.refresh(session)
    assert not records(session)['casts'][key]['arena']['valid']
    before = deepcopy(session.game_state)
    current = await view(client, fighter_battle, identity)
    assert current.status_code == 200, current.text
    assert 'Secret Sentinel' not in current.text
    request = body(current.json(), allow_private_ruling=True)
    assert (await review(client, fighter_battle, body(current.json()))).status_code == 422
    await db_session.refresh(session)
    assert session.game_state == before
    renewed = await review(client, fighter_battle, request)
    assert renewed.status_code == 200, renewed.text
    await db_session.refresh(session)
    history = journal(session)['private_site_ruling_history']['secret']
    assert len(history) == 1
    assert history[0]['previous_position_evidence']['position'] == {'x': 6, 'y': 5, 'z': 10}
    assert records(session)['casts'][key]['cast']['targets'][target]['origin'] == original['cast']['targets'][target]['origin']
    after = deepcopy(session.game_state)
    assert (await review(client, fighter_battle, request)).status_code == 200
    assert (await review(client, fighter_battle, original_request)).status_code == 200
    await db_session.refresh(session)
    assert session.game_state == after
    combat_server_dice(damage=[5])
    returned = await return_target(client, fighter_battle, identity)
    assert returned.status_code == 200 and returned.json()['status'] == 'completed', returned.text
