"""
Campaign state summarization for the DM Agent stack.

This is a plain LLM call rather than a LangGraph node. Keeping it separate from
the DM graph makes the runtime path easier to reason about and test.
"""

from __future__ import annotations

import json
from copy import deepcopy

from langchain_core.messages import HumanMessage, SystemMessage

from services.graphs.dm_agent_prompts import CAMPAIGN_STATE_PROMPT
from services.graphs.dm_agent_utils import strip_code_block
from services.llm import get_llm
from services.narrated_memory import narrated_excerpts


def _valid_quest_entries(items: list) -> list[dict]:
    return [q for q in (items or []) if isinstance(q, dict) and q.get("quest")]


def _merge_campaign_states(existing: dict, new: dict) -> dict:
    merged = deepcopy(existing) if existing else {}
    for key in ("completed_scenes", "key_decisions", "notable_items", "party_changes"):
        old_list = merged.get(key, [])
        new_list = new.get(key, [])
        merged[key] = old_list + [x for x in new_list if x not in old_list]
    merged["world_flags"] = {**merged.get("world_flags", {}), **new.get("world_flags", {})}
    registry = dict(merged.get("npc_registry") or {})
    for name, update in (new.get("npc_registry") or {}).items():
        if not isinstance(update, dict):
            continue
        current = registry.get(name) if isinstance(registry.get(name), dict) else {}
        entry = {**current, **update}
        # Summarization is read-only with respect to commitment completion.
        # Only the normal action writer can fulfill an existing promise.
        update = {**update, "fulfilled_promises": list(current.get("fulfilled_promises") or [])}
        entry["fulfilled_promises"] = update["fulfilled_promises"]
        for field in ("key_facts", "promises", "fulfilled_promises"):
            old_values = current.get(field) if isinstance(current.get(field), list) else []
            new_values = update.get(field) if isinstance(update.get(field), list) else []
            values = [v for v in old_values if isinstance(v, str)]
            for value in new_values:
                if isinstance(value, str) and value not in values:
                    values.append(value)
            if values or field in entry:
                entry[field] = values[-8:]
        if entry.get("fulfilled_promises"):
            entry["promises"] = [v for v in entry.get("promises", []) if v not in entry["fulfilled_promises"]]
        if not update.get("relationship") or update.get("relationship") == "未知":
            entry["relationship"] = current.get("relationship") or "未知"
        registry[name] = entry
    merged["npc_registry"] = registry
    quest_map = {q["quest"]: q for q in _valid_quest_entries(merged.get("quest_log", []))}
    for q in _valid_quest_entries(new.get("quest_log", [])):
        current = quest_map.get(q["quest"], {})
        entry = {**current, **{key: value for key, value in q.items() if value not in (None, "")}}
        # A checkpoint summarizer cannot reopen a settled objective. Explicit
        # gameplay deltas can still change its status in the normal action path.
        if current.get("status") in {"completed", "failed"}:
            entry["status"] = current["status"]
            entry["outcome"] = current.get("outcome", "")
            entry.pop("next_step", None)
            if current.get("next_step"):
                entry["next_step"] = current["next_step"]
        # Reward links and claim-step markers belong to gameplay, not a summary.
        for field in ("reward_ids", "reward_status", "next_step_kind"):
            entry.pop(field, None)
            if field in current:
                entry[field] = deepcopy(current[field])
        entry.setdefault("outcome", "")
        quest_map[q["quest"]] = entry
    merged["quest_log"] = list(quest_map.values())
    return merged


async def run_campaign_state_generator(
    log_text: str,
    module_summary: str,
    existing_state: dict,
) -> dict:
    llm = get_llm(temperature=0.3, max_tokens=2000)
    prompt = (
        f"{CAMPAIGN_STATE_PROMPT}\n\n"
        f"## 模组背景\n{module_summary}\n\n"
        f"## 当前已确认状态（摘要不能删除未改动的承诺、分支和后果）\n{json.dumps(existing_state, ensure_ascii=False)}\n\n"
        f"## 冒险记录\n{log_text}"
    )
    try:
        resp = await llm.ainvoke([
            SystemMessage(content="你是DnD冒险记录分析专家。只输出JSON。"),
            HumanMessage(content=prompt),
        ])
        raw = strip_code_block(resp.content)
        new_state = json.loads(raw)
        for npc in (new_state.get("npc_registry") or {}).values():
            if isinstance(npc, dict):
                npc["key_facts"] = narrated_excerpts(npc.get("key_facts"), log_text)
        return _merge_campaign_states(existing_state, new_state)
    except Exception:
        return existing_state
