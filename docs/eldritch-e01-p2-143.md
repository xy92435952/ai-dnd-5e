# 第143批：P2 四法术逐项验收

2026-11-10，基线 e289fcd9449b8df886f73276b26de26b2cfcb1d3。本批完成 Magic Missile、Scorching Ray、Chill Touch、Shocking Grasp，完整计数 **3→7/135**。P1和八项有限公共契约保留；E01和总Goal尚未完成。工具Goal最近实查paused，用户继续本地工作的授权有效，不另建Goal。

## 规则和裁定

核实官方2014 Legacy正文：[Magic Missile](https://www.dndbeyond.com/spells/2176-magic-missile)、[Scorching Ray](https://www.dndbeyond.com/spells/2238-scorching-ray)、[Chill Touch](https://www.dndbeyond.com/spells/2026-chill-touch)、[Shocking Grasp](https://www.dndbeyond.com/spells/2250-shocking-grasp)，以及2014通则和[Sage Advice Compendium 2.7](https://media.wizards.com/2020/dnd/downloads/SA-Compendium.pdf)。来源和短引文hash见接手聊天 outputs/ai-dnd-p2-143/c-rules.json。该文件早期“待回答”是原时点，回答另存 c-rulings.json，不覆盖历史。

用户本批明确裁定：飞弹整次施法共享一次1d4+1，包括全部集中同一目标；每弹独立伤害事件，专注及0HP受伤失败逐弹处理；冻寒之触和电爪战后沿既有六秒游戏时钟，未推进保留，推进一个时段结束，重入不重置。原五项裁定继续有效，不重新询问，也不把项目裁定冒称官方正文已消除全部歧义。

电爪禁反应随最终命中成立，[Absorb Elements](https://www.dndbeyond.com/spells/2368-absorb-elements)在受元素伤害时触发，因此不能为本次已命中的电爪新用吸收元素；Shield仍可先阻止命中。这是正文合读，不是专门SAC问答。金属甲依据实际所穿装备和明确材质；标准装备/SAC及Ring Mail标准解释见 c-grasp-armor-source.json。盾牌、未知高AC和融入已有野形的原甲不授优势。

## 实际实现和修复

- 飞弹专用结算先完成全部目标Shield/减伤，再全部原飞弹HP/濒死事件，最后逐弹CON、伤后反应和返场。不同于逐束射线，之后反伤使caster倒地不撤销已经同时命中的飞弹。多Bard仍只取共享骰最大减值，各自原骰/费用保持。
- 普通/AI/Ready保存原分配、共享骰、费用和父命令。新Ready显式标记；旧paid缺新计划/标记仍沿原合并骰，不从live补写。保留旧目录3d4+3兼容值，新施法明确每弹共享1d4+1。真实AI初始Counter后次目标离场反例已修：取消未形成伤害的原施法，不再骰/伤害、不退款；普通对应路径原已通过，未冗余修改。
- 冻寒之触一份来源有两个独立部分：禁疗到原caster下一start，亡灵对该caster攻击劣势到该回合end。压制来源继续计时，按有效部分投影，可精确驱散。普通治疗、药剂、AI/模型正HP和自然20回血均受禁疗；自然20仍按通则记成功，不错误复活。实际治疗验收另修复死亡豁免首次回执泄漏私有来源及StateApplicator负HP变更未持久化。
- 电爪Ready真实反例抓出伤后附源错误开放Absorb。现最终命中后、伤害反应前写幂等来源，私有反应资格快照保留可信来源；Shield未命中不附效，零伤命中仍附效。目标下一start结束，瞬时后果不可驱散。提交前回滚/提交后重放、野形融入原甲均有真实红绿。
- 灼热射线沿已有逐束目标/Shield/减伤/CON/反伤/返场链，本批补黑暗双向视线真实HTTP红绿。旧296项只按无影响范围复用，不计入本批执行数量。
- UI新增逐弹选择、Ready首弹触发者、原分配恢复和双期限/禁反应标签。真实UI发现的旧骰/法术攻击文案、总伤害误挂单体棋子、禁反应时HUD仍写可用均修复。HUD显示“受限”，不把未消耗资源改为已用；旧无期限事实标签不推断新禁令。

## 五维逐项判定

| 法术 | 目标／费用 | 结果／结束 | 保存／恢复 | 入口／控制 | 玩家界面 |
| --- | --- | --- | --- | --- | --- |
| Magic Missile | 120尺可见生物，3枚每升环+1，可重复分配；V/S/动作/位一次 | 共享骰、逐弹事件；全Shield先于骰/伤害，全原伤害先于伤后 | 普通/AI/Ready、CW/CON/返场、提交故障、旧paid、Counter次目标离场 | 当前反应操作者、私有计划剥离，Ready首弹触发者 | 真分配0/8伤、冷重启原Shield待选/原确认恢复、桌面/390 |
| Scorching Ray | 120尺3束每升环+1，独立攻击/2d6；V/S/动作/位一次 | 可预分配或逐束选；反伤失能停止剩余射线为既定裁定 | 原逐束/防御/CON/反伤/返场回执复用，受影响共享回归 | 普通/AI/Ready当前控制；AI默认集火 | 已验逐束选择/恢复UI无影响复用，本批准确说明/前端回归/暗处差集 |
| Chill Touch | 120尺生物远程攻击，1–4d8坏死/暴击；V/S/动作无位 | 禁疗/亡灵例外、原caster双期限、可驱散/世界六秒 | 原来源/部分状态、零伤、真Ready/世界耗时/重入 | AI/普通/Ready，实际治疗入口/私有来源 | 真HP94、双期限title、禁疗/亡灵劣势标签、桌面/390/刷新 |
| Shocking Grasp | 触及近战，实际金属甲优势，1–4d8/暴击；V/S/动作无位 | 最终命中禁全部反应至目标next start；不可驱散/世界六秒 | 原攻击/装备事实、零伤、Ready提交前后/世界重入 | Shield先于hit；Ready Absorb被阻；资格源私有 | 真Plate优势19对18、decline后HP94、禁反应/目标start解除、桌面/390 |

适用范围为现有二维5尺战场和已知生物位置，不新增探索射击/未知格猜测/任意三维、敌方自主准备或护盾策略、所有未来高环/子职组合。保留既存英文身份和中文“冰刃”旧名。新命中附效的战外生命周期由真实HTTP和正式世界动作核验，浏览器未重复搭世界场景。浮字/HUD最后修复以保存真实响应做组件渲染，未为动态截图重施法；HMR返回当前caster后，未重新出现的受术者“受限”字样不冒称新截图。

## 证据和现场

证据根 outputs/ai-dnd-p2-143，脚本 work/ai-dnd-p2-143，均在接手聊天目录。A多段、B附效、C独立验收、root共享/UI/整合按显式文件归属合作，无并写冲突。current-test-index.json正式按完整ID去重：727后端、134前端，其中101/10新增；保留72条原失败观察，区分新用例/旧回归/旧证据和源码时点，不是一次同版全库。最终lint/build通过；OpenAPI/types同步，Ready目标列表上限6→11，各法术服务仍单独校验数量。目录24项检查通过，恰有7项签收，goal_complete仍false，历史工程估算口径保持。

真实隔离库 work/ai-dnd-p2-143/ui/acceptance.db：飞弹[同伴、敌人、敌人]，Shield同伴100HP，敌人92HP，caster/同伴1环位各4→3；Chill亡灵94HP、两个部分保留；Grasp骑士94HP，12/2取12+7=19，decline无槽支出/反应消耗，目标next start已清附效。独立只读 ui/verification-first.json 的94项断言通过（不是pytest数量）：22个POST分为11预测、9原游戏命令、2手动原确认重放；精确8次服务器骰，重放未新增伤害/费用/日志，冷库和最后GET一致。记录器无原始WS帧，不作WS实测声明。

八张1280/390有效截图及一张不合格初始视口截图均保留且目视。飞弹待Shield期间实际冷重启，原pending和未掷骰事实保持；纯刷新无POST。HMR后明确点击“刷新法术进度”重放原确认，与自动刷新分开；最后三场纯刷新0POST。定位超时、未展开结束确认、任务闲置误开空白页、手动恢复误算自动POST等脚本失败均保留，修正后读取同一存档，未重seed/重施法。初始Shield别名只在任何施法前修正六个actor的known/prepared；其余身份/HP/资源/回合与manifest未改，前后记录保存。

旧共享回归执行时prepare新增私有class_resources供野形判断，另一轮中AI Counter修复新计划全目标；真反例及后续稳定检查覆盖变化，不说全部旧用例在同一提交执行。两个原文件纯CRLF→原LF另列；最终staged检查另发现两份新飞弹服务为CRLF，已仅归一LF，原失败日志及前后hash/规范化字节相同证明见final-line-endings.json，不因此重跑行为测试。实际UI模块以进程命令/创建时间、源码和行为绑定，非进程内模块hash；完整支持状态标签在UI操作后单独生成/检查，实际截图仍是签收前标签。原139/142库与证据未动。

8113/3113已核身份停止、无监听；Tabbit P2143UI已finish，保留tab590726770，闲置到期/空白页清理有回执。最终本地提交和全部证据hash见 evidence-summary.json。未推送/部署、调用真实模型/生图、修改真人存档/API配置。下一步E01剩余按直接依赖分包，再E02–E13→F→G；PHB132+现有XGE3、其余57扩展/三书101子职业范围不缩减。
