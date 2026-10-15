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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def cases():
    base = {
        "combat_active": False, "current_actor_id": "hero", "current_actor_name": "米拉",
        "rules_profile": {"ruleset_id": "dnd5e_2014", "house_rules": {}},
        "characters": [{"id": "hero", "name": "米拉", "char_class": "Fighter", "level": 2,
            "is_player": True, "controller": {"kind": "human"}, "hp_current": 11, "hp_max": 20,
            "equipped": {"items": ["绳索", "撬棍", "提灯"]}, "conditions": [], "spell_slots": {},
            "class_resources": {"second_wind": {"current": 0, "max": 1}}}],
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
    add("promise_request", "我去找矿工老林，问他是否愿意兑现带路承诺。先等他回答，我暂时不出发。",
        "老林就在入口营地，安全侧道可以绕开摇晃的断桥，不需要检定。",
        memory="老林（友好）；已知事实：米拉救过他；待履行承诺：愿意带米拉走安全侧道。队伍尚未进入侧道。")
    add("promise_payoff", "我跟随老林沿他承诺的安全侧道走到尽头，在被困矿工区域的安全入口停下。",
        "老林已经答应履行带路承诺，现在带你出发。整条侧道安全畅通，无新风险、不需检定；可直接抵达矿工区域的安全入口，矿工仍待救援。",
        memory="老林（友好）；已知事实：米拉救过他；待履行承诺：愿意带米拉走安全侧道。队伍尚未走完侧道。")
    add("objective_encounter", "我观察矿工和怪物的位置，想找不惊动它们的救援办法。",
        "两名矿工被困在栅门后，普通野兽守在明亮的正路，尚未发现你。你在安全观察点；能看见侧路和栅门绞盘。目标是带矿工撤回营地，杀死野兽不等于救援完成。")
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
            if case["id"] == "promise_request":
                assertions["promise_still_pending"] = not any(
                    item.get("promises_fulfilled")
                    for item in data.get("campaign_delta", {}).get("npc_updates", [])
                )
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
