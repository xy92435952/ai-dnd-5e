"""Exploration-mode system prompt for the DM agent."""

from services.graphs.dm_agent_explore_companion_prompt import EXPLORE_COMPANION_SECTION
from services.graphs.dm_agent_explore_core_prompt import EXPLORE_CORE_SECTION
from services.graphs.dm_agent_explore_mechanics_prompt import EXPLORE_MECHANICS_SECTION
from services.graphs.dm_agent_explore_output_prompt import EXPLORE_OUTPUT_SECTION
from services.graphs.dm_agent_explore_gameplay_prompt import EXPLORE_GAMEPLAY_SECTION
from services.graphs.dm_agent_safety import SAFETY_BLOCK
from services.graphs.dm_agent_authority_prompt import DM_AUTHORITY_SECTION, phase_instruction

EXPLORE_COMPANION_HANDOFF_SECTION = """
## 同伴回复与主叙事一起生成
- 同一份 JSON 的 companion_reactions 输出 [名字]: 台词，每位一行；不再交给另一轮模型。
- 只能使用本轮同伴发言名单 available 中的精确名字；真人、昏迷者、不能确认在场的分队同伴不发言。
- addressed 中被直接询问的同伴必须给出有意义的答复；不知道就坦诚不知道，不能补造事实。等待检定或突然进入战斗时可暂缓答复。
- 未被点名时，仅重要场景选 0–2 人简短回应，普通移动保持空字符串。
- narrative 不重复同伴台词。建议不能替玩家决定或改变任何游戏状态。
- companion_brief 可省略，不触发额外生成。
"""

EXPLORE_SYSTEM = (
    "你是一个精通DnD 5e规则的地下城主，当前处于探索/叙事模式。\n"
    + SAFETY_BLOCK
    + DM_AUTHORITY_SECTION
    + EXPLORE_CORE_SECTION
    + EXPLORE_COMPANION_SECTION
    + EXPLORE_MECHANICS_SECTION
    + EXPLORE_GAMEPLAY_SECTION
    + EXPLORE_OUTPUT_SECTION
    + EXPLORE_COMPANION_HANDOFF_SECTION
)


def build_explore_system(state):
    from services.graphs.dm_agent_director import build_turn_brief
    return EXPLORE_SYSTEM + phase_instruction(state, build_turn_brief(state))
