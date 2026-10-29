# Goal 3.1-B：B1–B4 联合验收

2026-10-30。本页按原 Goal 的退出条件签收 B1–B4。B 的基线为 A2 提交 `19cdaaa5857bd7c5521b79472f54084ee227a75f`；本轮生产版本为 `01ead39064a54c44024b28f7718605e12ff171eb`，横扫专项提交为 `65ee342dbe286c6c32d46ee71ec65baaa15d2b19`。联合回归期间未修改生产代码；门禁已全部通过，提交后的文件哈希、最终HEAD和逐项用例身份保存在证据目录。

## 逐项核对

下表的路径均相对 `backend/`。每一行的测试纳入同一稳定生产版本的联合回归。过去各批的结果保留在[执行记录](banishment-return-world-b.md)，不与本次数字相加。

| 原条件 | 实现与已核对行为 | 本轮证据入口 |
| --- | --- | --- |
| B1：持久返场身份、落点、阶段 | `combat_banishment_return_event_service` 由战斗、施法、目标形成唯一身份；落点与危险、Ready 声明保存于原账本，GET 不推进、不重建。新施法生成新事件，多目标先完成各自占位再捕获触发。 | `tests/unit/test_banishment_return_events.py`；`tests/integration/test_banishment_return_events.py` |
| B1：触发裁定明确 | 可见返场匹配现有 any_movement／enters_reach，不匹配 leaves_reach；不存在从放逐前格走回落点的路线，不触发这段虚构路线的借机。来源失能、异位面、不可见、已花反应或 Ready 已到期时不捕获；释放再验当前条件。 | 事件单元测试；`tests/integration/test_banishment_return_ready.py`、`test_banishment_return_order.py` |
| B1/B2：无空格与重试 | 20×12 确定性最近空格保留；无空格保存 return_pending，不删战斗。显式结束保留原请求，落点等待允许正常行动改变棋盘；腾位后继续同一请求，之前已付伤害不重复。 | `test_banishment_return_commands.py` 的 full_board、partial_return_placement；前端 `useCombatReturnCommand.test.js` |
| B2：到期、回合开始与专注中断 | 返场危险先于新回合普通危险和困惑等后续效果；同一落点的回合开始普通危险去重。危险／专注等待保持原回合，既有 Ready 到期先清理。 | `test_banishment_return_hazards.py`、`test_banishment_return_order.py`、`test_banishment_return_commands.py` |
| B2：主动攻击与 AI 连击 | 原攻击已经支付的伤害、骰和资源保存；返场子选择完成后继续原攻击收尾或 AI 剩余攻击，不再请求模型。 | `test_banishment_return_active_attack.py`、`test_banishment_return_ai_attack.py`、`test_banishment_return_enemy_ai.py` |
| B2：主动／AI／准备施法及射线 | 原施法、护盾／减伤／豁免／专注／伤后反应等待和逐束射线互相续接；准备法术保留预付费用。准备近战法术寒甲反伤在命中时保存，双方专注与返场按顺序处理。 | `test_banishment_return_spells.py`、`test_banishment_return_ai_spells.py`、`test_banishment_return_rays.py`、`test_banishment_return_ready_rays.py`、`test_banishment_return_ready_damage.py`、`test_ready_contact_retaliation.py`、`test_ready_damage_defense.py`、`test_ready_damage_aftermath.py` |
| B2：普通／反应／准备移动与推离 | 原剩余路线、移动预算、已付战技成本及父子回执留存；连续危险、Ready、命中战技、斥责及返场恢复后只走未完成部分。 | `test_banishment_return_moves.py`、`test_banishment_return_reaction_moves.py`、`test_banishment_return_owned_moves.py`、`test_banishment_return_nested_moves.py`、`test_banishment_return_nested_maneuvers.py`、`test_banishment_return_nested_pushes.py`、`test_banishment_return_movement_hit.py`、`test_banishment_return_pushing.py`、`test_banishment_return_ai_pushing.py`、`test_banishment_return_push_rebuke.py` |
| B2：横扫第二目标 | 主动、准备、借机和 AI 横扫真实伤害打断第二目标的放逐专注；返场危险、准备攻击和护盾等待接回原伤害／移动／AI 计划。人物与怪物第二目标均验证。 | 新增 `test_banishment_return_sweeping.py`、`test_banishment_return_ai_sweeping.py`，以及原主动／反应／AI 横扫文件 |
| B2：传奇、巢穴与战斗收尾 | 保留原 Boss 动作窗口及费用；护卫／护盾／专注／斥责后继续返场。普通、手动、AI 与作者目标结束均在清理前完成返回；由结束其他放逐产生的新返场继续排队。 | `test_banishment_return_boss_actions.py`、`test_banishment_return_commands.py`、`test_banishment_lifecycle.py`、`test_automatic_encounters.py` |
| B2：重载、并发、事务故障 | 原父命令和子选择回执持久化；重复请求复用原结果。提交前失败回滚，提交后丢响应读取已提交结果；过时战斗／回合／事件身份拒绝并保持状态。 | 各父入口的 HTTP 故障用例；横扫新增6项提交前后故障；`test_banishment_return_hazards.py`、`test_banishment_return_commands.py` 的绑定与跨战斗测试 |
| B2/B3：当前操作者与私有数据 | 控制交接后旧用户不能提交，新用户可读取并完成原选择；HTTP／WS 只发有权看到的提示和当前版本，内部返场、移动、Boss 帧及 NPC 位面资料不公开。 | 各父入口 controller／handoff 用例；横扫新增3项；`test_banishment_world_reconciliation.py`；`test_state_revision_service.py` |
| B3：状态和世界事实 | active、return_pending、returned、departed 分开保存；同位面提前返回与异位面满时限离场分开处理。实际 HP、位面、场景及角色归属保留；战后将 departed 转为世界在场标记，不改成死亡。 | `test_banishment_world_presence.py`、`test_banishment_lifecycle.py`、`test_combat_banishment.py` |
| B3：消费方与后发现 NPC | 队伍名册保留离场角色；探索、休息、AI 上下文和新战斗使用在场成员。NPC 按稳定身份绑定，不按同名／共享模板合并；叙事不能重建离场对象或抹掉实际伤势。前端显示离场状态、保留人物资料，禁止本地交谈并支持切换在场队员。 | `test_banishment_world_presence.py`、`test_banishment_world_reconciliation.py`、`test_character_roster.py`、`test_entity_visual.py`；前端 PartyHud、AdventurePeople、useAdventureSession／Actions |
| B4：可复现门禁与版本 | 后端80文件3013项、前端全量234文件2292项、strict lint、build、OpenAPI113/types全部通过；契约无差异。命令、退出码、XML、源码哈希和本地提交可复核。 | 工作区 `../outputs/banishment-b4-20261030/` 的 verification-summary.json 与 completion-audit.json；本地SQLite／模拟AI，不是公网或PostgreSQL验收 |

## 保留的明确边界

- 这是已记录的 2014 体系项目裁定：十轮时钟、未知原生位面按当前位面、有限二维棋盘、战斗结束提前终止未完成放逐、固定 Ready 条件映射和普通格子危险。未将这些标成全部 RAW 区域法术、任意自然语言准备条件或跨位面冒险。
- return_pending 的恢复依赖实际出现合法空格；不以静默删除角色、穿墙落点或伪造死亡解除等待。永久 departed 保留世界事实和角色卡；本 Goal 不新增跨位面营救系统。
- 旧档只迁移实际可确认的身份及离场事实，不按同名猜测 NPC。缺失目标等不一致数据保留原账本并报告冲突，不虚构目标完成返回。
- 本轮没有真实模型、浏览器实机、PostgreSQL、线上站点或真人存档验收。桌面／窄屏、完整单人／AI／双人体验及是否开放目录属于 C。
- 放逐目录继续 `unsupported`。B 的通过不等于奥法骑士法术目录、完整战士或 PHB／Xanathar／Tasha 三书目标已完成；后续顺序仍为 C → D → E → F → G。


## 最终结果

- 后端80文件 **3013 passed**，无失败、错误或跳过；pytest用时 **1588.310s**，含启动的命令用时 **1629.58s**。本次是完整重新运行该80文件集合，不是将历史通过数相加；包含横扫新增35项。它是B相关回归，不称后端整库。
- 前端全量 **234文件／2292 passed**，无失败或跳过；strict lint、build（命令用时5.5s）、OpenAPI **113**／types通过，生成契约相对本批生产基线无差异。
- `run_checks.py`、`backend-files.json` 固定本次集合；`production-before.json` 与最终源码比较；`verify.py --finalize` 校验退出码、每个测试文件实际运行、工作区／Git哈希和干净提交；`make_audit.py` 将上述14项人工代码核对关联至真实XML用例身份。
- 联合回归无中途生产修订或失败补算。横扫开发期夹具修正及各历史批次原始失败保留于原记录，不改写为首次全绿。

B 的原退出条件在上述范围内已满足。C继续完成桌面／窄屏、单人／AI／双人操作和断线恢复的整体验收；目录在C签收前保持unsupported。完整战士和三书目标不随B关闭。
