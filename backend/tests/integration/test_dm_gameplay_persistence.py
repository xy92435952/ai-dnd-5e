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
from services.graphs.dm_agent_director import build_turn_brief
from services.character_rest_resources import preview_short_rest_recovery
from services.state_applicator import StateApplicator

pytestmark = pytest.mark.integration


async def test_arrival_with_old_location_id_advances_graph_and_survives_reload(db_session, sample_session):
    sample_session.game_state = {**(sample_session.game_state or {}), "location_graph": {
        "version": 1, "current_location_id": "mine", "nodes": [
            {"id": "mine", "name": "旧矿道", "visited": True}, {"id": "camp", "name": "营地", "visited": True}],
        "edges": [{"from": "mine", "to": "camp", "type": "route"}],
    }}
    flag_modified(sample_session, "game_state")
    snapshot = build_game_state_payload(session=sample_session, characters=[])
    vibe = {"location": "矿工区入口", "location_id": "mine"}
    parsed = await parse_validate({"game_state": json.dumps(snapshot), "player_action": "跟随老林走到侧道尽头",
        "llm_output": json.dumps({"action_type": "movement", "narrative": "已抵达矿工区入口。",
            "state_delta": {"scene_advance": True, "scene_vibe": vibe, "time_cost_minutes": 10},
            "campaign_delta": {"scene_vibe": vibe}})})
    assert not parsed["error"]
    assert "location_id" not in parsed["result"]["campaign_delta"]["scene_vibe"]
    await StateApplicator(db_session).apply(sample_session, json.dumps(parsed["result"]), characters=[])
    await db_session.commit()
    await db_session.refresh(sample_session)
    graph = sample_session.game_state["location_graph"]
    current = next(n for n in graph["nodes"] if n["id"] == graph["current_location_id"])
    assert current["id"] != "mine" and current["name"] == "矿工区入口"
    assert next(n for n in graph["nodes"] if n["id"] == "mine")["name"] == "旧矿道"


@pytest.mark.parametrize("char_class, level, resources, derived", [
    ("Fighter", 1, {"second_wind_used": True}, {}),
    ("Fighter", 2, {"second_wind_used": True, "action_surge_used": True}, {}),
    ("Wizard", 3, {"arcane_recovery_used": False}, {"spell_slots_max": {"1st": 4, "2nd": 2}}),
    ("Wizard", 3, {"arcane_recovery_used": True}, {"spell_slots_max": {"1st": 4, "2nd": 2}}),
    ("Bard", 4, {"bardic_inspiration_remaining": 0}, {"ability_modifiers": {"cha": 3}}),
    ("Bard", 5, {"bardic_inspiration_remaining": 0}, {"ability_modifiers": {"cha": 3}}),
    ("Monk", 3, {"ki_remaining": 0}, {}),
    ("Cleric", 2, {"channel_divinity_used": True}, {}),
    ("Druid", 3, {"wild_shape_remaining": 0}, {"spell_slots_max": {"1st": 4, "2nd": 2},
        "subclass_effects": {"circle_of_land": True, "natural_recovery": True}}),
    ("Warlock", 3, {}, {"caster_type": "pact", "spell_slots_max": {"2nd": 2}}),
])
async def test_rest_preview_matches_real_resource_recovery_without_mutating_actor(
    db_session, sample_character, char_class, level, resources, derived,
):
    from copy import deepcopy
    from api.game_routes.campaign import _apply_rest_to_character

    sample_character.char_class = char_class
    sample_character.level = level
    sample_character.class_resources = resources
    sample_character.derived = {**sample_character.derived, **derived}
    sample_character.spell_slots = {"1st": 0, "2nd": 0}
    sample_character.hit_dice_remaining = 0
    sample_character.hp_current = 1
    before = deepcopy((sample_character.class_resources, sample_character.spell_slots))
    preview = preview_short_rest_recovery(sample_character)
    assert (sample_character.class_resources, sample_character.spell_slots) == before
    assert preview["requires_completed_rest"] is True
    result = _apply_rest_to_character(sample_character, "short", hit_dice_to_spend=0)
    assert preview["class_resources_after"] == sample_character.class_resources
    assert preview["spell_slots_after"] == sample_character.spell_slots
    assert result["hp_recovered"] == 0


async def test_reloaded_character_resources_feed_next_turn_without_spending_them(db_session, sample_session, sample_character):
    sample_character.char_class = "Wizard"
    sample_character.known_spells = ["护盾术", "迷踪步"]
    sample_character.prepared_spells = ["护盾术"]
    sample_character.spell_slots = {"1st": 0, "2nd": 0}
    sample_character.hit_dice_remaining = 0
    for field in ("known_spells", "prepared_spells", "spell_slots"):
        flag_modified(sample_character, field)
    await db_session.commit()
    await db_session.refresh(sample_character)
    snapshot = build_game_state_payload(session=sample_session, characters=[sample_character], current_actor_id=sample_character.id)
    brief = build_turn_brief({"game_state": json.dumps(snapshot), "player_action": "现在能用什么办法救人？"})
    assert brief["actor_options"]["prepared_spells"] == ["护盾术"]
    assert brief["actor_options"]["known_spells"] == ["护盾术", "迷踪步"]
    assert brief["actor_options"]["spell_preparation_type"] == "spellbook"
    assert brief["actor_options"]["spell_slots"] == {"1st": 0, "2nd": 0}
    assert brief["actor_options"]["hit_dice_remaining"] == 0
    assert not db_session.dirty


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
