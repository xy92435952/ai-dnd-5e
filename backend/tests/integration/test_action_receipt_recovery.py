import asyncio
import copy
import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.orm.attributes import flag_modified

from api.auth import create_token

pytestmark = pytest.mark.integration


async def test_companion_reply_survives_reload_and_action_replay_without_duplication(
    client, sample_session, sample_user, monkeypatch,
):
    from services.langgraph_client import langgraph_client
    reply = '[艾拉]: 先观察公告板，由你决定。'
    model = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': '她低声回应。',
        'companion_reactions': reply, 'state_delta': {},
        'needs_check': {'required': False}, 'player_choices': [],
    })})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', model)
    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    body = {'session_id': sample_session.id, 'action_text': '我问艾拉有什么建议',
            'idempotency_key': 'companion-once'}
    for _ in range(2):
        response = await client.post('/game/action', headers=headers, json=body)
        assert response.status_code == 200, response.text
        assert response.json()['companion_reactions'] == reply
    restored = await client.get(f'/game/sessions/{sample_session.id}', headers=headers)
    assert restored.status_code == 200, restored.text
    assert [row['content'] for row in restored.json()['logs'] if row['role'] == 'companion'] == [reply]
    assert model.await_count == 1


@pytest.mark.parametrize("stored,expected", [
    (None, "not_found"),
    ({"status": "completed", "response": {"narrative": "secret"}}, "completed"),
    ({"status": "completed_tombstone"}, "completed"),
    ({"status": "pending", "created_at": None}, "pending"),
    ({"status": "pending", "created_at": "2000-01-01T00:00:00Z"}, "unknown"),
])
async def test_receipt_status_is_private_read_only_and_never_replays(
    client, db_session, sample_session, sample_user, stored, expected,
):
    headers = {"Authorization": f"Bearer {create_token(sample_user.id, sample_user.username)}"}
    record = {**stored, "user_id": sample_user.id} if stored else None
    if record and record.get('created_at') is None and record['status'] == 'pending':
        # Collection can precede execution by longer than the pending-receipt TTL.
        record['created_at'] = datetime.now(timezone.utc).isoformat()
    sample_session.game_state = {**sample_session.game_state,
                                 "action_idempotency": {"original": record} if record else {}}
    flag_modified(sample_session, "game_state")
    await db_session.commit()
    before = copy.deepcopy(sample_session.game_state)
    revision = sample_session.session_revision
    response = await client.get(f"/game/sessions/{sample_session.id}/action-receipt",
                                params={"key": "original"}, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json() == {"status": expected}
    await db_session.refresh(sample_session)
    assert sample_session.game_state == before
    assert sample_session.session_revision == revision


async def test_receipt_does_not_expose_another_players_action(client, db_session, sample_session, sample_user):
    sample_session.game_state = {**sample_session.game_state, "action_idempotency": {
        "private": {"user_id": "another-member", "status": "completed", "response": {"narrative": "secret"}},
    }}
    flag_modified(sample_session, "game_state")
    await db_session.commit()
    url = f"/game/sessions/{sample_session.id}/action-receipt"
    assert (await client.get(url, params={"key": "private"})).status_code == 401
    headers = {"Authorization": f"Bearer {create_token(sample_user.id, sample_user.username)}"}
    response = await client.get(url, params={"key": "private"}, headers=headers)
    assert response.status_code == 403
    assert "secret" not in response.text


async def test_actual_action_receipt_survives_later_session_changes(client, sample_session, sample_user, db_session):
    headers = {"Authorization": f"Bearer {create_token(sample_user.id, sample_user.username)}"}
    body = {"session_id": sample_session.id, "action_text": "Look around", "idempotency_key": "once"}
    response = await client.post("/game/action", headers=headers, json=body)
    assert response.status_code == 200, response.text
    await db_session.refresh(sample_session)
    sample_session.current_scene = "A later scene"
    await db_session.commit()
    receipt = await client.get(f"/game/sessions/{sample_session.id}/action-receipt",
                               params={"key": "once"}, headers=headers)
    assert receipt.json() == {"status": "completed"}
    current = await client.get(f"/game/sessions/{sample_session.id}", headers=headers)
    assert current.json()["current_scene"] == "A later scene"


async def test_expired_receipt_waits_for_an_active_writer_before_reporting_unknown(
    client, sample_session, sample_user, db_session,
):
    from services.gameplay_lock import gameplay_session_lock
    sample_session.game_state = {**sample_session.game_state, "action_idempotency": {
        "slow": {"user_id": sample_user.id, "status": "pending", "created_at": "2000-01-01T00:00:00Z"},
    }}
    flag_modified(sample_session, "game_state")
    await db_session.commit()
    headers = {"Authorization": f"Bearer {create_token(sample_user.id, sample_user.username)}"}
    async with gameplay_session_lock(sample_session.id):
        task = asyncio.create_task(client.get(f"/game/sessions/{sample_session.id}/action-receipt",
                                              params={"key": "slow"}, headers=headers))
        await asyncio.sleep(0.05)
        assert not task.done()
        sample_session.game_state = {**sample_session.game_state, "action_idempotency": {
            "slow": {"user_id": sample_user.id, "status": "completed"},
        }}
        flag_modified(sample_session, "game_state")
        await db_session.commit()
    response = await asyncio.wait_for(task, timeout=2)
    assert response.json() == {"status": "completed"}
