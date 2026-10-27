# Goal 3.1-B：放逐返场与世界状态

启动：2026-10-27。工具 Goal 已 active；基线为 A2 验收提交 `19cdaaa5857bd7c5521b79472f54084ee227a75f`。本页是 B 的执行清单，不是完成声明。只本地开发，目录保持 unsupported；完成 B 后进入 C 联合验收，再按总表 D→E→F→G 推进。

## 已核对的规则与项目边界

- [2014 放逐术](https://www.dndbeyond.com/spells/2010-banishment)：提前结束要返回；异位面原生目标持续完整一分钟后不由本法术带回；原位置被占时使用最近空位置。现有十轮计时、未知原生位面按当前位面、20×12 确定性选格与满图 return_pending 的项目裁定保留。
- [2014 战斗规则](https://www.dndbeyond.com/sources/dnd/basic-rules-2014/combat)：传送不触发借机；准备响应取决于事先指定、可感知的条件。返场不会沿原位置到落点之间逐格走路，也不能使用放逐前原格冒充返场前一格。
- [2014 Sage Advice](https://www.dndbeyond.com/sources/dnd/sac/sage-advice-compendium)：区域进入不必自愿，但应逐效果遵守触发条件和次数。该说明本身未专门裁定放逐返场；本项目的落点危险与 Ready 映射必须在实现时明确记录，不能把推论标成规则原文。
- 不把现有普通格子危险冒充所有区域法术。固定 Ready 条件只有 any_movement、enters_reach、leaves_reach；任意自然语言条件不是已有执行器能力。
- 战斗结束不补足一分钟，未完成放逐提前返回；这仍是现有明确简化。跨位面冒险不在 B 中，但实际离场角色必须有明确可恢复的状态与玩家提示，不能被清成死亡或留下失去父账本的等待。

## 已完成的入口审计

| 入口 | 当前事实 | B 必须补齐 |
| --- | --- | --- |
| combat_banishment_service._finish_target | 恢复位置、位面及本次失能，或保存 return_pending/departed；不执行落点后果 | 为成功返场保存一次性事件，区分位置恢复和后果完成 |
| end_banishments_for_caster | 同一次施法的目标顺序返回；专注级联也可进入此函数 | 多目标、级联与原事务的顺序，不因再次进入而重复后果 |
| advance_banishments / retry_banishment_returns | 写命令时到期或重试；GET 不推进 | 到期与待落点恢复共用同一返场事件身份 |
| combat_banishment_hooks | 回合开始先推进放逐；专注结束钩子合并敌人引用并写日志 | 防止钩子里的新等待随后被重置、覆盖或留在无人能继续的状态 |
| turns._advance_turn / ai_turn_utils._advance_turn | 放逐到期后重置新行动者状态，再处理危险和其他回合开始效果 | 明确返场后果、重置/Ready到期、回合开始危险的次序，保留父回合 |
| finish_combat_banishments | 普通、手动、AI、作者目标结束均有调用；无空格阻止删战斗 | 有返场后果时也不能先删父战斗；不能把目标结束入口误报为未接入 |
| world_entity_reconciliation.sync_npc_combat_state | 仅更新 HP/dead/life_state；身份匹配有防重复模板保护 | 位面与场景去向同步，不通过名字错误合并多个怪物 |
| public_gameplay_state / WorldEntity | state 为扁平字段且公开；statistics 被剥离 | 私有原生位面、恢复位置、施法身份不能直接塞进公开 state |
| CharacterRoster.party | 队伍身份独立于当前人类/AI控制权；仍返回全部成员 | 保留角色所有权与身份，区分在队、当前场景可行动和异位面离场 |
| know_your_enemy_service | 已按 NPC 的 current_plane 与当前位置检查 | 世界同步后不能继续观察已不在当前场景的 NPC |

审计为只读；以上缺口尚未实现。A2 的 2340 后端/319 前端结果不计为 B 验收。

## 依次实施与退出条件

1. **B1：返场事件与触发裁定。** 固定持久事件身份、落点与阶段；明确落点危险和三种现有 Ready 条件的返回语义。为成功返回、全图无空格、腾位重试、多目标、同回合重复调用建立测试。不能用每次扫描现场重新生成事件。
2. **B2：持久续算与父事务。** 将真人/AI的危险豁免、伤害防御、专注及有效准备响应接回原命令；覆盖到期、专注中断与两类战斗结束。原骰、支付、HP和回执保持；等待时禁止越过或删除父战斗。验证当前操作者、HTTP/WS隐私、重载、重复请求和提交前后故障。
3. **B3：队伍与 NPC 世界状态。** 同一事务同步暂离、等待返场、已返场和满时限离场。保存实际位面、原场景及必要恢复依据，公共投影只显示玩家有权知道的信息；不改死亡、角色所有权或虚构目的场景。完成玩家后续操作/提示与旧战斗标记清理，不只添加一份无消费方的数据。
4. **B4：有限范围联合验收。** 真实数据库/HTTP覆盖单人、AI、双人控制交接与跨入口恢复；相关前端测试、strict lint/build、OpenAPI/types、文档、稳定生产版本与本地提交齐备。逐项核对 B 目标后才能关闭；C 另验整体体验和是否开放目录。

所有新发现问题归入以上四项；不在 B 内追加新法术、通用三维地图或任意 Ready 条件解释器。若既有入口需要公共基础修复，说明其对 B 的实际影响并纳入对应证据。完成条件不因测试数量多而自动满足。

## 证据

- A2 完成和 B 创建的工具回执：工作区 `outputs/banishment-pushing-aftermath-a2-20261027/goal-transition.json`。
- A2 版本、51 文件2340项、前端7文件319项、12项完成审计及本地提交：同目录 verification-summary.json、completion-audit.json。
- B 当前仅完成规则查阅和入口审计；无 B 生产代码或新测试结果。
