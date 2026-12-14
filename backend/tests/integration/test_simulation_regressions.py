"""Regressions from the October 16 continuous play simulation."""
import json
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from api.auth import create_token
from models import GameLog
from schemas.gameplay import RestConditions, WorldEntity, WorldEvent, WorldPatch
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.loot_service import discover_loot_item
from services.state_applicator import StateApplicator
from services.world_state_service import advance_world_time, effective_rest_conditions

pytestmark = pytest.mark.integration


def auth(user):
    return {"Authorization": f"Bearer {create_token(user.id, user.username)}"}


@pytest.mark.parametrize("location,interrupted,elapsed", [("harbor", True, 30), ("storage-room", False, 60)])
async def test_fog_scopes_rest_and_replay_preserves_resources(client, db_session, sample_session, sample_character, sample_user,
                                                            location, interrupted, elapsed):
    sample_character.hp_current = 3
    sample_session.game_state = {**sample_session.game_state, "location_graph": {
        "version": 1, "current_location_id": location, "nodes": [], "edges": []}}
    core = read_gameplay_state(sample_session)
    core.world.events["fog"] = WorldEvent(id="fog", due_minute=30, description="海雾笼罩港口。",
        interrupts_rest=True, rest_location_ids=["harbor", "secret-outdoor"],
        effects=WorldPatch(rest_conditions=RestConditions(rest_allowed=False, can_sleep=False)))
    write_gameplay_state(sample_session, core)
    await db_session.commit()
    url = f"/game/sessions/{sample_session.id}/rest?rest_type=short"
    first = await client.post(url, headers=auth(sample_user), json={"request_id": "scoped-fog"})
    retry = await client.post(url, headers=auth(sample_user), json={"request_id": "scoped-fog"})
    assert first.status_code == retry.status_code == 200, first.text
    assert first.json() == retry.json()
    assert first.json()["interrupted"] is interrupted
    assert first.json()["elapsed_minutes"] == elapsed
    await db_session.refresh(sample_session)
    core = read_gameplay_state(sample_session)
    assert core.world.events["fog"].fired
    assert core.world.clock.elapsed_minutes == elapsed
    assert core.world.rest_conditions.rest_allowed  # No global pollution.
    restored = await client.get(f"/game/sessions/{sample_session.id}", headers=auth(sample_user))
    assert restored.status_code == 200
    assert "secret-outdoor" not in restored.text
    public = restored.json()["game_state"]
    assert public["location_graph"]["current_location_id"] == location
    assert public["gameplay"]["world"]["rest_conditions"]["rest_allowed"] is (not interrupted)
    assert public["gameplay"]["crisis_watch"]["rest_allowed"] is (not interrupted)
    assert public["gameplay"]["crisis_watch"]["public_deadlines"] == []
    # Moving outside still applies the fired weather restriction.
    sample_session.game_state = {**sample_session.game_state, "location_graph": {
        **sample_session.game_state["location_graph"], "current_location_id": "harbor"}}
    assert not effective_rest_conditions(sample_session).rest_allowed


async def test_indoor_rest_still_interrupted_by_later_global_ambush(db_session, sample_session):
    sample_session.game_state = {"location_graph": {"current_location_id": "room"}}
    core = read_gameplay_state(sample_session)
    core.world.location_rest_conditions["room"] = RestConditions()
    core.world.events = {
        "weather": WorldEvent(id="weather", due_minute=10, description="室外起雾", interrupts_rest=True,
            rest_location_ids=["road"], effects=WorldPatch(rest_conditions=RestConditions(rest_allowed=False))),
        "ambush": WorldEvent(id="ambush", due_minute=30, description="追兵闯入", interrupts_rest=True),
        "later": WorldEvent(id="later", due_minute=50, description="稍后事件"),
    }
    write_gameplay_state(sample_session, core)
    result = advance_world_time(sample_session, 60, source_action_id="rest", resting=True)
    assert result["interrupted"] and result["elapsed_minutes"] == 30
    assert result["event_ids"] == ["weather", "ambush"]
    assert not read_gameplay_state(sample_session).world.events["later"].fired


async def test_npc_escort_and_scene_survive_reload_without_erasing_state(db_session, sample_session, sample_module):
    sample_module.parsed_content = {"npcs": [{"name": "洛伊", "entity_id": "loy"}]}
    sample_session.current_scene = "灯室"
    sample_session.game_state = {"location_graph": {"version": 1, "current_location_id": "lamp-room",
        "nodes": [{"id": "lamp-room", "name": "灯室", "visited": True}, {"id": "harbor", "name": "码头", "visited": True}],
        "edges": [{"from": "lamp-room", "to": "harbor", "type": "route"}]}}
    core = read_gameplay_state(sample_session)
    core.world.entities["loy"] = WorldEntity(id="loy", kind="npc", name="洛伊", location_id="lamp-room", state={"hp": 7, "cooperative": True})
    write_gameplay_state(sample_session, core)
    await StateApplicator(db_session).apply(sample_session, json.dumps({
        "action_type": "dialogue", "narrative": "洛伊随你走到码头，向艾拉说明经过。",
        "state_delta": {"world_changes": {"entities": [{"id": "loy-new", "kind": "npc", "name": "洛伊", "location_id": "harbor"}]}},
        "campaign_delta": {"scene_vibe": {"location": "码头", "location_id": "lamp-room"},
            "npc_updates": [{"name": "洛伊", "key_facts": ["洛伊随你走到码头", "米拉已履行全部承诺"]}]}
    }, ensure_ascii=False), characters=[])
    await db_session.commit()
    await db_session.refresh(sample_session)
    npc = read_gameplay_state(sample_session).world.entities["loy"]
    assert npc.location_id == "harbor" and npc.state == {"hp": 7, "cooperative": True}
    assert "loy-new" not in read_gameplay_state(sample_session).world.entities
    assert sample_session.current_scene == "码头"
    assert sample_session.game_state["location_graph"]["current_location_id"] == "harbor"
    assert sample_session.campaign_state["npc_registry"]["洛伊"]["key_facts"] == ["洛伊随你走到码头"]


@pytest.mark.parametrize("linked", [True, False])
async def test_claim_updates_completed_quest_immediately_and_only_once(client, db_session, sample_module,
        sample_session, sample_character, sample_user, linked):
    sample_module.parsed_content = {"key_rewards": ["20 gp"]}
    sample_character.equipment = {"gold": 10, "gear": []}
    sample_session.campaign_state = {"quest_log": [{"quest": "救援", "status": "completed", "next_step": "领取报酬",
        **({"next_step_kind": "claim_reward", "reward_ids": ["loot_gold_0"]} if linked else {})}]}
    result = await StateApplicator(db_session).apply(sample_session, json.dumps({
        "narrative": "艾拉备好了报酬。", "state_delta": {"loot_discoveries": [{"loot_id": "loot_gold_0"}]}}, ensure_ascii=False), characters=[])
    assert "待领取奖励" in result.narrative
    if linked:
        assert sample_session.campaign_state["quest_log"][0]["reward_status"] == "available"
    else:
        assert "next_step" not in sample_session.campaign_state["quest_log"][0]
        # Older saved suggestions also expire when claiming without another DM action.
        sample_session.campaign_state = {"quest_log": [{"quest": "救援", "status": "completed", "next_step": "领取报酬"}]}
    await db_session.commit()
    url = f"/game/sessions/{sample_session.id}/loot/claim"
    payload = {"character_id": sample_character.id, "loot_id": "loot_gold_0"}
    first = await client.post(url, headers=auth(sample_user), json=payload)
    again = await client.post(url, headers=auth(sample_user), json=payload)
    assert first.status_code == 200, first.text
    assert again.status_code == 409
    await db_session.refresh(sample_character)
    await db_session.refresh(sample_session)
    assert sample_character.equipment["gold"] == 30
    quest = sample_session.campaign_state["quest_log"][0]
    if linked:
        assert quest["reward_status"] == "claimed"
        assert quest["next_step"] == "任务报酬已领取，可继续冒险或休整。"
    else:
        assert "next_step" not in quest
    logs = (await db_session.execute(select(GameLog).where(GameLog.session_id == sample_session.id))).scalars().all()
    assert sum("待领取奖励" in log.content for log in logs) == 1


async def test_checkpoint_uses_latest_logs_and_preserves_claim_ledger(client, db_session, sample_session,
        sample_user, sample_module, monkeypatch):
    from services.langgraph_client import langgraph_client
    sample_module.parsed_content = {"key_rewards": ["20 gp"]}
    sample_session.game_state = discover_loot_item({}, sample_module.parsed_content, loot_id="loot_gold_0")
    sample_session.game_state["loot_pool"]["items"][0]["status"] = "claimed"
    sample_session.campaign_state = {"quest_log": [{"quest": "救援", "status": "completed", "reward_ids": ["loot_gold_0"],
        "next_step_kind": "claim_reward", "next_step": "任务报酬已领取，可继续冒险或休整。"}]}
    baseline_time = datetime(2026, 10, 16)
    for index in range(125):
        db_session.add(GameLog(session_id=sample_session.id, role="system" if index == 124 else "dm",
            log_type="system" if index == 124 else "narrative", content=f"event-{index:03}",
            created_at=baseline_time + timedelta(seconds=index)))
    await db_session.commit()
    generator = AsyncMock(return_value={"quest_log": [{"quest": "救援", "status": "active", "next_step": "再领20金币"}]})
    monkeypatch.setattr(langgraph_client, "generate_campaign_state", generator)
    response = await client.post(f"/game/sessions/{sample_session.id}/checkpoint", headers=auth(sample_user))
    assert response.status_code == 200, response.text
    text = generator.call_args.kwargs["log_text"]
    assert "event-124" in text and "event-000" not in text
    assert text.index("event-005") < text.index("event-124")
    quest = response.json()["campaign_state"]["quest_log"][0]
    assert quest["status"] == "completed" and quest["reward_status"] == "claimed"
    assert quest["next_step"] == "任务报酬已领取，可继续冒险或休整。"


async def test_checkpoint_cannot_overwrite_newer_action(client, db_session, sample_session, sample_user, monkeypatch):
    from services.langgraph_client import langgraph_client
    db_session.add(GameLog(session_id=sample_session.id, role="dm", log_type="narrative", content="旧记录"))
    await db_session.commit()
    async def delayed_summary(**kwargs):
        sample_session.campaign_state = {"key_decisions": ["刚刚救下矿工"]}
        sample_session.session_revision += 1
        await db_session.commit()
        return {"key_decisions": ["旧摘要"]}
    monkeypatch.setattr(langgraph_client, "generate_campaign_state", delayed_summary)
    response = await client.post(f"/game/sessions/{sample_session.id}/checkpoint", headers=auth(sample_user))
    assert response.status_code == 409
    await db_session.refresh(sample_session)
    assert sample_session.campaign_state == {"key_decisions": ["刚刚救下矿工"]}
