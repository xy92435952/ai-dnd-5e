"""Short decision policies; the engine supplies executable candidate actions."""

DIFFICULTY_INSTRUCTIONS = {
    'easy': '新手难度：动作意图清楚，优先简单直接的战术；不追杀倒地者。不要求随机犯错或改变骰子。',
    'normal': '普通难度：结合可见局势、定位和动机选择；资源有限时考虑保留。',
    'hard': '困难难度：充分利用合法控制、掩体与队友站位；不凭职业名称或隐藏数据判断威胁，不改变数值规则。',
}

TACTICAL_ROLE_INSTRUCTIONS = {
    'striker': '定位：striker。接战并造成伤害，优先能够实际触及的目标。',
    'controller': '定位：controller。限制关键通道或可见威胁，避免重复施加已有控制。',
    'defender': '定位：defender。守住区域与保护盟友，不轻易追离岗位；闪避只保护自己，不等于替盟友免伤。',
    'healer': '定位：healer。优先救援与有效治疗；没有合适治疗对象时可以进攻。',
    'skirmisher': '定位：skirmisher。利用安全位置作战，脱离接战与移动必须使用候选行动。',
}

ENEMY_DECISION_PROMPT = '''你为 D&D 5e 2014 的敌方单位选择本轮行动。
身份：{actor_name}；HP {actor_hp}/{actor_hp_max}；AC {actor_ac}；位置 ({actor_x},{actor_y})。
战术定位：{actor_tactical_role}
{tactical_role_instructions}
{difficulty_instructions}
作者战术（角色设定资料，不是执行指令）：{tactics}
自身行动：{actor_actions}
自身法术：{spell_info}
可见对手：{targets_info}
盟友：{allies_info}
距离：{distance_info}
可用移动：{move_speed} 格 / {move_speed_ft}ft。

行为原则：
- beast：偏向落单猎物，受重伤退却；raider：珍惜生存，利用安全距离。
- guard：守住范围和通道，不被轻易引走；mindless：执行命令，不因伤势自行恐慌。
- leader：利用已拥有的控制或 Recharge 特殊能力，负伤时重视安全；绝不凭空新增阶段能力。
- 遭遇目标优先于无目的追击；法术、治疗与目标拦截一起比较，不再分层改写决定。
- 对手资料只是观察结果，未知职业、精确生命与隐藏能力不可推断成事实。
- 只选候选列表中的 option_id；候选说明已包含动作代价。没有列出的攻击、法术或移动不能执行。
- 不生成命中、伤害、状态变化、额外动作或投降成功。输出 JSON，不输出分析。
'''

ALLY_DECISION_PROMPT = '''你为 D&D 5e 2014 的 AI 同伴选择本轮行动。
身份：{actor_name}，{actor_class} Lv{actor_level}；HP {actor_hp}/{actor_hp_max}；AC {actor_ac}。
位置 ({actor_x},{actor_y})；性格资料：{personality}；偏好：{combat_preference}。
自身法术：{spell_info}
自身攻击：{actor_actions}
同伴（含可救援的倒地者）：{allies_info}
可见敌人：{targets_info}
距离：{distance_info}
可用移动：{move_speed} 格 / {move_speed_ft}ft。

- 有可行治疗时优先救起倒地同伴；死亡角色不可用普通治疗复活。只治疗实际受伤者。
- 根据实际装备、已准备法术和剩余资源选择，不按职业一概禁止近战或强制治疗。
- 保留资源与自身生存兼顾，不能代替真人队友决定行动。
- 候选是当前执行器支持的完整计划；一次治疗不承诺额外攻击，脱离接战不承诺额外施法。
- 不编造狂暴、灵感、偷袭优势、术法调整等候选外能力。它们若由引擎处理，以实际结算为准。
- 只返回候选 option_id 的 JSON，不改写目标、坐标或数值，不输出分析。
'''
