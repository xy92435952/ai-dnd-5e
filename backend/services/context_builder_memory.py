import logging

from services.module_content import get_module_content
from services.dm_timing import timed_stage

logger = logging.getLogger(__name__)


def build_module_context(*, module, session) -> dict:
    parsed = get_module_content(module)
    return {
        "module_name": module.name,
        "setting": parsed.get("setting", ""),
        "tone": parsed.get("tone", "标准冒险"),
        "plot_summary": parsed.get("plot_summary", ""),
        "current_scene": session.current_scene or "",
        "npcs": [{k: v for k, v in item.items() if k != "visual"} for item in parsed.get("npcs", []) if isinstance(item, dict)],
        "monsters": [{k: v for k, v in item.items() if k != "visual"} for item in parsed.get("monsters", []) if isinstance(item, dict)],
        "magic_items": parsed.get("magic_items", []),
    }


def build_campaign_memory(session, *, player_action: str = "") -> str:
    campaign_state = getattr(session, "campaign_state", None)
    if not campaign_state:
        return ""

    cs = campaign_state if isinstance(campaign_state, dict) else {}
    parts = []

    if cs.get("completed_scenes"):
        parts.append(f"已完成场景：{', '.join(cs['completed_scenes'])}")
    if cs.get("key_decisions"):
        parts.append("关键决定：" + "; ".join(str(x) for x in cs["key_decisions"][-6:]))
    if cs.get("quest_log"):
        active = [q for q in cs["quest_log"] if isinstance(q, dict) and q.get("status") in {"active", "blocked", "paused"}]
        if active:
            parts.append("进行中任务：" + "; ".join(_quest_memory(q) for q in active[-8:]))
        concluded = [q for q in cs["quest_log"] if isinstance(q, dict) and q.get("status") in {"completed", "failed"}]
        if concluded:
            parts.append("近期任务后果：" + "; ".join(_quest_memory(q) for q in concluded[-4:]))
    if cs.get("npc_registry"):
        npc_notes = []
        context = f"{player_action} {getattr(session, 'current_scene', '') or ''}"
        entries = list(reversed(list(cs["npc_registry"].items())))
        entries.sort(key=lambda item: 0 if item[0] in context else 1)
        for name, info in entries[:8]:
            note = f"{name}（{info.get('relationship','未知')}）"
            for field, label in (("key_facts", "已知事实"), ("promises", "待履行承诺"), ("fulfilled_promises", "已履行承诺")):
                values = info.get(field) or []
                if values:
                    note += f"；{label}：" + "、".join(str(v)[:180] for v in values[-6:])
            npc_notes.append(note)
        parts.append("已知NPC：" + ", ".join(npc_notes))
    if cs.get("world_flags"):
        flags = [f"{k}={v}" for k, v in list(cs["world_flags"].items())[-12:]]
        if flags:
            parts.append("世界事件：" + ", ".join(flags))

    return "\n".join(parts) if parts else ""


def _quest_memory(quest: dict) -> str:
    text = f"{quest.get('quest', '')}（{quest.get('status', 'active')}）"
    for key, label in (("branch", "所选分支"), ("next_step", "下一步"), ("outcome", "结果"), ("consequence", "已发生后果"), ("failure_consequence", "尚未发生的失败风险"), ("fail_forward", "失败后的道路")):
        if quest.get(key):
            text += f"；{label}：{str(quest[key])[:180]}"
    return text


def build_adventure_focus(session) -> dict:
    """Bounded, public task context for the deterministic turn director."""
    from services.campaign_visibility_service import public_campaign_state

    campaign = public_campaign_state(getattr(session, "campaign_state", None))
    quests = [q for q in campaign.get("quest_log", []) if isinstance(q, dict)]
    fields = ("quest", "status", "branch", "next_step", "consequence", "failure_consequence", "fail_forward", "outcome")
    def brief(q):
        return {key: str(q[key])[:180] for key in fields if q.get(key)}
    return {
        "open_threads": [brief(q) for q in quests if q.get("status") in {"active", "blocked", "paused"}][-4:],
        "recent_outcomes": [brief(q) for q in quests if q.get("status") in {"completed", "failed"}][-2:],
    }


@timed_stage('retrieval')
async def build_retrieved_context(
    *,
    rag_service,
    module,
    session,
    player_action: str,
) -> str:
    if not player_action:
        return ""
    try:
        return await rag_service.retrieve(
            query=player_action,
            module_id=module.id,
            session_id=session.id,
        )
    except Exception as e:
        logger.warning(f"RAG 检索异常（已忽略）: {e}")
        return ""
