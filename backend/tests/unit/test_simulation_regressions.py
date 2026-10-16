import json
from types import SimpleNamespace

import pytest

from models import Session
from schemas.gameplay import RestConditions, WorldEntity, WorldEvent, WorldPatch
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.graphs.dm_agent_output_validator import validate_dm_output_adjudication
from services.graphs.dm_campaign_state import run_campaign_state_generator
from services.quest_reward_status import expire_completed_quest_hints, sync_quest_reward_status
from services.world_entity_reconciliation import canonicalize_npc_patch, sync_npc_combat_state
from services.world_state_service import advance_world_time, effective_rest_conditions


def test_facts_cannot_add_an_escort_that_narration_did_not_perform():
    data = {"narrative": "洛伊留在灯室照看灯火。", "campaign_delta": {"npc_updates": [{"name": "洛伊",
        "key_facts": ["米拉履行承诺，救人后陪洛伊向艾拉说明情况；洛伊留在灯室照看灯火", "洛伊留在灯室照看灯火"]}]}}
    result, warnings = validate_dm_output_adjudication(data)
    assert result["campaign_delta"]["npc_updates"][0]["key_facts"] == ["洛伊留在灯室照看灯火"]
    assert warnings


@pytest.mark.asyncio
async def test_summary_cannot_fulfill_promise_or_add_unquoted_fact(monkeypatch):
    from services.graphs import dm_campaign_state
    existing = {"npc_registry": {"洛伊": {"promises": ["陪同向艾拉说明"], "key_facts": []}}}
    class LLM:
        async def ainvoke(self, messages):
            return SimpleNamespace(content=json.dumps({"npc_registry": {"洛伊": {
                "promises": [], "fulfilled_promises": ["陪同向艾拉说明"],
                "key_facts": ["已履行全部承诺", "洛伊留在灯室照看灯火"]}}}, ensure_ascii=False))
    monkeypatch.setattr(dm_campaign_state, "get_llm", lambda **kwargs: LLM())
    state = await run_campaign_state_generator("[dm] 洛伊留在灯室照看灯火。", "灯塔", existing)
    npc = state["npc_registry"]["洛伊"]
    assert npc["promises"] == ["陪同向艾拉说明"] and not npc["fulfilled_promises"]
    assert npc["key_facts"] == ["洛伊留在灯室照看灯火"]
    assert existing["npc_registry"]["洛伊"]["key_facts"] == []


def test_authored_npc_can_share_player_name_and_aliases_use_stable_id():
    session = Session(game_state={})
    patch = WorldPatch.model_validate({"entities": [
        {"id": "mira", "kind": "npc", "name": "米拉"},
        {"id": "player-1", "kind": "npc", "name": "玩家"},
        {"id": "loy-new", "kind": "npc", "name": "洛伊"}],
        "facts": [{"id": "f", "subject_id": "loy-new", "text": "洛伊抵达码头"}]})
    canonicalize_npc_patch(session, patch, [SimpleNamespace(id="player-1", name="米拉")],
        {"npcs": [{"entity_id": "mira", "name": "米拉"}, {"entity_id": "loy", "name": "洛伊"}]})
    assert [e.id for e in patch.entities] == ["mira", "loy"]
    assert patch.facts[0].subject_id == "loy"


@pytest.mark.parametrize("hp,extra,life", [(0, {"dead": False}, "dead"), (0, {"life_state": "stable"}, "stable"), (4, {}, "alive")])
def test_combat_hp_overrides_stale_npc_state(hp, extra, life):
    session = Session(game_state={"enemies": [{"id": "enemy-1", "name": "洛伊", "hp_current": hp, **extra}]})
    core = read_gameplay_state(session)
    core.world.entities["loy"] = WorldEntity(id="loy", kind="npc", name="洛伊", state={"hp": 7, "cooperative": True})
    write_gameplay_state(session, core)
    sync_npc_combat_state(session)
    state = read_gameplay_state(session).world.entities["loy"].state
    assert state["hp"] == state["hp_current"] == hp
    assert state["life_state"] == life and state["dead"] is (life == "dead")
    assert state["cooperative"] is True


def test_same_name_or_shared_template_enemies_do_not_overwrite_one_npc():
    session = Session(game_state={"enemies": [{"id": str(i), "name": "守卫", "hp_current": i,
        "source_monster_id": "guard"} for i in range(2)]})
    core = read_gameplay_state(session)
    core.world.entities["guard"] = WorldEntity(id="guard", kind="npc", name="守卫", state={"hp": 8})
    write_gameplay_state(session, core)
    sync_npc_combat_state(session)
    assert read_gameplay_state(session).world.entities["guard"].state == {"hp": 8}

    # A different explicit source ID must not be replaced by a matching name.
    sync_npc_combat_state(session, [{"name": "守卫", "source_monster_id": "unrelated-guard", "hp_current": 0}])
    assert read_gameplay_state(session).world.entities["guard"].state == {"hp": 8}


def test_safe_room_does_not_cancel_global_danger():
    session = Session(game_state={"location_graph": {"current_location_id": "room"}})
    core = read_gameplay_state(session)
    core.world.rest_conditions = RestConditions(rest_allowed=False)
    core.world.location_rest_conditions["room"] = RestConditions()
    write_gameplay_state(session, core)
    assert not effective_rest_conditions(session).rest_allowed


def test_simultaneous_world_events_fire_but_later_events_wait_after_interruption():
    session = Session(game_state={})
    core = read_gameplay_state(session)
    core.world.events = {key: WorldEvent(id=key, description=key, due_minute=minute, interrupts_rest=interrupt)
                         for key, minute, interrupt in [("a", 30, True), ("b", 30, False), ("c", 31, False)]}
    write_gameplay_state(session, core)
    result = advance_world_time(session, 60, source_action_id="rest", resting=True)
    assert result["elapsed_minutes"] == 30 and result["event_ids"] == ["a", "b"]
    assert not read_gameplay_state(session).world.events["c"].fired


def test_long_npc_fact_is_not_cut_into_a_different_claim():
    from services.narrated_memory import narrated_excerpts
    text = "洛伊已经陪你向艾拉说明情况" + "，" * 80 + "这件事情还没有发生。"
    assert narrated_excerpts([text], text) == []


def test_reward_projection_does_not_replace_unrelated_next_step_or_leak_hidden_reward():
    session = Session(game_state={"loot_pool": {"items": [
        {"id": "gold", "name": "20 gp", "status": "claimed"},
        {"id": "secret", "name": "SECRET", "status": "hidden"}]}},
        campaign_state={"quest_log": [{"quest": "救援", "status": "completed", "reward_ids": ["gold", "secret", "unknown"],
            "next_step_kind": "adventure", "next_step": "探望获救乘客"}]})
    sync_quest_reward_status(session)
    quest = session.campaign_state["quest_log"][0]
    assert quest["reward_ids"] == ["gold"] and quest["reward_status"] == "claimed"
    assert quest["next_step"] == "探望获救乘客"


def test_legacy_empty_pools_and_quests_remain_usable():
    session = Session(game_state={"loot_pool": None, "enemies": None}, campaign_state={"quest_log": None})
    sync_quest_reward_status(session)
    sync_npc_combat_state(session)
    assert session.campaign_state == {"quest_log": None}


def test_expired_suggestions_do_not_erase_objectives_or_return_from_summary():
    from services.graphs.dm_campaign_state import _merge_campaign_states
    session = Session(campaign_state={"quest_log": [
        {"quest": "done", "status": "completed", "next_step": "接洛伊来说明", "outcome": "乘客获救"},
        {"quest": "new-hint", "status": "completed", "next_step": "去酒馆", "next_step_kind": "adventure"},
        {"quest": "unfinished", "status": "active", "next_step": "找医生"}],
        "npc_registry": {"洛伊": {"promises": ["陪同解释"]}}})
    expire_completed_quest_hints(session, ["new-hint"])
    quests = session.campaign_state["quest_log"]
    assert "next_step" not in quests[0] and quests[0]["outcome"] == "乘客获救"
    assert quests[1]["next_step"] == "去酒馆" and quests[2]["next_step"] == "找医生"
    assert session.campaign_state["npc_registry"]["洛伊"]["promises"] == ["陪同解释"]
    merged = _merge_campaign_states(session.campaign_state, {"quest_log": [{"quest": "done", "next_step": "接洛伊来说明"}]})
    assert "next_step" not in merged["quest_log"][0]
