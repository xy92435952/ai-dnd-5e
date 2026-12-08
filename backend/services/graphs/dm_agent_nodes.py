"""
LangGraph nodes for the DM Agent runtime.
"""

from __future__ import annotations

from contextvars import ContextVar
from inspect import getattr_static
import json
import logging

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from services.graphs.dm_agent_messages import build_combat_user_content, build_explore_user_content
from services.graphs.dm_agent_prompts import COMBAT_SYSTEM as COMBAT_SYSTEM_PROMPT
from services.graphs.dm_agent_prompts import EXPLORE_SYSTEM as EXPLORE_SYSTEM_PROMPT
from services.graphs.dm_agent_explore_prompt import build_explore_system
from services.graphs.dm_agent_runtime import build_pre_rolled_dice, read_combat_active
from services.graphs.dm_agent_state import DMAgentState
from services.graphs.dm_agent_output_validator import validate_dm_output_adjudication
from services.graphs.dm_agent_director import build_director_context, build_turn_brief
from services.graphs.dm_agent_utils import (
    build_input_meta,
    build_memory_context,
    build_rules_context,
    normalize_dm_output,
)
from services.llm import get_llm
from services.dm_timing import timed_stage
from services.dm_narrative_stream_parser import NarrativeStreamParser
from services.graphs.companion_dialogue import validate_dialogue

logger = logging.getLogger(__name__)
narrative_beat_callback = ContextVar('narrative_beat_callback', default=None)
committed_stream_history = ContextVar('committed_stream_history', default=None)


@timed_stage('input_guard')
async def input_layer(state: DMAgentState) -> dict:
    """输入层：归一化行动来源，并只对人类自由输入执行拦截。"""
    from services.input_guard import classify_player_input

    input_meta = build_input_meta(state)
    result = await classify_player_input(
        state.get("player_action", ""),
        source=input_meta["source"],
    )
    return {
        "input_meta": input_meta,
        "guard_verdict": result["verdict"],
        "guard_refusal": result["refusal"],
    }


def route_after_guard(state: DMAgentState) -> str:
    return "refuse" if state.get("guard_verdict") in ("off_topic", "rule_violation", "injection") else "proceed"


async def rules_layer(state: DMAgentState) -> dict:
    """规则层：为后续 DM LLM 提供独立的机械裁定上下文，不负责讲故事。"""
    return {"rules_context": build_rules_context(state)}


async def memory_layer(state: DMAgentState) -> dict:
    """记忆层：整理长期记忆/检索片段，避免叙事 prompt 到处拼接记忆。"""
    return {"memory_context": build_memory_context(state)}


async def director_layer(state: DMAgentState) -> dict:
    """Prepare this turn's phase, agency and continuity without an LLM call."""
    return {"director_context": build_director_context(state)}


async def refuse_and_end(state: DMAgentState) -> dict:
    """被输入审核拦截时，构造与正常流程兼容的 result，narrative 用拒绝文案。"""
    verdict = state.get("guard_verdict", "off_topic")
    refusal = state.get("guard_refusal") or "（DM）请用正常的游戏行动继续冒险。"

    fallback = {
        "action_type": "blocked_" + verdict,
        "narrative": refusal,
        "companion_reactions": "",
        "needs_check": {"required": False},
        "state_delta": {
            "characters": [],
            "enemies": [],
            "combat_end": False,
            "combat_end_result": None,
            "combat_trigger": False,
            "gold_changes": [],
        },
        "player_choices": [],
        "dice_results": [],
        "ai_turns": [],
        "combat_continues": state.get("combat_active", False),
    }
    return {"result": fallback, "error": ""}


async def pre_roll_dice(state: DMAgentState) -> dict:
    return {
        "dice_pool": json.dumps(build_pre_rolled_dice(), ensure_ascii=False),
        "combat_active": read_combat_active(state.get("game_state")),
    }


def route_by_mode(state: DMAgentState) -> str:
    return "combat_dm" if state.get("combat_active") else "explore_dm"


@timed_stage('combat_dm')
async def combat_dm(state: DMAgentState) -> dict:
    llm = get_llm(temperature=0.72, max_tokens=2000)
    resp = await llm.ainvoke([
        SystemMessage(content=COMBAT_SYSTEM_PROMPT),
        HumanMessage(content=build_combat_user_content(state)),
    ])
    return {"llm_output": resp.content}


@timed_stage('explore_dm')
async def explore_dm(state: DMAgentState) -> dict:
    llm = get_llm(temperature=0.82, max_tokens=2000)
    messages = [
        SystemMessage(content=build_explore_system(state)),
        HumanMessage(content=build_explore_user_content(state)),
    ]
    on_beat = narrative_beat_callback.get()
    if on_beat and getattr_static(llm, 'astream', None) is not None and callable(llm.astream):
        parser = NarrativeStreamParser()
        chunks = []
        stream = llm.astream(messages)
        if hasattr(stream, '__aiter__'):
            try:
                async for chunk in stream:
                    content = getattr(chunk, 'content', chunk)
                    if isinstance(content, list):
                        content = ''.join(
                            block if isinstance(block, str) else block.get('text') or ''
                            for block in content if isinstance(block, str)
                            or (isinstance(block, dict) and block.get('type') == 'text')
                        )
                    if isinstance(content, str):
                        chunks.append(content)
                        for beat in parser.feed(content):
                            await on_beat(beat)
                return {"llm_output": ''.join(chunks)}
            except NotImplementedError:
                if chunks:
                    raise
        elif hasattr(stream, 'close'):
            stream.close()
    resp = await llm.ainvoke(messages)
    return {"llm_output": resp.content}


async def parse_validate(state: DMAgentState) -> dict:
    raw = state.get("llm_output", "")
    logger.info("[parse_validate] raw len=%s, starts_with=%r", len(raw), raw[:40])
    data, error, _new_messages = normalize_dm_output(raw, state.get("player_action", ""))
    data, warnings = validate_dm_output_adjudication(data, state)
    if warnings:
        logger.warning("[parse_validate] adjudication repaired output: %s", warnings)
    if not state.get("combat_active"):
        error = error or validate_dialogue(data, state)
        if (data.get("needs_check") or {}).get("required") and build_turn_brief(state)["phase"] == "resolve_check":
            error = "DM attempted to reroll a resolved check"
    if not isinstance(data.get("narrative"), str) or not data["narrative"].strip():
        error = error or "DM returned no usable narrative"
    # Checkpoint only the validated narrative. A failed parse must not turn a
    # partial model claim into memory or trigger an optional companion call.
    new_messages = [] if error else [
        HumanMessage(content=state.get("player_action", "")),
        AIMessage(content='\n'.join(filter(None, [data.get("narrative", ""), data.get("companion_reactions", "")]))),
    ]
    return {
        "result": data,
        "error": error,
        "messages": new_messages,
    }
