# R1 基础战士、冠军与战斗大师联合验收

2026-10-23。本轮按 `fighter-milestone-execution.md` 的 B03／B04d／B04e 收尾，同时补完 B04b 的反击与指挥官突击入口。基线 `317643a`，仅本地；不部署、不改真人存档、API 配置或数据库结构。

## 结论与签收口径

R1 本轮有限范围验收完成，B01–B04 的本轮交付已闭环，可按顺序进入 B05。后端同生产版本全量 6500 项通过、1 项旧测试的收集时钟夹具失败、9 项 PostgreSQL 环境跳过；修正该测试后相关 32 项通过。全量之后未改后端生产实现，未再次整库运行，不将初次失败改记为全量通过。前端最终 230 文件／2157 项、严格 lint、构建和接口契约通过。

本轮签收的是现有地图、感官和来源模型下的可执行生命周期。下表中有共享简化的能力继续保留 `simplified`；不把有限里程碑通过等同于完整 PHB 规则或完整战士 Goal 通过。奥法骑士的选法与法术依赖仍在 R2／R3，PHB、Xanathar、Tasha 的后续总范围不变。

## 本轮补齐与修复

- 反击、指挥官突击的真人巨武器选择接到已有反应攻击上：保留原命中骰、原武器骰、暴击骰、目标和握持，不重新支付反应或优势骰；只选择原值 1／2 的武器骰，新骰必须接受，附伤另算。AI 保留自动策略。
- 沿用同一 `pending_weapon_dice` 玩家界面。快照与 WebSocket 只向当前操作者提供选项；原反应、护卫、移动、主动攻击未命中和传奇动作的回执随后续选择更新。最后一击结束战斗后，原反应回执也返回最终结果。
- 重放等待中的反应不再额外提交一个战斗版本；移动等待巨武器选择时保留等待状态，不提前刷新成已完成的反击。
- 修复穿脱装备按等级平均公式覆盖存档生命上限的问题。装备仅重算相关属性，原生命上限、当前生命、职业消耗和第二风格保留。HUD 的巨武器说明同步为“可逐骰选择”。

新增 HTTP 验证：`backend/tests/integration/test_reaction_weapon_dice.py`、`test_fighter_equipment_lifecycle.py`。包括部分重掷、暴击、重复及并发提交、提交前失败／提交成功后丢响应、当前控制者交接、私有事件、最后一击，以及护卫 → 反击 → 巨武器 → 双方专注 → 原移动恢复。另验证主动攻击未命中后的反击／护盾和传奇攻击未命中后的反击；普通 AI 原攻击从保存进度继续，不重复请求决策。

## 逐能力证据索引

以下路径的 `I/` 为 `backend/tests/integration/`，`U/` 为 `backend/tests/unit/`。这是与主矩阵 ID 对应的验收索引；最终门禁结果见下一节，文件存在本身不构成通过证据。该索引的 70 个测试模块／1406 项均包含于本次通过的全量结果；没有把重叠的专项重复累加。

| 主矩阵 ID | 本轮签收场景 | 证据 |
| --- | --- | --- |
| F01–F03、C04、BMF01–BMF03 | 冠军／战斗大师从创建到 20 级；七次 ASI；解锁／学习／替换、工具与第二风格持久化；升级只补资源容量差；短休／长休差异；旧请求不重复升级 | I/test_fighter_progression_lifecycle.py；I/test_battle_master_foundation.py；U/test_character_leveling_asi_service.py；U/test_battle_master_learning.py |
| F04 | 战斗附赠动作与探索使用共享活力恢复次数；实际治疗、非法状态、重复请求与休息 | I/test_exploration_second_wind.py；I/test_fighter_advanced_endpoints.py；I/test_fighter_progression_lifecycle.py |
| F05–F06 | 11／20 级额外攻击配合动作如潮实际 6／8 次；前中后启用与动作队列；同回合限次、休息、重放；反应攻击不占攻击动作预算 | I/test_fighter_high_level_acceptance.py；I/test_fighter_advanced_endpoints.py；U/test_fighter_advanced_rules.py；I/test_reaction_weapon_dice.py |
| F07 | 战斗／持续／专注／危险与探索陷阱的失败豁免；两骰只替选中一骰；保存原伤害与父流程；使用／放弃、控制权、刷新与故障恢复 | U/test_indomitable_die_choice.py；I/test_indomitable_concentration.py；I/test_indomitable_hazards.py；I/test_exploration_indomitable.py；I/test_jump_landing_indomitable.py |
| S01、S02、C04 | 射箭仅真实远程武器命中；防御只在穿甲时生效；两种风格顺序互换；穿脱甲盾、重复请求和 GET 不叠加／不恢复生命与资源 | U/test_real_weapon_profiles.py；U/test_fighter_advanced_rules.py；I/test_fighter_equipment_lifecycle.py |
| S03 | 单手决斗与盾牌／另一武器／双手握持；平值加成不随暴击翻倍；原攻击的握持快照不被后续装备变更改写 | U/test_dueling_weapon_style.py；I/test_dueling_weapon_style.py |
| S04 | 普通、准备、借机、反击、指挥官突击共用真实握持及逐骰语义；包含暴击武器骰，不包含其他职业附伤；AI 自动 | U/test_weapon_grip.py；I/test_weapon_grip.py；I/test_weapon_dice_choice.py；I/test_weapon_dice_boundaries.py；I/test_reaction_weapon_dice.py |
| S05 | 护卫在掷攻击骰前选择，盾牌与反应条件；主动／AI／准备／借机／传奇／反击／指挥官的原攻击续行；丢响应与跨操作者 | I/test_protection_style.py；I/test_active_protection.py；I/test_movement_protection.py；I/test_legendary_protection.py；I/test_riposte_protection.py；I/test_commanders_protection.py |
| S06 | 真实副手、武器资格、附赠动作预算与属性伤害；不借额外攻击增加副手次数 | U/test_combat_offhand_attack_service.py；U/test_real_weapon_profiles.py |
| C01、C05 | 3／14／15／20 级重击阈值及高 AC 自动命中；增加武器骰；法术攻击 18／19 排除、20 正常重击 | I/test_fighter_high_level_acceptance.py |
| C02 | 身体检定与先攻的向上取整半熟练，不重复叠加已熟练检定；旧缓存读取不累计、不改生命 | U/test_fighter_advanced_rules.py |
| C03／B04d | 实际力量与冠军等级决定助跑跳远；起跳前地面成本、空中路径、困难落地与中断；刷新重放不重复移动／危险结算 | U/test_combat_jump.py；I/test_combat_jump.py；I/test_airborne_jump_route.py；I/test_jump_landing_indomitable.py |
| C06 | 18 级开始回合恢复；半血阈值、零生命与有效生命上限；相同回合标识不重复恢复 | U/test_fighter_advanced_rules.py；I/test_fighter_advanced_endpoints.py |
| BMF04 | 了解敌人真实比较选定属性；已编写的 NPC 数据、未知属性不编造；一分钟观察、事件中断、当前操作者的私有报告和重放 | I/test_know_your_enemy.py |
| BMF05 | 15 级新先攻且优势骰耗尽时恢复一枚；GET、回合推进不重复恢复 | I/test_battle_master_foundation.py |
| M01 | 精准攻击前宣告／攻击后选择，保留原 d20；普通、准备、借机与重复请求 | U/test_precision_attack.py；U/test_declared_precision.py；I/test_ready_precision.py；I/test_ready_postroll_precision.py；I/test_opportunity_precision.py |
| M02–M03 | 绊摔的命中与体型、豁免；缴械的真实手持物、掉落／拾取、绑定武器保护；优势骰只付一次 | I/test_battle_master_trip.py；I/test_battle_master_disarm.py |
| M04、M10 | 反击只由实际近战未命中触发；指挥官放弃一次攻击并支付附赠动作，受指挥者用反应；跨操作者、原攻击伤害与后续选择；新增巨武器续行 | I/test_battle_master_riposte.py；I/test_character_riposte.py；I/test_active_riposte.py；I/test_commanders_strike.py；I/test_reaction_weapon_dice.py |
| M05、M07、M11／B04e | 威吓／挑衅／扰乱的真实命中与来源；来源回合开始／结束到期、同名来源次序及清理，不误删其他恐惧来源；感官／多来源边界见下表 | I/test_battle_master_menacing.py；I/test_battle_master_goading.py；I/test_battle_master_distracting.py；U/test_combat_source_maneuver_service.py；U/test_menacing_condition_sources.py；U/test_combat_fear_service.py |
| M06 | 推离的体型、豁免、距离、逐格碰撞／危险，保存原命中和资源 | I/test_battle_master_pushing.py；I/test_pushing_indomitable_hazards.py |
| M08–M09 | 横扫的第二目标与原攻击值、独立防御和伤害；招架在抗性前减伤、反应／优势骰一次支付；AI 自动执行 | I/test_battle_master_sweeping.py；I/test_active_sweeping.py；I/test_reaction_sweeping.py；I/test_battle_master_parry.py；I/test_fighter_milestone_regressions.py |
| M12–M13 | 闪避步法实际开始移动才支付、停止即结束；机动攻击同伴半速反应移动、跨操作者、危险与原命中回执 | I/test_battle_master_evasive.py；I/test_battle_master_maneuvering.py；I/test_reaction_maneuvering.py |
| M14–M15 | 佯攻同回合指定目标的下一次攻击及消费；突刺单次近战触及，原攻击结束不遗留；准备／借机与 AI 候选条件 | I/test_battle_master_feinting.py；U/test_lunging_timing.py；I/test_reaction_lunging.py；I/test_ai_battle_master.py |
| M16／B04a／B04e | 振奋受益人保留或替换更小／相等／更大旧临时生命池，正确结束旧来源效果；不叠加、不重掷、不重复扣附赠动作／优势骰；任一视觉或听觉可用 | I/test_rally_recipient_choice.py；I/test_battle_master_rally.py |
| AI／旧存档共用边界 | 已学能力与资源候选、AI 指挥／机动／横扫；恢复旧存档只投影 2014 默认规则、不写回升级版本；不支持的版本拒绝创建 | I/test_ai_battle_master.py；I/test_ai_commanders.py；I/test_ai_maneuvering.py；I/test_ai_sweeping.py；I/test_gameplay_foundation.py |

## 仍保留的共享简化

| 归属 | 已验的边界与后续影响 |
| --- | --- |
| B04d／C03、M06、M13 | 棋盘按 5 尺格表达水平位置；助跑 10 尺，跳远消耗移动力；冠军增加助跑跳远距离。高跳数值仅供资料展示，没有高度轨迹；跳过其他生物和拖拽跳跃明确拒绝。斜向／整格落点是地图表达限制，不能宣称完整高度、攀爬或自由空间规则。扩展高度系统独立规划，不在 R2 偷加地图重构。 |
| B04e／M16、M10、S05、BMF04 | 振奋目前检查双方状态、是否能看见或听见、格子视线与 `blocks_sound`，没有完整的听距／声传播；不同能力仍有各自的感官判断。振奋没有完整复用威吓视线中的黑暗视觉、盲视和真实视觉语义，也没有专门的跨位面感知模型。护卫、观察与机动类入口按各自现有前提验收，不能据此称整个感官系统统一完成。R2 放逐术必须处理不在当前位面的角色资格，不能仅因其仍有旧坐标就可受这些效果影响。 |
| B04e／M05、M07、M11 | 挑衅／威吓记录独立来源及来源回合期限；同名效果按最近仍有效实例取用，较新实例到期后回到较旧实例。扰乱的符合条件“下一次攻击”事件一起消费，不储存多个后续优势。此为项目现有裁定，非宣称覆盖所有同名效果叠加 RAW；通用法术来源结束归 R2。 |
| B04c／F07 | 本轮接通的是现有探索陷阱豁免；模型任意生成的能力检定不会自动变成豁免。没有任意自定义检定／豁免的完整结构化作者系统。 |
| 全阶段 | 真实多人网络、生产 PostgreSQL、线上负载和真实模型调用不在本轮本地签收内。浏览器生产组件与本地 HTTP 集成测试分开表述，不冒充已完成线上端到端试玩。 |

基础规则核对参照 [2014 战士能力](https://www.dndbeyond.com/sources/dnd/basic-rules-2014/classes)和[2014 属性与跳跃](https://www.dndbeyond.com/sources/dnd/basic-rules-2014/using-ability-scores)。战斗大师仍以主矩阵已声明的 PHB2014 审计边界为准，未声称本轮取得付费书籍全文核验。

## 验证记录与复现

证据目录：工作区的 `outputs/fighter-r1-acceptance-20261023/`（仓库外）。

- `backend-collection.log` 收集全部 6510 项；`backend-manifest.json` 保存全部 378 个模块、每模块用例数、无重叠的三个分组及后端 Python 文件 SHA-256。三个进程各自使用独立内存 SQLite；仅分配模块，不筛选测试。最终汇总需核对分组实际收集数与该清单一致、源文件指纹未变。
- `new-final.log`：23 项通过，17.27 秒；后续只增加 AI 原攻击继续的断言，不改生产实现，该断言由最终全量覆盖。
- 保留初次失败：`reaction-gwf-first.log`／`reaction-gwf-existing.log` 的四个测试夹具回合错误；`reaction-gwf-expanded.log` 暴露两处移动等待标志问题；`equipment-first.log` 两个用例发现真实的生命上限覆盖问题；`reaction-equipment-final.log` 一个测试错误复用了护卫专用请求构造器。均未通过删除核心伤害／权限断言掩盖。
- `reaction-gwf-nested.log`：19 项通过，14.82 秒；`reaction-equipment-final.log`：43 项通过、1 个上述构造器错误；修正后 `new-final.log` 通过。各批重叠，不累加为独立覆盖数。
- 最终后端分组：`backend-full-0.log` 为 2072 通过／1 夹具失败／9 跳过，721.45 秒；`backend-full-1.log` 为 2238 通过，716.02 秒；`backend-full-2.log` 为 2190 通过，738.54 秒。合计 6510 项，分组实际数量与收集清单一致。9 项跳过均为未配置 `TEST_MIGRATION_POSTGRES_URL` 的迁移验证。
- 唯一全量失败 `test_receipt_status_is_private_read_only_and_never_replays[stored3-pending]` 在模块收集时生成“刚创建”时间，轮到执行已超过 300 秒 TTL。修正为在用例执行时生成时间；生产过期逻辑和过期断言保留。`final-recheck.log` 的回执恢复及本批两个新文件共 32 项通过，19.62 秒。全量后的后端唯一变更是该测试文件，未再整库重跑；不能称“6510 项一次全绿”。
- 最终前端 `frontend-final.log`：230 文件／2157 项通过，106.26 秒；完整运行包含最后的 HUD 文案修改。首轮 `frontend-full.log` 同样 2157 项通过；两轮不累加。测试仍有既存 React act／key 控制台提示，没有测试失败，未在此批扩展修复。
- `frontend-lint.log` 严格 lint 通过；`frontend-build.log` 构建通过，11.63 秒；`openapi.log` 113 个路径，`frontend-types.log` 类型同步通过，两个契约产物均无 Git 差异。构建记录包含插件耗时提示。
- `verification-summary.json` 保存最终摘要与 SHA-256；核对全量前后生产 Python 文件均未改变，唯一后端差异为上述测试夹具；前端最终版本另存指纹。源码 diff 检查通过。

## 下一阶段的固定入口

主矩阵已更新本轮 R1 验收范围；后续先 B05 驱散魔法，再 B06 放逐术，再 B07 的 0–4 环法师目录／来源审计与执行批次。每批写清输入、状态结束、资源、重复请求、操作者和原回执，再编码。不把两个法术等同于完整奥法骑士；B08／B09 与原完整战士 Goal 仍未完成。
