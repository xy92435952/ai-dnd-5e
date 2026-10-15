import json

import pytest
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from api.auth import create_token
from models import GameLog
from services.adjudication_service import register_pending_check, check_prompt
from services.context_builder_memory import build_campaign_memory
from services.context_builder_snapshots import build_game_state_payload
from services.gameplay_domain import read_gameplay_state
from services.graphs.dm_agent_nodes import parse_validate
from services.graphs.dm_agent_runtime import wrap_final_state
from services.state_applicator import StateApplicator

pytestmark = pytest.mark.integration


async def test_consequences_and_fulfilled_commitments_survive_db_reload(db_session, sample_session):
    sample_session.campaign_state = {
        "quest_log": [{"quest": "救援", "status": "blocked", "branch": "侧道", "outcome": "入口堵塞"}],
        "npc_registry": {"老林": {"relationship": "友好", "promises": ["带你走侧道", "修理提灯"]}},
    }
    flag_modified(sample_session, "campaign_state")
    await StateApplicator(db_session).apply(sample_session, json.dumps({
        "narrative": "老林已带你经过侧道。",
        "campaign_delta": {
            "quest_updates": [{"quest": "救援", "next_step": "检查栅门"}],
            "npc_updates": [{"name": "老林", "key_facts": ["已带玩家经过侧道"], "promises_fulfilled": ["带你走侧道"]}],
        },
    }, ensure_ascii=False), characters=[])
    await db_session.commit()
    await db_session.refresh(sample_session)
    cs = sample_session.campaign_state
    assert cs["quest_log"][0]["status"] == "blocked"
    assert cs["quest_log"][0]["outcome"] == "入口堵塞"
    assert cs["npc_registry"]["老林"]["relationship"] == "友好"
    assert cs["npc_registry"]["老林"]["promises"] == ["修理提灯"]
    assert cs["npc_registry"]["老林"]["fulfilled_promises"] == ["带你走侧道"]
    assert "已履行承诺：带你走侧道" in build_campaign_memory(sample_session)
    snapshot = build_game_state_payload(session=sample_session, characters=[])
    assert snapshot["adventure_focus"]["open_threads"][0]["next_step"] == "检查栅门"

    from services.graphs.dm_campaign_state import _merge_campaign_states
    sample_session.campaign_state = _merge_campaign_states(sample_session.campaign_state, {
        "npc_registry": {"老林": {"promises": ["带你走侧道"]}},
        "quest_log": [{"quest": "救援", "next_step": "检查栅门"}],
    })
    flag_modified(sample_session, "campaign_state")
    await db_session.commit()
    await db_session.refresh(sample_session)
    assert sample_session.campaign_state["npc_registry"]["老林"]["promises"] == ["修理提灯"]
    assert sample_session.campaign_state["quest_log"][0]["branch"] == "侧道"

    # A subsequent beat containing only a bond update must be durable too.
    await StateApplicator(db_session).apply(sample_session, json.dumps({
        "narrative": "同伴认可了你的决定。", "campaign_delta": {
            "companion_updates": [{"character_id": "ally", "name": "同伴", "approval_delta": 2}]},
    }, ensure_ascii=False), characters=[])
    await db_session.commit()
    await db_session.refresh(sample_session)
    assert sample_session.campaign_state["companion_bonds"]["ally"]["approval"] == 2


@pytest.mark.parametrize("raw", ["invalid JSON", json.dumps({"narrative": "请再掷一次", "needs_check": {"required": True}})])
async def test_invalid_graph_output_preserves_resolved_check_and_its_roll_for_retry(
    client, db_session, sample_session, sample_character, sample_user, monkeypatch, raw,
):
    auth = {"Authorization": f"Bearer {create_token(sample_user.id, sample_user.username)}"}
    session_id = sample_session.id
    record = register_pending_check(sample_session, {"check_type": "运动", "dc": 15},
        character_id=sample_character.id, user_id=sample_user.id, action_text="推开矿道门")
    sample_session.game_state = {**sample_session.game_state, "last_turn": {
        "needs_check": check_prompt(record), "last_actor_user_id": sample_user.id}}
    flag_modified(sample_session, "game_state")
    await db_session.commit()
    response = await client.post("/game/skill-check", headers=auth, json={
        "session_id": session_id, "character_id": sample_character.id, "check_id": record.id})
    assert response.status_code == 200
    original_roll = response.json()["total"]
    async def invalid_dm(**kwargs):
        state = {**kwargs, "llm_output": raw, "combat_active": False}
        return wrap_final_state(await parse_validate(state))
    monkeypatch.setattr("services.langgraph_client.langgraph_client.call_dm_agent", invalid_dm)
    response = await client.post("/game/action", headers=auth, json={
        "session_id": session_id, "action_text": "继续", "resolution_id": record.id,
        "idempotency_key": "same-resolved-turn"})
    assert response.status_code == 200, response.text
    assert response.json()["retryable"] is True
    await db_session.refresh(sample_session)
    saved = read_gameplay_state(sample_session).adjudication.checks[record.id]
    assert saved.phase == "resolved" and saved.result["total"] == original_roll
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session_id))).all()
    assert all("请再掷一次" not in (log.content or "") for log in logs)
