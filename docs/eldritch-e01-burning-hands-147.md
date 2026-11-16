# 第147批：E01 Burning Hands 签收记录

2026-11-16，基线 `c29d8f92561ca5e762dfdf3192d450d1f8bce6ab`。完成燃烧之手（目录名“灼热之手”）及其直接依赖，完整 **12/135**。本地提交与最终文件哈希以接手聊天 `outputs/ai-dnd-e01-147/evidence-summary.json` 为准；旧146及更早报告/现场不重做。

## 已核规则与裁定

官方2014 [Burning Hands](https://www.dndbeyond.com/spells/2021-burning-hands)及[施法通则](https://www.dndbeyond.com/sources/dnd/basic-rules-2014/spellcasting)已核，详情与来源段落在接手聊天 `outputs/ai-dnd-e01-147/c-rules-audit.json`。动作、V/S、自己为原点的15尺锥形；所有范围内生物DEX豁免，3d6火焰，成功一半，每高一环+1d6。半/四分之三掩护为+2/+5，取最高，原施法几何冻结后不从实时地图重算。

第十二项用户裁定已答：沿现有八朝向，以格中心是否落入长15尺、末端宽15尺的锥形判定；轴向0<t≤3格、横向距离≤t/2，边界计入，墙体阻断。原点按正文默认排除，提供明确纳入选项。旧后端90度、前端约113度锥均不是新规则；只更新本法术，不扩大一般锥形能力。

第十三项用户裁定已答：双手作为本法术S手势，War Caster仅免武器/盾占手，擒抱及其他物品不免；真实免S才免该手势。正文描述双手拇指相触，通常S只要求至少一手；War Caster与免S的通则未明确特别解释此法术，所以该组合解释按项目裁定记录。既有服务端可信omit_verbal_somatic路径保留，不接受客户端自报豁免，也不顺手开放当前未开放的Subtle或物品施法入口。原pending资料报告保留，答复见c-ruling-13-addendum。

可燃且未穿戴/携带物体被点燃，无魔法性排除。正文不授予物体3d6伤害，纯点燃不掷伤害骰、不触发Cutting Words。沿第十项已定燃烧政策保存状态，无配置不自动逐轮扣血/蔓延，不再次询问。使用可信作者物体与当前场地绑定，不凭名称或背包创建场景对象。

## 实施边界与分工

- root：几何及名单/原DEX掩护、普通/AI/Ready入口、请求schema/生成文件、双手裁定接入、UI实际场景、最终整合与本地提交。
- A：area_cast/area_spell/ai_area_spell/save_phase四服务，按原快照区分fire/DEX及thunder/CON；三阶段/四父链/CW保持，独立147执行器测试。
- B：独立纯点燃服务及测试、前端锥形/Ready/原点选项/点燃日志。保留object_results通道，以effect=ignition区分，无damage/save/attack字段，不计伤害总和。
- C：官方资料及独立147原生HTTP验收；只读审查，不操作root现场或并写生产。

Ready声明保存相对朝向和原点选择，释放以施法者当时所在格为原点，移动触发者独立。新Burning area_plan版本2保存kind、center原点、direction、include_origin、全目标/对象及save_cover，原施法快照保存DC/骰式/等级/元素。旧Shatter版本1兼容；新标记缺原事实409，旧记录不从实时目录或当前触发者补造。

## 五维验收与证据

| 维度 | 已验结果及范围 |
| --- | --- |
| 目标与成本 | 八方向格中心锥形、墙体、友军、0HP、原点选项；DEX掩护+2/+5、共享火伤及升环、Evasion/Absorb和CW；可信场景物体点燃但不受伤。两手占用、War Caster例外、未付拒绝与已付Ready不补检已验。 |
| 结束与后果 | 瞬时伤害按全体选择→全体伤害→逐目标后果继续；Ready释放清原专注/准备且用反应。纯点燃零骰无CW，不使触发者受伤；后续火焰依既定场景政策。 |
| 保存与重放 | 保存原DC/骰式/元素/方向/名单/DEX掩护，变化后的实时目录或地图不改原事实，缺新事实拒绝。事务回滚、旧Shatter v1、原confirm/反应回执与四次GET已核。原UI重放窗口完整前后行相同、5颗骰不增。 |
| 多人 | 普通及实际AI命令、host转移保存豁免续行、玩家Ready声明/移动释放与敌既存Ready均有原生HTTP；不声称敌自主创建准备策略。公开投影去除内部事实，独立新红例修复human-save暂停时的原掩护映射泄露。 |
| 玩家入口 | 普通方向/误伤预览及准备方向独立于移动触发者完成真实UI；桌面1280和390窄屏已目视。纯点燃原日志多显示伤害0的失败保留，修后真实GET载荷渲染和同DB只读刷新联合通过；不是修后重新施法。 |

相关去重 **146后端/306前端（54/9新增）**，20份有效最终JUnit；14份原失败报告45条观察全部分类，见 `current-test-index-final.json`，不累计旧批次或声称同版全库。A执行器15新、B物体11新、root几何/双手18新、C独立HTTP及隐私10新。严格前端lint/build通过；OpenAPI/types逐字节一致，旧省略字段请求指纹兼容，目录生成及24项既有审计/支持检查通过。

`a-delivery.json`、`b-delivery.json`、`c-http-delivery.json`、`c-save-privacy-delivery.json`、`b-ignition-ui-delivery.json`、`a-schema-consistency.json`与最终独立 `c-final-acceptance.json`绑定各自产物及源码时点。原失败全部保留；双手初次漏实现及错误canonical ID、前端显示、隐私泄漏是真缺陷，夹具/记录器错误另列，不能混作全部生产红例。

## 真实现场及修后边界

独立DB：接手聊天 `work/ai-dnd-e01-147/ui/acceptance.db`，只seed一次，不得重seed或重施法。

- 普通session `a4d535ea-2991-0209-89cc-56ffb8fbdb76`：两次DEX原骰3/18，共享3d6=[4,4,4]。同伴88HP，锥内守卫94HP；锥外/墙后/施法者100HP。木箱30/30且点燃；1环位4→3。
- Ready session `8a214362-9534-a975-cd9b-2a000fef52c5`：原方向东，Bard从(8,8)到(8,9)触发但不在锥内。木箱30/30点燃，Bard100HP、移动5/6、激励剩2、未用反应；caster法术位4→3、释放反应已用、准备/专注清除。该场零新骰，无CW窗口。

共5颗骰，16次玩法相关POST＝8预测＋6原命令＋2精确原回执。`ui/original-replays.json`先校验保存指纹再重放，包含完整前后像；`ui/cold-get-final.json`为修后加载版本四次GET，全部200、完整行一致。前端导航/重连可更新在线时间、session_revision和updated_at；精确差异见 `c-ui-row-differences.json`与A补记，不把浏览器刷新说成整个DB逐字节不变。

`c-ui-first-failed.json`、校正补记及原两张错误图永久保留。A只读机械36/36及补记14/14不覆盖未走的human-save分支；修后C联合差集18/18见 `c-ui-postfix-verification.json`。原脚本定位错误和记录器键名/时区错误单独保留。10张图均目视，含非标准视口归档图；原UI机械、前端修后刷新、后端投影修后GET分别绑定，不宣称捕获原始WebSocket帧。

原backend39468/45980后为加载投影修复更换52104/38112，全部仅使用同147DB的serve入口；最终backend及frontend49312已核身份停止，8119/3119无监听。Tabbit `Burning147UI`已finish保留最终tab590727041，过期后出现的147重复页590727038在归档后关闭，旧批页面未动。最后只读刷新0POST，两个结束回合入口可用。

新证据 `outputs/ai-dnd-e01-147`，脚本 `work/ai-dnd-e01-147`。继续E01剩余，下一小包优先核实Thunderwave正文与直接依赖；Fireball、Lightning Bolt、Ice Storm、Blight等仍未逐项签收，Toll正文门禁保留，不提前E02。随后E02–E13→F→G、57扩展/101子职保持。仅本地，不推送部署、真实模型/生图、真人存档/API配置；Goal既有paused不冒称恢复、不另建或标整Goal完成。
