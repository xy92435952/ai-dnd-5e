import asyncio
import logging

from config import settings
from services.dm_timing import timed_stage


logger = logging.getLogger(__name__)


OPENING_PROMPT = """你是一位经验丰富的 DnD 5e 地下城主，现在要为一场新冒险生成开场白。

## 你拥有的信息
- 模组名称：{module_name}
- 世界观/背景设定：{setting}
- 基调：{tone}
- 第一个场景的描述：{first_scene_desc}

## 开场白要求
1. **绝对不能剧透**——不要透露主线剧情走向、Boss身份、关键NPC的秘密、任何悬念的答案
2. **营造悬念**——用感官细节（异常的气味、远处的声响、不自然的沉寂）暗示"有什么不对劲"
3. **建立氛围**——让玩家感受到冒险的世界观基调（阴森/奇幻/史诗/诡异）
4. **引导行动**——结尾自然地让玩家产生"我想往前探索"的冲动，但不要直接列出选项
5. **第二人称叙述**——"你踏入..."、"你注意到..."
6. **200-300字**，中文，沉浸式文学风格
7. 不要使用 Markdown 格式，纯文本即可

直接输出开场白文本，不要有任何前缀、解释或标签。"""


@timed_stage('opening')
async def generate_opening(parsed: dict, raw_scene: str, dm_style: str | None = None) -> str:
    """Generate a spoiler-safe opening scene. Fall back to the raw scene on LLM failure."""
    try:
        from services.llm import get_llm
        from services.dm_styles import get_dm_style
        from langchain_core.messages import HumanMessage, SystemMessage

        llm = get_llm(temperature=0.85, max_tokens=600)
        style = get_dm_style(dm_style)
        prompt = OPENING_PROMPT.format(
            module_name=parsed.get("name", "未知模组"),
            setting=parsed.get("setting", "一个神秘的奇幻世界"),
            tone=f"{parsed.get('tone', '冒险')}；DM风格：{style.label} - {style.prompt}",
            first_scene_desc=raw_scene or "冒险的起点",
        )
        resp = await asyncio.wait_for(llm.ainvoke([
            SystemMessage(content="你是一位经验丰富的 DnD 5e 地下城主，擅长用沉浸式的文学语言描述场景。"),
            HumanMessage(content=prompt),
        ]), timeout=max(0.1, settings.opening_timeout_seconds))
        text = resp.content.strip()
        if len(text) > 30:
            return text
    except Exception as exc:
        logger.warning("开场白生成失败，使用原始场景描述: %s", exc)

    return raw_scene or f"你站在{parsed.get('setting', '一个神秘的地方')}的入口处。冒险即将开始。"


STARTER_BEACON_OPENING_CHOICES: list[dict[str, str]] = [
    {
        "text": "向艾拉询问灯塔熄灭前后的细节，并借用她的风灯或细绳",
        "intent": "dialogue",
    },
    {
        "text": "顺着石阶登上灯塔主门，查明塔内灯火熄灭的原因",
        "intent": "explore",
    },
    {
        "text": "沿着海岸小径绕向侧窗与岸钟信号台，看看能否先给返乡船发信号",
        "intent": "explore",
    },
]


def build_opening_choices(parsed: dict | None, location_graph: dict | None = None) -> list[dict[str, str]]:
    """Build spoiler-safe opening choices without an extra LLM round-trip."""
    parsed = parsed or {}
    authored = parsed.get("opening_choices")
    if isinstance(authored, list) and authored:
        normalized = []
        for item in authored[:4]:
            if isinstance(item, str) and item.strip():
                normalized.append({"text": item.strip()})
            elif isinstance(item, dict) and str(item.get("text") or "").strip():
                choice = {"text": str(item["text"]).strip()}
                if item.get("intent"):
                    choice["intent"] = str(item["intent"]).strip()
                normalized.append(choice)
        if normalized:
            return normalized

    starter = parsed.get("starter_template")
    if isinstance(starter, dict) and starter.get("id") == "the-last-beacon":
        return [dict(item) for item in STARTER_BEACON_OPENING_CHOICES]

    choices: list[dict[str, str]] = [
        {"text": "仔细观察四周环境，留意可疑的线索与可见去路", "intent": "explore"},
    ]
    nodes = (location_graph or {}).get("nodes") if isinstance(location_graph, dict) else None
    edges = (location_graph or {}).get("edges") if isinstance(location_graph, dict) else None
    current_id = (location_graph or {}).get("current_location_id") if isinstance(location_graph, dict) else None
    if isinstance(nodes, list) and isinstance(edges, list) and current_id:
        names_by_id = {
            str(n.get("id")): str(n.get("name") or "").strip()
            for n in nodes
            if isinstance(n, dict) and n.get("id")
        }
        for edge in edges:
            if not isinstance(edge, dict):
                continue
            if str(edge.get("from")) == str(current_id):
                dest_name = names_by_id.get(str(edge.get("to") or ""))
                if dest_name:
                    choices.append({"text": f"前往「{dest_name}」查看情况", "intent": "explore"})
                    break
    choices.append({"text": "与附近能见到的人搭话，打听当前局势", "intent": "dialogue"})
    return choices[:3]
