# 战士专项：当前能力矩阵与顺序执行清单

最新工具状态：E00-4b第二十七批（总第四十六批）：巢穴单次攻击共用已付boss父链，新增掷骰前护卫与原来源快照，护盾/吸收、嵌套反制、专注及放逐返场恢复，巢穴轮次不误扣传奇次数；旧传奇无kind帧兼容。最终相关3文件123通过（含扩展专项68，较上批增加41），前端5文件161、strict lint/build/OpenAPI123/types通过；桌面/390px重启、503刷新同请求重试/冷读通过。反击/反伤/指挥官等父链待续，502整页提示仍待优化。M34/82、E active、完整0/135，仅本地。

2026-10-30当前状态：C已完成，本地提交7ae65ea，放逐目录simplified。D/B07审计交付完成：PHB132/XGE45/TCE15、现有45+1条执行链、192行估算/依赖和12项学习约束落表，相关47项通过；详见[B07签收报告](eldritch-spell-b07-audit.md)。本地提交后切换E00；E需逐项实现/验收135项及学习/替换，F/G随E退出顺延，完整战士尚未完成。

2026-10-23，用户确认按 R0 → R1 → R2 → R3 执行。审计代码基线 `9007638`（实现等同 `e24342f`）。本页是当前有效清单；历史 K 系列记录保留作证据，不再按其最后一行自动扩展工作。

原完整战士 Goal 的必交项和 PHB／Xanathar／Tasha 总范围不变。本页内部里程碑不替代总目标。A1/A2、B1–B4及C已本地有限签收，D审计完成后依序E→F→G；完整战士尚未完成。见[返场签收表](banishment-b4-acceptance.md)；下方paused记录仅对应历史状态。

2026-10-26排期复核：近期目标窗口及后续顺序见[总进度与滚动排期](dnd-complete-experience-program.md#2026-10-26-汇总与滚动排期)。11/05先完成B07缺口审计后重估R3日期；原完成条件不变，不因目标日期提前关闭里程碑。

## 顺序与退出条件

| 里程碑 | 状态 | 退出条件 |
| --- | --- | --- |
| R0 盘点与基线 | 已完成 | 本页逐能力矩阵、有限阻塞清单、同版本全量回归报告；失败也须如实记录。R0 不以实现全部缺口为前提 |
| R1 基础／冠军／战斗大师 | 本轮有限验收完成，简化保留 | B01–B04 完成；逐能力记录通过证据及仍依赖的共享边界。未解决的规则偏差不得标完整 |
| R2 公共法术依赖 | 进行中；B05/B06及C已验收，B07/D审计已交付，E实现待完成 | 按B05、B06、B07固定批次及总表A1–G子Goal推进；未改变规则边界与完整战士退出条件 |
| R3 奥法骑士／战士整体 | 等待 R2 | B08、B09 通过；矩阵全部必交项有证据、剩余简化明确且不冒充 RAW；才评定是否满足原 Goal |

所有阶段仅本地，不部署、不改真人存档、不改 API 配置。新发现的问题先归入以下现有编号；需要新的共享系统时列明影响和归属，不直接追加到正在执行的法术批次。

## 阅读矩阵

- `已有实现，待签收`：已找到真实执行器和测试，尚未取得本轮完整生命周期证据；不是“未实现”，也不是“已完成”。
- `存在缺口`：已能指明未接入入口或未完成依赖。
- 表中代码／测试路径以仓库根为基准；`S/` = `backend/services/`，`I/` = `backend/tests/integration/`，`U/` = `backend/tests/unit/`，`F/` = `frontend/src/`。测试文件存在不自动等于通过；本轮结果见下方报告。
- 规则来源：基础／冠军按 [2014 Basic Rules](https://www.dndbeyond.com/sources/dnd/basic-rules-2014/classes)；战斗大师按 PHB2014 战士章节及项目既有实现审计，[官方介绍](https://www.dndbeyond.com/posts/641-fighter-101-battle-master)只核对能力构成；奥法骑士另参照[官方介绍](https://www.dndbeyond.com/posts/874-fighter-101-eldritch-knight)与[2014 勘误](https://www.dndbeyond.com/sources/dnd/sae/players-handbook-2014)。本次未取得付费 PHB 全文，不将介绍文章标为全部规则正文已核验。

本轮 R1 已完成有限范围联合验收，逐能力场景、70 个测试模块及共享简化详见[联合验收报告](fighter-r1-acceptance.md)。这不等于完整战士 Goal 或所有 RAW 规则实现；后端初次全量的夹具失败和最终复验均保留。

## 基础职业与冠军

每项均需核验实际等级、合法操作者、旧缓存读取；有资源的能力需核验使用／休息／重复请求，不通过模型修改数学结果。

| ID／能力／等级 | 玩家入口与生命周期 | 实现／现有证据 | 当前判断 |
| --- | --- | --- | --- |
| F01 生命、熟练与装备，1–20 | 建角、升级、角色面板；生命骰和属性成长不能免费恢复消耗 | S/dnd_character_rules.py、S/character_leveling_service.py；I/test_character_leveling_progression_endpoints.py、I/test_fighter_progression_lifecycle.py | R1冠军／战斗大师1→20与穿脱装备生命周期通过；奥法骑士仍归R3 |
| F02 子职业选择，3 | 创建／升级选择，持久保存；不得借升级重新选择既定子职业 | S/dnd_subclass_progression.py；I/test_character_progression_endpoints.py | R1创建／升级选择、不可重选与持久化通过 |
| F03 属性提升，4/6/8/12/14/16/19 | 升级表单，属性上限／专长互斥；重复请求不重复成长 | S/character_leveling_service.py；U/test_character_leveling_asi_service.py、I/test_earned_progression.py | R1七次ASI、属性上限／专长互斥与升级重放通过 |
| F04 活力恢复，1 | 战斗技能栏／探索背包；附赠动作／每次休息间一次／真实治疗 | S/combat_class_feature_service.py、S/character_rest_resources.py、backend/api/character_features.py；I/test_exploration_second_wind.py；F/components/inventory/SecondWindPanel.jsx | B02及R1联合通过；战斗与探索共享次数 |
| F05 动作如潮，2/17 | 技能栏；额外动作队列／每回合限次／短休恢复 | S/combat_class_feature_service.py、S/combat_turn_state_service.py；I/test_fighter_advanced_endpoints.py、I/test_fighter_high_level_acceptance.py | R1高等级实际动作、启用时机、同回合限次与休息通过 |
| F06 额外攻击，5/11/20 | 普通攻击动作预算；附赠／借机攻击不套用本人攻击动作次数 | S/combat_attack_roll_service.py、S/combat_turn_state_service.py；U/test_fighter_advanced_rules.py、I/test_fighter_high_level_acceptance.py | R1实际6／8次攻击及反应／副手预算隔离通过 |
| F07 不屈，9/13/17 | 失败豁免待选；保存原骰、替骰选择、父流程／长休恢复 | S/indomitable_service.py、S/exploration_indomitable_service.py；U/test_indomitable_die_choice.py、I/test_indomitable_concentration.py、I/test_indomitable_hazards.py、I/test_exploration_indomitable.py | R1现有战斗豁免与探索陷阱通过；任意模型检定不自动转为豁免 |
| S01 射箭，1／冠军10 | 风格选择；实际远程武器命中加值 | S/combat_weapon_profile_service.py、S/fighting_style_service.py；U/test_real_weapon_profiles.py | R1真实武器条件与第二风格组合通过 |
| S02 防御，1／冠军10 | 风格选择／换甲；实际穿甲时有效 | S/fighting_style_service.py、S/dnd_character_rules.py；U/test_fighter_advanced_rules.py | R1穿脱甲盾、第二风格及旧生命上限保存通过 |
| S03 决斗，1／冠军10 | 单手实际武器／盾／空手条件；平值伤害不随暴击翻倍 | S/combat_weapon_profile_service.py；U/test_dueling_weapon_style.py、I/test_dueling_weapon_style.py | R1单手／盾／其他武器、握持快照与暴击通过 |
| S04 巨武器战斗，1／冠军10 | 真实双手握持；仅武器伤害骰重掷，不重掷所有附伤 | S/combat_weapon_dice_choice_service.py、S/combat_weapon_profile_service.py；I/test_weapon_dice_choice.py、I/test_weapon_dice_boundaries.py | R1普通／准备／借机／反击／指挥官突击逐骰选择通过；AI自动 |
| S05 护卫，1／冠军10 | 攻击掷骰前由护卫者选择／消耗反应；护盾丢失可放弃恢复原攻击 | S/combat_protection_service.py、S/combat_active_protection_service.py；I/test_protection_style.py、I/test_active_protection.py、I/test_commanders_protection.py | R1各已接攻击入口的掷骰前选择与续行通过；感官简化保留B04e |
| S06 双武器战斗，1／冠军10 | 副手攻击按钮／附赠动作；保留武器与属性来源 | S/combat_offhand_attack_service.py、S/fighting_style_service.py；U/test_real_weapon_profiles.py | R1真实副手、附赠动作和属性伤害通过 |
| C01 精通重击，3 | 武器攻击自动处理阈值；法术攻击仍使用自身阈值 | S/dnd_subclass_effects.py、S/combat_attack_roll_service.py、S/combat_spell_prepare_service.py；I/test_fighter_high_level_acceptance.py | R1等级阈值、高AC命中及法术攻击排除通过 |
| C02 卓越运动家，7 | 身体检定／先攻；不与已有熟练重复叠加 | S/dnd_subclass_effects.py；U/test_fighter_advanced_rules.py | R1半熟练、已有熟练排除与旧缓存读取通过 |
| C03 卓越运动家跳远，7 | 棋盘跳远预览／实际移动／中断落地 | S/combat_jump_service.py；U/test_combat_jump.py、I/test_airborne_jump_route.py、I/test_jump_landing_indomitable.py | R1现有跳远入口通过；二维／整格／拖拽限制保留B04d |
| C04 第二风格，10 | 创建／升级独立选择／休息保留／与第一风格去重 | S/subclass_choice_service.py、S/fighting_style_service.py；U/test_fighter_advanced_rules.py | R1独立选择、去重、装备变化与休息保存通过 |
| C05 高等重击，15 | 依实际子职业等级刷新武器重击阈值 | S/dnd_subclass_effects.py；I/test_fighter_high_level_acceptance.py | R1高等级阈值、额外武器骰及法术攻击排除通过 |
| C06 生存者，18 | 回合开始按生命状态恢复；同回合刷新不重复治疗 | S/combat_death_save_service.py；U/test_fighter_advanced_rules.py、I/test_fighter_advanced_endpoints.py | R1半血／零生命／有效上限及同回合不重复恢复通过 |

## 战斗大师

本节来源 PHB2014；全部战技共享已学列表、真实职业等级、优势骰成长、每次攻击战技互斥、短／长休恢复及当前控制者校验。普通攻击、借机、准备、AI 入口的共用恢复证据复用，不逐招重新发明状态机。

| ID／能力／等级 | 入口／状态结束 | 实现／现有证据 | 当前判断 |
| --- | --- | --- | --- |
| BMF01 战技学习与替换，3/7/10/15 | 建角／升级、有限已学列表；旧回执不改变选择 | S/battle_master_service.py、S/character_leveling_service.py；U/test_battle_master_learning.py、I/test_battle_master_foundation.py | R1完整成长、有限学习／替换与原请求重放通过 |
| BMF02 优势骰容量／骰型，3/7/10/15/18 | 使用真实成长骰；短休恢复、升级仅增容量差 | S/dnd_subclass_effects.py、S/character_rest_resources.py；U/test_battle_master_foundation.py | R1容量／骰型成长、升级只增差额与休息通过 |
| BMF03 战争学徒，3 | 工匠工具选择，真实熟练与休息持久化 | S/battle_master_service.py、S/subclass_choice_service.py；I/test_battle_master_foundation.py | R1工匠工具真实熟练、解锁及持久化通过 |
| BMF04 了解敌人，7 | 背包观察面板；世界时间、可中断观察、私有报告 | S/know_your_enemy_service.py；I/test_know_your_enemy.py；F/components/inventory/BattleMasterObservationPanel.jsx | R1编写数据来源、未知不编造、观察中断和私有报告通过；感官边界保留 |
| BMF05 百折不挠，15 | 新先攻且资源耗尽时恢复；GET／回合推进不恢复 | S/battle_master_service.py；I/test_battle_master_foundation.py | R1新先攻恢复及GET／回合推进不恢复通过 |
| M01 精准攻击，3+ | 攻击前／检定后选择，沿用原 d20 | S/combat_precision_attack_service.py；U/test_precision_attack.py、I/test_ready_postroll_precision.py | R1当前入口、资源与恢复联合验收通过；适用共享边界见报告 |
| M02 绊摔，3+ | 命中后豁免与倒地／体型条件 | S/combat_hit_maneuver_service.py；I/test_battle_master_trip.py | R1当前入口、资源与恢复联合验收通过；适用共享边界见报告 |
| M03 缴械，3+ | 命中后选手持物品，真实掉落、拾取／绑定保护 | S/combat_disarm_service.py；I/test_battle_master_disarm.py | R1当前入口、资源与恢复联合验收通过；适用共享边界见报告 |
| M04 反击，3+ | 敌方近战未命中后反应攻击；结束返回父攻击 | S/combat_riposte_service.py；I/test_battle_master_riposte.py、I/test_active_riposte.py | R1实际未命中触发、嵌套续行及逐骰巨武器通过 |
| M05 威吓，3+ | 命中后恐惧豁免，来源到期／免疫 | S/combat_hit_maneuver_service.py；I/test_battle_master_menacing.py | R1命中、恐惧来源与到期通过；感官／同名多来源保留B04e |
| M06 推离，3+ | 命中后豁免／距离选择，逐格移动与危险 | S/combat_pushing_service.py；I/test_battle_master_pushing.py | R1豁免、逐格移动／碰撞／危险通过；二维边界保留B04d |
| M07 挑衅，3+ | 命中后豁免，按攻击目标决定劣势／来源到期 | S/combat_hit_maneuver_service.py；I/test_battle_master_goading.py | R1目标劣势与来源到期通过；同名多来源裁定保留B04e |
| M08 横扫，3+ | 原命中后选择邻近第二目标／独立防御与伤害 | S/combat_active_sweeping_service.py；I/test_battle_master_sweeping.py、I/test_reaction_sweeping.py | R1当前入口、资源与恢复联合验收通过；适用共享边界见报告 |
| M09 招架，3+ | 近战受伤前反应选择，原始伤害减免／抗性 | S/combat_parry_service.py；I/test_battle_master_parry.py | R1当前入口、资源与恢复联合验收通过；适用共享边界见报告 |
| M10 指挥官突击，3+ | 放弃一次攻击＋附赠动作；同伴反应攻击 | S/combat_commanders_service.py；I/test_commanders_strike.py | R1原攻击预算、跨操作者与逐骰巨武器续行通过 |
| M11 扰乱，3+ | 命中附伤／他人下一次攻击优势／来源回合到期 | S/combat_distracting_service.py；I/test_battle_master_distracting.py | R1下一次攻击消费与来源到期通过；同名多来源裁定保留B04e |
| M12 闪避步法，3+ | 发起实际移动时使用／停止移动结束；预览不消费 | S/combat_evasive_service.py；I/test_battle_master_evasive.py | R1当前入口、资源与恢复联合验收通过；适用共享边界见报告 |
| M13 机动攻击，3+ | 命中后同伴反应半速移动／跨操作者接续 | S/combat_maneuvering_service.py；I/test_battle_master_maneuvering.py、I/test_reaction_maneuvering.py | R1当前入口、资源与恢复联合验收通过；适用共享边界见报告 |
| M14 佯攻，3+ | 附赠动作／指定目标／本回合下一次攻击后消费 | S/combat_feinting_service.py；I/test_battle_master_feinting.py | R1当前入口、资源与恢复联合验收通过；适用共享边界见报告 |
| M15 突刺，3+ | 单次近战攻击触及，原攻击结束后不遗留 | S/combat_attack_maneuver_service.py；U/test_lunging_timing.py、I/test_reaction_lunging.py | R1当前入口、资源与恢复联合验收通过；适用共享边界见报告 |
| M16 振奋，3+ | 附赠动作／同伴临时生命池，短休恢复骰而不叠池 | S/combat_rally_choice_service.py；I/test_battle_master_rally.py、I/test_rally_recipient_choice.py | R1临时生命受益人选择及旧来源状态通过；感官边界保留B04e |

## 奥法骑士

本节来源 PHB2014 与上述2014勘误。法术执行依赖单列在 R2；实现职业选择框架不等于完整法术体验。

| ID／能力／等级 | 入口／生命周期 | 实现／现有证据 | 当前判断 |
| --- | --- | --- | --- |
| E01 施法成长，3–20 | 建角／升级；独立法术位、INT、已知数量，长休恢复 | S/third_caster_service.py；I/test_third_caster_endpoints.py | 有实现；B07/B08 待完整路线 |
| E02 学派／替换，3/8/14/20例外 | 原不限学派槽身份随法术替换保留，不能借升级挪槽 | S/third_caster_learning_service.py；U/test_third_caster_learning.py | 有实现；B07 目录不足，含扩展来源混用待清点 |
| E03 武器绑定，3 | 背包仪式／替换／休息安排／召回；真实物品、位面、空手与附赠动作 | S/weapon_bond_service.py；I/test_weapon_bond_endpoints.py；F/components/inventory/WeaponBondPanel.jsx | 已有实现，待 B08 |
| E04 战争魔法，7 | 动作戏法完成后一次附赠武器攻击；旧请求不能重复授予 | S/eldritch_knight_service.py；I/test_third_caster_endpoints.py | 已有实现，待 B08 |
| E05 奥能打击，10 | 武器命中按施法者记录，对其后续法术豁免消费／到期 | S/eldritch_knight_service.py；U/test_eldritch_knight_features.py、I/test_third_caster_endpoints.py | 已有实现；新增法术须复用，待 B05–B08 |
| E06 奥能冲锋，15 | 动作如潮后选择落点；免费瞬移、落点危险、原回执 | S/arcane_charge_service.py；I/test_fighter_advanced_endpoints.py、I/test_arcane_charge_indomitable.py | 已有实现，待 B08 |
| E07 高等战争魔法，18 | 动作法术完成后附赠攻击；不重复攻击动作预算 | S/eldritch_knight_service.py；U/test_eldritch_knight_features.py、I/test_third_caster_endpoints.py | 已有实现，待 B08 |

## 固定阻塞清单

| 编号／归属 | 缺口与有限交付 | 完成判据 | 状态 |
| --- | --- | --- | --- |
| B01／R1 | 当前版本综合回归失败；先按根因聚类，不逐失败新增专项 | 每组有根因、修复／复验；同版本相关测试全部通过；保留首轮原始失败 | 本批完成；最终后端6417通过／9环境跳过，前端2149通过 |
| B02／R1 | 活力恢复仅有战斗内入口 | 探索入口可用，真实生命／次数持久化；休息恢复、非法状态拒绝、丢响应重试、当前操作者校验和前端恢复有证据 | 本批完成；17项HTTP、生产组件恢复及全量门禁通过 |
| B03／R1 | 冠军／战斗大师完整成长及基础闭环证据不齐 | 1→20两条真实HTTP路线覆盖能力解锁、战士额外ASI、升级不免费恢复、短／长休差异、第二风格／战技／工具保存；关键能力实际使用与重连 | 本轮完成；两条成长路线、逐能力索引与装备生命周期通过，见联合验收报告 |
| B04／R1 | 已有简化与缺入口的归属未固定 | 逐项确认：二维跳跃／拖拽、临时HP选池、自动巨武器重掷、非战斗不屈、感官与同名多来源；列出证据、处理方式及是否阻碍完整性，不将“已声明”当“已实现” | 本轮a–e联合验收完成；补齐反击／指挥官巨武器，二维与感官／多来源简化明确保留 |
| B05／R2.1 | 驱散魔法执行器 | 按法术来源逐个判定／真实环级、未知旧来源、施法属性检定、仅结束目标上的效果；费用、刷新、并发、操作者与前端入口 | 战场生物范围验收通过，仍simplified；物体／独立场景魔法／战外及独立来源计时边界保留，见[专项记录](dispel-magic-b05.md) |
| B06／R2.2 | 放逐术生命周期与施法接入 | 本位面／异位面、持续专注、完整时限、升环目标、返回位置／结束战斗／原请求恢复与权限 | B06a及A1/A2/B1–B4已有限签收；[同版本证据](banishment-b4-acceptance.md)。C整体体验仍待验，目录unsupported |
| B07／R2.3 | 合法选法覆盖不足及来源不清 | 先固化0–4环法师法术缺口与版本清单，再分批实现；Hold Person目录缺项；不能只添加菜单占位 | 待目录审计；不得把两项法术当作全部依赖 |
| B08／R3 | 奥法骑士完整成长及依赖联合验收 | 1→20学习／替换／例外槽／消耗后升级／绑定武器／战争魔法／奥能打击／冲锋／长休与重放 | 等待 R2 |
| B09／R3 | 本次增量缺最终玩家流程验证 | 本地桌面／窄屏、两名操作者交接／断线续行、单人／AI；最终后端／前端／lint／构建／契约，逐能力签收并列明未验证环境 | 等待 R1/R2；线上及真实模型不冒充已验证 |

R0目录实测：共有101项法术，64简化／6叙事／31未支持；奥法骑士可执行的防护／塑能候选（包含现有扩展来源）一至四环分别6/2/3/1。各等级“最少受限学派名额”有数量候选，但20级把全部13个已知法术都选为受限学派时，目前总共只有12个可执行候选。这纠正了历史文档“中等级必然耗尽”的笼统描述；候选数量足够仍不等于完整PHB目录或每条替换路线已验。Absorb Elements来自扩展书，不能被计成PHB新增覆盖。

### B04 已确认边界（固定子项，不自动扩展整个共享系统）

| 子项 | 当前代码证据 | 处理与验收边界 |
| --- | --- | --- |
| B04a 临时生命选择 | `combat_rally_choice_service`保存双方身份、新旧池和原振奋回执 | 受益人可保留／替换较小、相等或较大旧池；保留原来源／持续状态，替换结束旧池效果；AI默认保留较高池。已通过本批专项 |
| B04b 巨武器重掷选择 | `combat_weapon_dice_choice_service`保存原武器骰与逐骰选择 | 普通／准备／借机包含暴击武器骰，仅原1/2可重掷且采用新值；AI自动策略保持。本轮已补齐反击／指挥官突击的真人逐骰选择、原回执与嵌套续行；AI保持自动 |
| B04c 探索不屈 | `exploration_indomitable_service`保存原陷阱豁免、伤害和后续状态 | 已接现有探索陷阱入口：可保留／使用不屈，继续伤害或羽落术；共享次数／长休、当前控制者和原回执。任意模型能力检定不在本批范围 |
| B04d 二维跳跃 | `combat_jump_service`明确拒绝拖拽跳远及无法确认高度的生物跨越；按5尺格取落点 | 记录为地图表达边界，完整高度／攀爬系统单列后续依赖；冠军增加跳远距离必须在现有地图正确生效，不能声称全套空间规则完整 |
| B04e 感官／多来源 | 振奋按双方状态、遮挡／声音阻隔判断；同名挑衅等已有项目裁定 | 本轮已逐能力列明实际依赖并验收；感官模型差异、跨位面感知和同名多来源裁定继续保留simplified，R2放逐不得忽略其影响 |

### R1 后续执行顺序与验收场景

本批 B01/B02 的全量门禁通过后，先完成 B04a → B04b → B04c，再做 B03/B04d/e 的逐能力签收；不能先跳到驱散魔法或继续追加新法术。每项必须形成可完成的一次真实操作与恢复流程。

1. **B04a，振奋的临时生命选择。** 已有临时生命时，由受益角色的当前操作者在已掷出的新值与旧池之间选择，包含新值更低、相等、更高三种情况；旧来源的持续时间随保留／替换正确保存。振奋者只付一次优势骰与附赠动作；等待期间不得重新掷骰或越过结算。目标交接控制、刷新、双人确认、提交前／后故障、原请求重放和AI默认策略都要覆盖。不把“自动保留高值”算作真人选择。
2. **B04b，巨武器战斗逐骰选择。** 保存本次武器伤害的原骰，真人可对每颗原值1或2选择重掷或保留；可只重掷其中一颗，新结果必须保留，即使再次出现1／2。包含暴击增加的武器骰，排除神圣惩击等额外伤害骰及平值加值。选择发生在实际掷骰之后；仅提供攻击前总开关不足以签收。普通攻击、准备／借机、AI共用本次攻击身份，刷新不得重复伤害或重掷。
3. **B04c，探索失败豁免的不屈。** 限定已有陷阱／探索豁免入口，保存原豁免、已掷伤害及后续状态；真人可放弃或按现有优势／劣势两骰语义选择替骰，再一次性继续原陷阱结算。覆盖成功无提示、失败但无资源、使用后仍失败、资源扣一次、长休恢复、刷新、控制者交接与提交故障；不新建任意模型自定义检定系统。
4. **B03/B04d/e，联合签收。** 将已有真实成长路线、装备／风格、战技／反应／AI和断线证据逐项挂回矩阵；二维地图与现有感官／同名效果偏差仍标简化。检查旧角色读取不自动改变规则版本。B04a/b/c未接通或仍有失败时，R1继续保持执行中。

规则核对依据：[2014战斗规则的临时生命](https://www.dndbeyond.com/sources/dnd/basic-rules-2014/combat)与[2014战士能力](https://www.dndbeyond.com/sources/dnd/basic-rules-2014/classes)。这里列的是本项目下一批验收条件，不代表已经实现。

### B01 根因记录

- 真实缺陷：AI战斗大师承受两步主动攻击时，`offer_incoming_reaction`将招架交给自动结算，但调用方`stage_active_damage`直接返回普通伤害流程，遗漏自动扣骰／反应／减伤。新增`test_fighter_milestone_regressions.py`两项审计用例，真人待选通过、AI实际结算失败（8.39秒）；测试补入时原全量已完成收集，不能计入原6406项基线。
- 旧测试身份：`test_active_damage_reactions.py`希望真人选择，却沿用默认AI同伴；必须显式设置当前真人控制，同时保留上述AI真实回归。
- 旧准备动作预期：跳跃／戏法测试跳过后来新增的Ready释放确认；改为操作者实际确认后继续原测试断言，不能删除断线／伤害断言。
- 旧角色快照预期：12职业升级测试将只读`jump`／`weapon_grip_options`投影当作数据库字段要求全相等；应分别校验持久值与只读派生值，不修改生产序列化以迁就旧断言。
- 跨存档旧战技入口：原独立绊摔入口现在在目标解析前拒绝；保持无扣费／无外存档写入断言。同一用例中的实际攻击、施法、擒抱和预览入口仍验证跨存档403；旧入口的400不能冒充命中后战技的权限验收。

本批按以下根因处理全部76项基线失败，不将它们描述为76个生产缺陷：

| 根因组 | 基线失败数 | 修复和保留的验收意图 |
| --- | ---: | --- |
| 真人／AI控制夹具未明确 | 15 | 原人工招架用例显式设真人；额外增加AI自动招架真实回归，不能靠全部改真人隐藏生产缺陷 |
| 准备动作已增加释放确认 | 20 | 跳跃／拖拽／戏法／护盾测试由实际控制者确认后继续；原伤害、位置和重放断言保留 |
| 派生快照和效果来源字段扩展 | 17 | 12项升级校验区分持久字段与只读投影；4项法术断言检查来源／环级；孤立旧反应可放弃但仍无非法法术选项 |
| 测试没有拿出其声称使用的武器 | 5 | 单人／多人种子明确选远程装备；实际流程拿出已有弩，伤害／回滚测试明确手持武器；不放宽生产手持条件 |
| 模拟对象或函数签名陈旧 | 10 | 补齐实际Session／事务上下文和新增参数；保留伤害、资源与WebSocket载荷断言 |
| 旧入口和路由契约 | 4 | 已退役独立战技先拒绝、未学突刺409、当前路由数与新增预览端点；跨存档无写入仍须验证 |
| 回合状态和提交故障注入位置变化 | 4 | Mobile放入真实当回合状态；哨兵在停步时为0、回合结束恢复；护卫故障注入真正提交边界，保留提交前／后恢复校验 |
| AI远程武器被错误提供突刺 | 1 | 生产候选增加近战条件，原非法候选测试不改断言 |

除基线中的AI突刺外，审计还复现并修复了AI招架漏结算。两处生产修复共用已有规则服务；未改模型/API配置。`r0-failure-index.json`保留逐项原始失败索引。

## R1 首批实现与验收记录

本批范围为B01回归修复、B02探索活力恢复，以及B03成长与高等级攻击证据；不包含B04a/b/c的后续实现，R1仍在执行中。

- **活力恢复。** 新增探索背包入口和`POST /characters/{id}/second-wind`，沿用角色命令的操作者、版本、事务、回执和重连链路。服务端掷1d10+战士等级，按有效生命上限实际治疗，与战斗能力共享`second_wind_used`并由短／长休恢复。请求不接受客户端治疗量；战斗、倒地／死亡／失能、满血、用尽次数、过期版本和错误控制者均在扣费前拒绝。
- **专项结果。** 活力恢复17项HTTP通过（11.96秒，`r1-second-wind-final.log`），含并发重复、提交前／后故障、休息后旧回执、有效上限、实际第二用户授权。两条成长路线与共享回归64项通过（26.83秒，`r1-lifecycle-final.log`）。高等级攻击先10项通过（9.72秒），补充法术排除后最终13项HTTP通过（10.70秒，`r1-high-level-contract.log`）：冠军3/15级重击阈值正反例、极高AC自动命中和额外武器骰；11/20级动作如潮实际6/8次攻击、启用时机、同回合只能用一次与原回执；高等精灵冠军20级的戏法18/19点不借用武器重击范围，20点正常法术重击。
- **前端全量。** 最终230文件／2149项通过（178.97秒），strict lint与构建通过（4.14秒）；`r1-frontend-final.*`、`r1-lint-final.log`、`r1-build-final.log`。OpenAPI由112增至113路径，生成TypeScript契约通过；`r1-openapi.log`、`r1-types.log`。
- **浏览器恢复。** 使用生产InventoryPanel与真实角色命令客户端、本地模拟HTTP回执账本，在1280×900和390×844验证服务器已付款但响应丢失→刷新→确认原操作→读取当前角色。最终只付一次、当前HP18/60，等待确认时按钮不可重复使用，390px无横向溢出。`second-wind-desktop.png`、`second-wind-mobile.png`和`browser-recovery-receipt.json`保存结果；`fighter-qa.html`／`fighter-qa.jsx`保存夹具来源。该项是生产组件＋模拟网络验证，不冒充浏览器连真实后端端到端；真实后端HTTP恢复由上述集成测试覆盖。临时入口、测试标签页与开发服务已清理。
- **原始失败保留。** 25个受影响文件首轮595通过／4失败（`r1-affected.log`），后续护卫故障注入和种子装备等复验记录不覆盖。活力恢复首轮死亡夹具仅设非规则死亡标签、成长首轮0颗生命骰请求、高等级首轮未手持武器均按真实模型修正夹具。法术排除追加测试两轮请求未使用当前端点的目录名称，改为目录中的“火焰射线”后通过；不把测试请求拼写错误当生产缺陷。所有原始日志保留，未放宽生产规则或删除付款／伤害／权限断言。
- **最终后端全量。** 6426项，6417通过／9项PostgreSQL迁移环境跳过，1817.95秒；`r1-backend-full.log`／`r1-backend-full.xml`。开始后冻结后端生产代码，生产文件摘要保存为`r1-production-sha256.json`。收集之后新增的3项活力恢复边界与13项高等级攻击已由单独专项通过；这16项不能冒充已由本轮全量收集，也不将重叠专项再次相加。
- **本批结论。** R0、B01、B02完成；B03已有两条成长路线与13项高等级攻击证据，待逐能力联合签收；B04a/b/c仍未实现。没有将任何子职业改为complete，没有部署、改真人档或改API配置。PostgreSQL迁移、公网与真实模型没有在本批验证。下一项固定为B04a，完成B04a→b→c及R1联合验收后才进入R2。

## R0 同版本验证报告

证据目录：工作区 `outputs/fighter-milestones-20261023/`。后端全量运行使用测试SQLite与既有LLM模拟；不读取真人数据库。后端执行期间不修改生产代码。

- 后端：6406项，6321通过／76失败／9项PostgreSQL环境跳过，1869.30秒。原始证据`r0-backend.log`、`r0-backend.xml`永久保留；这些失败作为R1输入，不能将后续复验替换为首轮通过。
- 前端：首轮229文件／2140项，2139通过、1失败（159.62秒）。唯一失败为 `Combat.smoke.test.jsx` 等待结束回合按钮超时；未修改代码，单文件复验27项通过（12.55秒）。随后将测试进程限制为4个worker，整套229文件／2140项全部通过（184.26秒），证据`r0-frontend-bounded.*`。未放宽任何等待时限；保留首轮失败，不能据此保证永不波动。
- strict lint／构建／OpenAPI／types：均通过；构建4.74秒、OpenAPI112路径，生成契约无差异。证据`r0-lint.log`、`r0-build.log`、`r0-openapi.log`、`r0-types.log`。
- 此基线报告不等于R1或完整战士验收，不更新任何子职业的complete标记。

成长审计另增2项：冠军、战斗大师由1级逐级升至20级的HTTP路线，消耗后升级、七次ASI、第二风格、工具／战技／骰型、短长休差异和重复请求通过（6.14秒，`r0-lifecycle-audit-fixed.log`）。首轮发送无效0颗生命骰请求的夹具失败保留。该证据不是完整战斗玩法验收，也不属于原6406项基线。

## B04a 增量（2026-10-23）

振奋已接入受益角色保留／替换临时生命的持久选择。原动作与优势骰只付一次；保留来源及持续状态，替换时清除原池绑定效果；不消耗受益角色反应。原振奋回执随选择更新，当前控制者权限、刷新、并发重复、两类提交故障和战后原回执通过。AI初始授予继续采用保留较高池策略。

后端专项79通过（30.96秒），前端生产提示组件／恢复流程／快照125通过（30.52秒），证据 workspace outputs/fighter-choices-20261023/rally-expanded-fixed.log、rally-frontend.log。首轮新增分派放错函数导致9项失败，修正后34项及扩展79项通过，原日志保留。未开始全量／浏览器最终门禁；B04b、B04c待继续。

## B04b／B04c 与本批联合验收（2026-10-23，仅本地）

**巨武器选择。** 真实普通攻击、准备攻击和借机攻击先保存原武器伤害骰，再按玩家勾选的编号重掷。暴击增加的武器骰也可选择，附伤及平值不在可选列表；新骰即使仍为1／2也必须保留。恢复使用原攻击、原移动父流程及已支付的反应，AI继续自动重掷。当前攻击等待状态、原伤害回执和提交后的多人同步一并接通。专项129项通过（54.39秒，`gwf-expanded.log`），前端127项通过（4.49秒，`gwf-frontend.log`）。

**探索不屈。** 沿已有陷阱豁免入口保存原豁免与伤害骰，在HP和失败状态生效前由当前操作者选择；优势／劣势仅替换所选的一颗d20。成功免伤／减半、使用后仍失败、放弃、无次数、自动失败、AI策略、长休恢复、并发和两类提交故障均有验收；仍有坠落伤害时继续羽落术提示，共用原伤害骰。旧不屈回执不再返回已完成的羽落术提示。修复原陷阱成功且`half_on_save=false`仍受全伤的错误，也消除了羽落术探测无候选后再次掷整次陷阱的路径。相关85项通过（17.37秒，`exploration-fixed.log`），前端46项通过（10.04秒，`exploration-frontend.log`）。

**恢复与界面。** Tabbit验证生产ReactionPrompt、WeaponDicePrompt、ExplorationReactionPrompt及对应生产hook；使用本地模拟回执账本，三种选择均完成提交成功但丢失响应→刷新→原请求重试，结算计数均为1。振奋保留原池，巨武器只选第2／4颗，不屈选择原采用的d20；390px无横向溢出。截图及完整三种请求对照在`browser-recovery-receipt.json`、`rally-desktop.png`、`gwf-mobile.png`、`exploration-mobile.png`。这些是生产组件与模拟响应故障，不冒充浏览器连接真实后端或公网弱网；真实后端权限、资源、HTTP重放由集成测试覆盖。临时页面、源码入口和本次Vite服务已清理。

**门禁与原始失败。** 前端最终230文件／2157项通过（204.77秒，`frontend-final.log/xml`），strict lint与构建通过（4.06秒），OpenAPI维持113路径并更新两类选择字段，TypeScript契约已生成。后端选择流程30项通过（15.88秒，`choices-after-review.log`）。首轮GWF夹具只写派生风格未写角色真实风格，随后断言误用`damage`而非原端点的`total_damage`；探索首轮漏导入validator、劣势状态／AI参数夹具错误均保留原日志并修正。首次后端全量在补齐GWF等待状态时主动中止，记录为`backend-full-interrupted-before-ui-state-fix.log`，不作为通过；重启全量时保存生产摘要`backend-production-sha256.json`。该次全量6481项：6470通过／2项旧巨武器自动结算预期失败／9项PostgreSQL迁移环境跳过（1853.35秒，`backend-final.log/xml`）。两个旧用例已改为实际确认逐骰选择后再检查原握持快照、并发回执和同样的HP结果；保留原始失败，最终相关回归结果另记下文，不把该次全量描述为全绿。

**最终回执补验。** 全量收集后增加6项边界用例，不能计入该次全量。真人巨武器选择→招架／吸收元素链路暴露旧选择回执停在已经完成的防御提示；现在通过已授权的原选择身份读取同一攻击的最新伤害回执，保留原逐骰决定，权限和请求指纹仍先验证。修复后42项通过（21.78秒，`gwf-chain-fixed.log`）；扩大12文件273项中272通过／1项新增夹具把伤害字段误写成`amount`，修正为现有`damage`后完整边界文件6项通过（7.99秒，`gwf-boundaries-complete.log`）。该补验还验证AI自动、无低骰、单手武器排除、附伤不参与重掷、新低点数不可再掷、同一攻击原骰／资源／HP不重复。全量启动后生产代码仅`api/combat/reactions.py`与`services/combat_weapon_dice_choice_service.py`的回执读取有变化，最终摘要为`backend-final-production-sha256.json`；以上结果重叠，不相加。所有夹具失败及真实过期回执失败日志均保留，原始API身份缺项的早期4项边界日志也未覆盖。

**最终相关回归。** 修正旧握持测试后，最终13文件／291项全部通过（120.10秒，`backend-affected-final.log/xml`），包含本批三个流程、巨武器边界、原握持快照、准备／借机，以及伤害减免／专注／伤后反应。两项全量失败与最后回执补修均在此复验；未再次运行整库，不将291与先前重叠结果累加。最终29个变动Python文件语法解析、差异空白与新增内容密钥模式检查通过；临时浏览器服务已清理。

本批没有改子职业complete标记、线上版本、真人存档、API配置或数据库结构。B03/B04d/e联合签收仍是下一步，R1和完整战士目标继续保持未完成。规则参考：[2014临时生命](https://www.dndbeyond.com/sources/dnd/basic-rules-2014/combat)、[2014战士巨武器战斗与不屈](https://www.dndbeyond.com/sources/dnd/basic-rules-2014/classes)。

## R1 联合签收（2026-10-23，本地）

B03／B04d／B04e完成本轮有限验收，补齐B04b反击与指挥官突击；装备重算保留存档生命上限。逐能力证据与共享简化见[联合验收报告](fighter-r1-acceptance.md)。后端同生产版本全量6500通过／1旧测试收集时钟失败／9 PostgreSQL环境跳过，修正测试后相关32项通过；生产代码未变、未再次整库重跑。前端230文件／2157项、strict lint/build/OpenAPI113/types通过，契约无差异。不能将初次失败改写成一次全绿，也不把简化支持升为完整RAW。

R1本轮交付已闭环，下一步B05驱散魔法；B06放逐、B07目录与法术、B08奥法骑士、B09最终玩家流程仍未完成。原完整战士Goal保持未完成，工具状态仍paused，用户授权的本地推进不变。

### Goal3.1-E 第三十二批（2026-10-31，仅本地）

作者JSON新增探索布局/队伍入口，与真实单人/AI同伴/双人角色绑定；正式修复入口能选到作者物件，跨地点返回不重置破损，GET不复位。未知同地点移动清除几何，普通对话规范显示名保留站位。附两场景工坊示例与schema/说明。最终后端10文件238、前端2文件11、strict lint/build/OpenAPI120/types通过；真实浏览器4/10停服重启、390px刷新后续行10/10，冷读只修指定裂口且成本不重复。详见eldritch-e-implementation第三十二批与outputs/eldritch-e00-authored-space-20261031。下一步主动靠近/障碍耗时，随后断片/未关联构装、探索反制与目录准入；无可视化编辑器或完整移动验收。E active、完整0/135，F/G及扩展范围不变，未推送部署、未调用真实模型/生图或改真人档/API配置。

## E00-4b 第十四批：探索主动靠近（2026-10-31，仅本地）

E00-4b第十四批（总第三十三批）：探索页可按服务器路线靠近已知物件/NPC/同伴，处理墙角、困难地形、占位、起身/匍匐和恐惧；每次共用一个六秒时段，原施法可继续。私有分页、当前控制权、版本校验与原请求恢复已接。后端扩大8文件276通过，最终失能规则修正后3文件88通过（重叠，新增专项共40）；前端5文件51、strict lint/build/OpenAPI122/types通过。真实远灯靠近、丢响应刷新恢复、施法5/10停服重启后完成与390px已验。下一步断片/未关联构装、探索反制与目录准入；完整感官/三维/复杂移动仍待续。M34/82，E active、完整0/135，仅本地。

详见 `docs/eldritch-e-implementation.md` 第三十三批；证据在 `../outputs/eldritch-e00-approach-20261031/`。本批只验证已知可信布局中的普通平面移动；目录仍关闭，F/G未开始，三书101子职/135项及其余57扩展范围不变。未推送、部署、调用真实模型/生图或修改真人档/API配置。

## E00-4b 第十五批：断片身份与拾取合并（2026-10-31，仅本地）

E00-4b第十五批（总第三十四批）：断片双向身份、探索拾取、真实背包转交追踪与修复合并接通；同一部件不能复制或重复使用，旧施法快照兼容。后端9文件304通过，追加权限/共用时段后断片专项38通过（重叠）；前端5文件55、strict lint/build/OpenAPI122/types通过。真实工坊找回绳端、拾取丢响应刷新恢复、带回修复及390px/桌面/冷读已验。下一步未关联构装、探索反制与目录准入；完整负重/感官/战斗拾取仍待续。M34/82，E active、完整0/135，仅本地。

详见 `docs/eldritch-e-implementation.md` 第三十四批；证据在 `../outputs/eldritch-e00-fragments-20261031/`。目录仍关闭，F/G未开始，135项及三书101子职/其余57扩展范围保留。未推送、部署、调用真实模型/生图或修改真人档/API配置。

## E00-4b 第十六批：构装体个体身份与修复（2026-10-31，仅本地）

E00-4b第十六批（总第三十五批）：未预关联世界的构装体已按实际个体建立独立破损身份，同名实例不串修；战内开始、简单地图战后继续、AI托管及原请求恢复接通。后端12文件334、前端4文件45、strict lint/build/OpenAPI122/types通过。真实双构装体选择、提交后503与390px刷新恢复、完成及桌面/冷读已验，HP与魔力不恢复。下一步探索/通用瞬时嵌套反制、目录准入；复杂战后几何与跨场景个体重入仍待续。M34/82，E active、完整0/135，仅本地。

详见 `docs/eldritch-e-implementation.md` 第三十五批；证据在 `../outputs/eldritch-e00-constructs-20261031/`。目录仍关闭，F/G未开始，135项及三书101子职/其余57扩展范围保留。未推送、部署、调用真实模型/生图或修改真人档/API配置。

## E00-4b 第十七批：探索反制与嵌套恢复（2026-10-31，仅本地）

E00-4b第十七批（总第三十六批）：探索长施法已接共用六秒反应额度、同伴主动反制与嵌套回应、当前控制者选择/AI交接和原请求恢复。后端14文件443及最终活动补验122（重叠）、前端4文件49、strict lint/build/OpenAPI123/types通过；桌面/390px提交后503、刷新恢复与完成冷读已验。下一步通用瞬时嵌套反制，再做修复术目录准入联合验收。M34/82，E active、完整0/135，仅本地。

详见 `docs/eldritch-e-implementation.md` 第三十六批；证据在 `../outputs/eldritch-e00-exploration-counter-20261031/`。目录仍关闭，F/G未开始，135项及三书101子职/其余57扩展范围保留。未推送、部署、调用真实模型/生图或修改真人档/API配置。

## E00-4b 第十八批（总第三十七批）：普通瞬时施法嵌套反制（2026-10-31，仅本地）

E00-4b第十八批（总第三十七批）：玩家普通瞬时施法已接持久嵌套反制，支持真人升环/放弃、同阵营主动反制、AI交接和护盾/豁免/射线后续回执。后端12文件479、最后回执补验4文件175及兼容23（重叠）、前端5文件235、strict lint/build/OpenAPI123/types通过；桌面/390px停服重启、提交后503与刷新重试、单次扣费和伤害冷读已验。下一步敌人主动施法与Ready声明等反制入口，再做修复术目录准入联合验收。M34/82，E active、完整0/135，仅本地。

详见 `docs/eldritch-e-implementation.md` 第三十七批（同目录文档见 `eldritch-e-implementation.md`）；证据在 `../outputs/eldritch-e00-instant-counter-20261031/`。仅玩家普通施法入口通过本批有限验收，敌人主动施法、Ready及其他反应入口与预掷时序仍待迁移；修复术目录未开放。新反制等待须保持费用与原专注身份、当前操作者、事务回滚和原请求重放，母施法后续回执必须经私有链接恢复，GET不得扣费或推进；内部执行上下文不公开。F/G未开始、135项及三书101子职/其余57扩展范围保留，未推送部署或改真人档/API配置。

## E00-4b 第十九批（总第三十八批）：AI普通施法嵌套反制与回合恢复（2026-10-31，仅本地）

E00-4b第十九批（总第三十八批）：敌人及AI同伴普通施法已接付费后的嵌套反制，攻击/效果前暂停，支持原AI回合与后续护盾/豁免/射线回执。修复敌人被反制后的专注落库与取消后回合续行，保留额外行动及累计结果。后端14文件378、前端4文件204、strict lint/build/OpenAPI123/types通过；桌面/390px重启、提交后503、刷新重试与一次伤害/扣费冷读已验。下一步Ready声明与其他反应法术、玩家两步预掷时序，再做修复术目录准入联合验收。M34/82，E active、完整0/135，仅本地。

详见 `docs/eldritch-e-implementation.md` 第三十八批（同目录文档见 `eldritch-e-implementation.md`），证据在 `../outputs/eldritch-e00-ai-counter-20261031/`。AI根施法先合法校验/付费再反制，后续原回合与反应回执必须联动；敌人专注结束须合并当前存档，不能以旧快照覆盖费用。取消仍有效的AI行动须正确结束回合，强制战斗结束不额外推进；额外动作须保留累计结果。Ready/其他反应和玩家预掷时序待续，目录准入未开放。E active、完整0/135、M34/82，F/G及其余三书范围保留；仅本地，未推送部署或改真人档/API配置。

## E00-4b 第二十批（总第三十九批）：准备施法声明反制与真实页面入口（2026-10-31，仅本地）

E00-4b第二十批（总第三十九批）：准备施法声明已接持久嵌套反制，先付动作/法术位/材料并建立专注，反制结束后才进入待触发状态；失效只清理本次专注，释放不再反制或重扣。修复真实页面缺少Ready处理函数及逐束参数丢失。后端15文件398、前端6文件235、strict lint/build/OpenAPI123/types通过；桌面/390px声明、重启与提交后503刷新重试、冷读一次扣费已验。下一步其他反应法术与玩家两步攻击预掷时序，再修复术目录准入联合验收。M34/82，E active、完整0/135，仅本地。

详见 `docs/eldritch-e-implementation.md` 第三十九批（同目录见 `eldritch-e-implementation.md`），证据 `../outputs/eldritch-e00-ready-counter-20261031/`。准备根身份只留私有pending_ready_cast，窗口结束前不得释放；清理须绑定本次专注实例，旧回执不能擦除新准备。页面runtime必须向上传递Ready处理函数及逐束参数，不能仅测独立组件。其他反应法术/玩家预掷与修复术准入待续，E active、完整0/135、M34/82，F/G及其余三书范围保留；仅本地。

## E00-4b 第二十一批（总第四十批）：普通受击防御法术的嵌套反制（2026-10-31，仅本地）

本批接通普通敌人武器单次原始受击的护盾术/吸收元素：付费后暂停伤害等待嵌套反制，反制结束才施加防御并继续原攻击；反应/原攻击快照和回执持久保存，重试不重扣。专注不屈后续回执、当前控制权、失效/新触发保护、强制结束及AI托管已验；另外移除反制回执重放中的私有AI完成标记。最终后端16文件329、前端4文件209、strict lint/build/OpenAPI123/types通过，桌面/390px与重启/丢响应恢复已验。

详见 `docs/eldritch-e-implementation.md` 第四十批（同目录见 `eldritch-e-implementation.md`），证据 `../outputs/eldritch-e00-defense-counter-20261031/`。已支付的防御效果须等待反制结果，不能复用原未付提示再次消费反应；原命中只保存在私有pending_defense_cast关联窗口，公共投影隐藏。取消仅清理同一根身份，不能影响新触发；反制回执须跟随原防御后续专注回执。当前仅普通before_damage/raw_v1单命中接入，法术命中/移动/Ready/传奇/反伤与旧已扣伤害路径不声称完成。后续其他反应法术、玩家预掷及修复术准入继续，E active、完整0/135、M34/82，F/G及其余三书范围保留，仅本地。

## E00-4b 第二十二批（总第四十一批）：玩家法术受击防御的嵌套反制与射线恢复（2026-10-31，仅本地）

玩家普通攻击型法术/魔法飞弹的护盾术，以及既有射线伤害窗口的吸收元素，已接入先付费再等待嵌套反制；保存原父施法/命中与伤害骰，结算后沿原射线进度继续。恢复回执支持有界父链，拒绝循环、跨战斗与过期正文，当前控制者校验仍先于回执读取。浏览器发现并修复射线目标选择不应受已用反应限制的问题。

后端扩大15文件542通过/2旧故障注入失败，调整至真实AsyncSession.commit后最终相关3文件85通过，含本批22新用例（重叠不相加）；前端5文件244、strict lint/build/OpenAPI123/types通过。桌面/390px、等待中重启、提交后丢响应并刷新重试、第二束选择/停止及冷读已验。详见docs/eldritch-e-implementation.md第四十一批，证据../outputs/eldritch-e00-spell-defense-counter-20261031/。

父施法的完整身份及快照必须匹配，取消只清理原父链和私有marker；已付防御不再校验新施法资源/成分，不提前执行防御或原命中。射线目标选择不是新反应，已使用Counterspell/Ready仍须显示选择/停止。AI/Ready施法父链、其他普通单体伤害减免窗口、移动/传奇/反伤及其他反应法术仍待续；E active、M34/82、完整0/135，F/G与三书范围保留，仅本地。

## E00-4b 第二十三批（总第四十二批）：AI法术防御反制与原回合恢复（2026-10-31，仅本地）

AI普通攻击型法术/魔法飞弹命中的护盾术，以及既有射线伤害窗口的吸收元素，已接入先支付再等待嵌套反制。保存完整ai_spell_continuation，命中、伤害、专注后续与原AI回合沿已有执行器继续；原AI、最初防御和反制回执同步到最终结果，当前控制权校验仍先于读取。

后端扩大12文件394项392通过/2旧AI托管夹具失败，明确真人控制后相关4文件106通过；最终新增专项23通过（各轮重叠）。前端4文件151、strict lint/build/OpenAPI123/types通过，生成契约不变。桌面/390px、等待中服务重启、提交后503刷新重试及冷读通过，AI只决策一次、先攻只前进一次，详见docs/eldritch-e-implementation.md第四十二批及../outputs/eldritch-e00-ai-spell-defense-counter-20261031/。

防御付款/栈创建可共享，父命令续行必须区分玩家与AI；禁止用玩家pending伪装AI保存状态。复验完整原父快照/战斗/回合/触发，替换父链只取消旧防御，不能覆盖新AI回执；失能防御取消但原合法AI伤害仍需完成。Ready释放及移动/传奇/反伤父链、其他反应法术和普通非射线伤害减免窗口仍待续。E active、M34/82、完整0/135，F/G与三书范围不变，仅本地。

## E00-4b 第二十四批（总第四十三批）：Ready防御反制与移动父链恢复（2026-10-31，仅本地）

Ready释放法术命中的护盾术及既有射线伤害窗口的吸收元素，已接入先支付再等待嵌套反制。保存原准备法术与移动身份，反制结束后沿原命中/骰子/专注/普通或嵌套移动继续，不重付原法术或移动。修正推离展示提示变化误判父链失效，以及吸收元素战报误写护盾术。

后端扩大11文件337项335通过/2旧故障注入失败，改到实际提交边界后相关5文件185通过；最后战报修正后3文件105通过，含本批32专项，各轮重叠。前端3文件117加独立回执文件34，共4文件151通过；strict lint/build/OpenAPI123/types通过，契约不变。最终代码在新隔离存档验过桌面/390px、等待重启、提交后503刷新原请求重试和冷读。详见docs/eldritch-e-implementation.md第四十三批与../outputs/eldritch-e00-ready-defense-counter-20261031/。

Ready声明已付法术不能在释放时重新反制根法术；本批反制对象是新施放的防御法术。Ready命中和原路线/触发/骰子必须匹配，只排除展示prompt/turn_state及回执列表。整个父链与反制成本由同一外层事务提交，禁止内部抢先提交；当前控制者校验仍先于回执读取。其他移动武器/传奇/反伤父链、其他反应法术、玩家预掷与修复术准入待续。E active、M34/82、完整0/135；F/G与三书范围保留，仅本地。

## E00-4b 第二十五批（总第四十四批）：移动武器防御反制与原路线恢复（2026-10-31，仅本地）

移动期间借机/准备武器攻击命中的护盾术、吸收元素，已接入先支付再等待嵌套反制；保存原命中、路线与移动深度，最终沿既有协调器恢复。覆盖普通移动、拖拽受击同伴、准备移动再入、机动攻击及独立推离。哨兵停步按最终命中处理，后续专注不屈不重复伤害。修正推离子反应被攻击门禁误挡，以及服务器补全目标导致后续回执原请求指纹变化。

扩大8文件220项218通过/2失败，修正后最终5文件126通过，含本批27专项，各轮重叠；前端4文件151、strict lint/build/OpenAPI123/types通过，契约不变。隔离页面桌面/390px已验等待重启、成功响应改503、刷新同载荷重试、冷读资源和移动终态。详见docs/eldritch-e-implementation.md第四十四批与../outputs/eldritch-e00-movement-defense-counter-20261031/。

保存的真实路线/原骰/移动层级不能变化；只忽略回执和展示字段。防御与整个移动父链在一个外层事务提交；外部当前控制权仍先于原回执读取。推离仅允许已验证原攻击的子防御越过已支付伤害门禁，不能放行不相关攻击。原始请求payload须保留，不用触发绑定后补全target_id的请求覆盖后续回执。其他传奇/反伤/反击等父链、其他反应法术、玩家预掷和修复术准入待续。E active、M34/82、完整0/135；F/G及三书范围不变，仅本地。

## E00-4b 第二十六批（总第四十五批）：传奇防御反制与放逐返场父链恢复（2026-10-31，仅本地）

传奇武器单次命中的护盾术、吸收元素，已接入先付费再等待嵌套反制；保存原传奇动作、目标与原始防御请求，护卫、反制、专注不屈及放逐返场危险结束后同步原攻击和各次选择回执。传奇动作、反应和法术位只消耗一次，不重掷原攻击。修正返场结束后的pending_counterspell状态缺失。

后端扩大7文件179项通过，随后补入返场父身份替换检查，最终新增专项27项通过（各轮重叠）；前端4文件151、strict lint/build/OpenAPI123/types通过，契约不变。隔离桌面/390px、等待重启、成功响应改503、刷新原载荷重试、原攻击与四个子回执重放和冷读通过。详见docs/eldritch-e-implementation.md第四十五批与../outputs/eldritch-e00-legendary-defense-counter-20261031/。

传奇父帧与返场父帧都须匹配，仅忽略回执/子提示编号列表；整个恢复链由同一外层事务提交。外部当前控制权校验仍先于回执读取，内部续行不得改变目标、骰子或成本。巢穴/反击/反伤/指挥官突击等未接父链、其他反应法术、玩家预掷和修复术准入待续。整页首次加载遇停机仅显示502，恢复服务后可刷新；友好重试界面列入后续，未宣称自动恢复。E active、M34/82、完整0/135；F/G及三书范围保留，仅本地。

## E00-4b 第二十七批（总第四十六批）：巢穴攻击护卫、防御反制与原动作恢复（2026-11-01，仅本地）

巢穴单次攻击已共用保存完整父状态的boss续行流程：先付本轮巢穴次数，掷骰前允许符合条件的护卫，命中后护盾/吸收付费再等待嵌套反制，最终沿原伤害、专注和放逐返场恢复。动作种类与资源分别保存，原巢穴及护卫/防御/反制回执同步，传奇次数不受影响。旧传奇无kind父帧按默认种类恢复；纯环境来源不冒充生物触发护卫。

初始54项53通过/1测试未实际换父；扩大5文件144项143通过/1测试把缺省未用反应当必有状态。修正夹具并增加来源快照用例后，最终3文件123项通过，含共用专项68项（较上批27项增加41，各轮重叠）。前端5文件161、strict lint/build/OpenAPI123/types通过，契约不变。桌面/390px、服务重启、提交成功响应改503、刷新同载荷重试、根与4子回执/冷读通过。详见docs/eldritch-e-implementation.md第四十六批及../outputs/eldritch-e00-lair-defense-counter-20261101/。

保存的动作kind、原请求/目标/轮次/攻击来源与骰子必须保持，整个父链共用一个外层事务；继续保留私有pending_legendary_resolution兼容键和旧kind缺省，不把保存key名当真实动作类型。其余反击/反伤/指挥官父链、其他反应法术、玩家预掷与修复术准入待续；旧无父帧巢穴回执未追溯重建，范围型巢穴豁免的完整反应链另行推进。停机整页502友好重试仍为明确待办。E active、M34/82、完整0/135，F/G及三书范围不变，仅本地。
