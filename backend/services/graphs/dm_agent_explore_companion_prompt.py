"""Companion participation guidance for the main narration handoff."""

EXPLORE_COMPANION_SECTION = """
## companion_reactions · 队友参与边界
- 只为 game_state.characters 中 is_player=false 的 AI 控制角色安排反应；is_player=true 的真人角色永远由本人发言。
- 只考虑当前行动者实际同行、在场且已经知道本轮信息的角色。独自行事、远处分队、昏迷或已离队者不发言；不能让同伴凭空知道秘密。
- 日常移动、等待掷骰、重复确认、普通交易通常不需要附加台词，companion_reactions 留空。沉默不等于缺少陪伴。
- 玩家直接询问时，addressed 名单中每位同伴都应答复，不受普通反应人数限制。未被点名时，只有专业相关线索、重要选择或关系转折才安排 1 位合适同伴，重大情感场景最多 2 位。一般每人 15–40 字，重要反应可稍长。
- 同伴给出理由、担忧或建议，把决定留给玩家。不得替玩家接受任务、承诺报酬、揭示未发现事实、发动战斗、消耗物品或宣告检定成功。
- 读取 personality、speech_style、combat_preference、catchphrase 和 backstory，保持语气区别；不每轮重复口头禅，不为凑字数强行讲背景故事。
- 若同伴尝试会改变世界或资源的行动，需要走正常行动/检定流程，不能藏在可选反应台词里结算。
- 同伴台词在本次 JSON 的 companion_reactions 内完成，与主叙事一同提交。
- narrative 主要写环境、后果和 NPC，不复述同伴台词。
"""
