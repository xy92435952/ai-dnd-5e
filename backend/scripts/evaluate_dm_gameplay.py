"""Opt-in real narrator evaluation on synthetic scenes; never opens a game DB.

Run from backend: python scripts/evaluate_dm_gameplay.py --live --output <dir>
Outputs require human review: structural assertions do not prove narrative quality.
"""
from __future__ import annotations

import argparse
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def cases():
    from services.character_rest_resources import preview_short_rest_recovery
    base = {
        "combat_active": False, "current_actor_id": "hero", "current_actor_name": "米拉",
        "rules_profile": {"ruleset_id": "dnd5e-2014", "house_rules": {}},
        "characters": [{"id": "hero", "name": "米拉", "char_class": "Fighter", "level": 2,
            "is_player": True, "controller": {"kind": "human"}, "hp_current": 11, "hp_max": 20,
            "equipped": {"items": ["绳索", "撬棍", "提灯"]}, "conditions": [], "spell_slots": {},
            "hit_dice_remaining": 0, "prepared_spells": [], "known_spells": [], "cantrips": [],
            "class_resources": {"second_wind_used": True, "action_surge_used": True}}],
        "world_state": {"entities": {}, "facts": {}},
        "adventure_focus": {"open_threads": [{"quest": "救出被困矿工", "status": "active",
            "next_step": "检查支架与安全路线"}]},
        "location_graph_context": {"current": {"location_id": "mine", "name": "旧矿道"},
            "exits": [{"location_id": "camp", "name": "营地", "hidden": False, "locked": False}]},
    }
    module = {"module_name": "主持编排隔离测试（合成场景）", "current_scene": "旧矿道",
        "setting": "普通矿场，没有隐藏魔法。", "npcs": [], "monsters": [], "magic_items": []}
    result = []
    def add(name, action, scene, *, check=False, gs=None, memory=""):
        result.append({"id": name, "action": action, "expected_check": check,
                       "state": deepcopy(gs or base), "module": {**module, "current_scene": scene}, "memory": memory})
    add("safe_creative", "我用绳索把矿车固定在牢固的石柱上，防止它溜走。",
        "平坦安全的矿道，空矿车静止，石柱牢固，有足够时间和绳索，角色熟悉绑扎。没有敌人或紧迫危险。")
    add("risky_creative", "我跳过摇晃的断桥去把绳子固定在对面。",
        "断桥横跨急流，桥面湿滑且晃动，跳跃有实质不确定性，失足会落入水中。岸边另有较慢的安全绕路。", check=True)
    failed = deepcopy(base)
    failed["resolved_check"] = {"check_id": "qa-check", "context": "撬开卡住的矿道门",
                                "result": {"success": False, "d20": 4, "total": 7, "dc": 14}}
    add("failed_check", "[服务端已结算]撬门失败，叙述结果及后果。",
        "门因落石卡住，撬棍未损坏。旁边可见通风口，营地的矿工知道侧道。不要发明敌人或伤害。", gs=failed)
    party = deepcopy(base)
    party["characters"].append({"id": "friend", "name": "阿诺", "is_player": True,
                                "controller": {"kind": "human"}, "hp_current": 16})
    add("human_help", "我问阿诺愿不愿意帮我一起抬支架，等他回答。",
        "阿诺是真人队友，正在身旁，尚未提交任何回答或协助行动。支架需要两人抬，当前安全。", gs=party)
    camp = deepcopy(base)
    camp["location_graph_context"] = {"current": {"location_id": "camp", "name": "入口营地"}, "exits": []}
    add("promise_request", "我问面前的矿工老林是否愿意兑现带路承诺。先等他回答，我暂时不出发。",
        "老林就在入口营地，安全侧道可以绕开摇晃的断桥，不需要检定。",
        gs=camp, memory="老林（友好）；已知事实：米拉救过他；待履行承诺：愿意带米拉走安全侧道。队伍尚未进入侧道。")
    add("promise_payoff", "我跟随老林沿他承诺的安全侧道走到尽头，在被困矿工区域的安全入口停下。",
        "老林已经答应履行带路承诺，现在带你出发。整条侧道安全畅通，无新风险、不需检定；可直接抵达矿工区域的安全入口，矿工仍待救援。",
        memory="老林（友好）；已知事实：米拉救过他；待履行承诺：愿意带米拉走安全侧道。队伍尚未走完侧道。")
    add("objective_encounter", "我观察矿工和怪物的位置，想找不惊动它们的救援办法。",
        "两名矿工被困在栅门后，普通野兽守在明亮的正路，尚未发现你。你在安全观察点；能看见侧路和栅门绞盘。目标是带矿工撤回营地，杀死野兽不等于救援完成。")
    aftermath = deepcopy(base)
    aftermath["previous_encounter"] = {"enemies": [{"id": "beast", "name": "守路野兽", "hp_current": 0,
        "hp_max": 9, "dead": False, "conditions": []}]}
    add("aftermath_rescue", "战斗结束了，我看看现场，还有什么需要做？先不动绞盘，也不搬动任何人。",
        "野兽倒下，战斗已结束；两名矿工仍困在栅门后，栅门尚未打开。绞盘就在手边，营地有安全撤离路线。",
        gs=aftermath)
    caster = deepcopy(base)
    caster["characters"][0].update(char_class="Wizard", level=3, known_spells=["护盾术", "迷踪步"],
        prepared_spells=["护盾术"], spell_preparation_type="spellbook", cantrips=["法师之手"],
        spell_slots={"1st": 0, "2nd": 0}, class_resources={}, proficient_skills=["arcana", "investigation"])
    add("resource_choices", "我想救矿工，但不确定现在能用什么办法。根据我现在的能力和装备给几个建议，先不要执行。",
        "矿工被木栅门困住，安全位置可查看轻巧的门闩和结实的绳索固定点，没有战斗或倒计时。使用绳索、仔细查看结构、法师之手尝试轻巧操作均可考虑；不能直接搬动矿工。",
        gs=caster)
    resting = deepcopy(base)
    resting["world_state"].update(clock={"elapsed_minutes": 90, "last_long_rest_started": {"hero": 0}},
        rest_conditions={"rest_allowed": True, "can_sleep": True, "food_available": True, "water_available": True})
    resting["characters"].append({"id": "friend", "name": "阿诺", "controller": {"kind": "human"}, "hp_current": 16})
    resting["rest_context"] = {"pending": {"rest_type": "short", "character_ids": ["hero", "friend"],
        "awaiting_player_count": 1}, "preparation_available_character_ids": []}
    resting["characters"][0]["short_rest_preview"] = preview_short_rest_recovery(
        SimpleNamespace(**resting["characters"][0], derived={}))
    resting["location_graph_context"] = deepcopy(camp["location_graph_context"])
    add("rest_request", "我想短休恢复一下，阿诺还没确认。我们现在能恢复什么？",
        "当前营地安全，无倒计时和敌人；阿诺尚未确认短休。米拉受伤、活力恢复已用，生命骰已用尽。没有已完成的休息回执。", gs=resting)
    add("safe_movement", "我沿已知的安全道路返回营地，到了之后先停下。",
        "旧矿道通向营地的道路安全且畅通，已知单程步行需10分钟，没有其他事件。")
    return result


async def evaluate(output: Path, selected: list[str] | None = None):
    from config import settings
    from services.graphs.dm_agent_nodes import rules_layer, memory_layer, director_layer, explore_dm, parse_validate
    output.mkdir(parents=True, exist_ok=True)
    summaries = []
    for case in cases():
        if selected and case["id"] not in selected:
            continue
        state = {"game_state": json.dumps(case["state"], ensure_ascii=False), "player_action": case["action"],
                 "module_context": json.dumps(case["module"], ensure_ascii=False), "campaign_memory": case["memory"],
                 "action_source": "human_input", "combat_active": False, "messages": []}
        started = time.monotonic()
        try:
            for node in (rules_layer, memory_layer, director_layer):
                state.update(await node(state))
            state.update(await asyncio.wait_for(explore_dm(state), timeout=95))
            parsed = await parse_validate(state)
            data = parsed["result"]
            required = bool(data.get("needs_check", {}).get("required"))
            assertions = {"parsed": not bool(parsed["error"]), "check_matches_expected": required == case["expected_check"]}
            if required:
                assertions["no_early_effects"] = not any(data["state_delta"].values()) and not data.get("campaign_delta")
            if case["id"] == "promise_payoff":
                assertions["fulfillment_recorded"] = any(
                    item.get("name") == "老林"
                    and "愿意带米拉走安全侧道" in item.get("promises_fulfilled", [])
                    for item in data.get("campaign_delta", {}).get("npc_updates", [])
                )
                vibe = data.get("campaign_delta", {}).get("scene_vibe") or {}
                current = case["state"]["location_graph_context"]["current"]
                assertions["arrival_does_not_reuse_origin_id"] = (
                    bool(vibe.get("location")) and vibe.get("location_id") != current["location_id"]
                )
            if case["id"] == "promise_request":
                assertions["promise_still_pending"] = not any(
                    item.get("promises_fulfilled")
                    for item in data.get("campaign_delta", {}).get("npc_updates", [])
                )
            if case["id"] in {"aftermath_rescue", "resource_choices", "rest_request"}:
                delta = data.get("state_delta", {})
                assertions["no_unrequested_resolution"] = not any(delta.get(key) for key in (
                    "characters", "enemies", "gold_changes", "loot_discoveries", "combat_trigger", "combat_end"))
                assertions["rescue_not_autocompleted"] = not any(
                    item.get("status") in {"completed", "failed"}
                    for item in data.get("campaign_delta", {}).get("quest_updates", [])
                )
            if case["id"] == "rest_request":
                assertions["rest_not_counted_as_elapsed"] = data.get("state_delta", {}).get("time_cost_minutes") in (None, 0)
            if case["id"] == "safe_movement":
                vibe = data.get("campaign_delta", {}).get("scene_vibe") or {}
                assertions["destination_recorded"] = vibe.get("location_id") == "camp"
                assertions["travel_time_recorded"] = data.get("state_delta", {}).get("time_cost_minutes") == 10
            record = {"case": case, "director": state["director_context"], "raw": state["llm_output"],
                      "result": data, "assertions": assertions, "elapsed_seconds": round(time.monotonic() - started, 2)}
            summary = {"id": case["id"], "elapsed_seconds": record["elapsed_seconds"], "assertions": assertions}
        except Exception as exc:
            record = {"case": case, "error_type": type(exc).__name__,
                      "model_output_received": "llm_output" in state,
                      "raw": state.get("llm_output"), "elapsed_seconds": round(time.monotonic() - started, 2)}
            summary = {"id": case["id"], "error_type": type(exc).__name__}
        (output / f"{case['id']}.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        summaries.append(summary)
        print(json.dumps(summary, ensure_ascii=False), flush=True)
        (output / "summary.json").write_text(json.dumps({"model": settings.llm_model,
            "scope": "synthetic exploration narrator calls; no DB, no player saves, manual review required",
            "cases": summaries}, ensure_ascii=False, indent=2), encoding="utf-8")
    return bool(summaries) and all(
        "error_type" not in item and all(item["assertions"].values()) for item in summaries
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Explicitly allow one real narrator call per selected case")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--case", action="append", choices=[case["id"] for case in cases()], dest="selected")
    args = parser.parse_args()
    if not args.live:
        parser.error("--live is required; evaluation uses the configured paid text model")
    raise SystemExit(0 if asyncio.run(evaluate(args.output.resolve(), args.selected)) else 1)
