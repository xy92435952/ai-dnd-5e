# 修复术联合验收

2026-11-01，Goal3.1-E / E00-4b 第四十六批（总第六十五批），基线 `969da92`。**普通修复闭环已有可复查证据；完整法术尚未签收，0/135不增加。** 本文把分散记录归并为同一验收清单，不替代未完成分支，也不把服务端拒绝未支持选项算作实现。

## 规则与当前实现

按[2014修复术](https://www.dndbeyond.com/spells/2187-mending)：触及、一分钟、V/S/M（两块磁石）、瞬时效果，一次修补各方向不超过1尺的一处破损。可修补魔法物品或构装的实物损坏，不恢复魔力。当前构装修复不恢复HP或复活；作者须声明可信破损与部件，程序不从叙事猜测尺寸或凭空生成物件。

[2014施法章节](https://www.dndbeyond.com/sources/dnd/basic-rules-2014/spellcasting)要求长施法逐回合投入动作并维持专注。项目将探索离散为六秒时段，战内按真实回合，第一次动作记第一个时段；这是已有时钟约定，不把真实鼠标点击速度当游戏时间。

本批按[2014职业章节](https://www.dndbeyond.com/sources/dnd/basic-rules-2014/classes)补齐修复术的状态资格：狂暴禁止施法并立即中断长施法；野兽施法不提供材料；20级大德鲁伊对自己的修复术可豁免全部成分。该豁免不授予学习资格、不借用其他职业魔法学徒来源、不扩展到未审法术。没有成分的施法不提供反制触发：这是结合大德鲁伊和[官方Sage Advice的施法可感知解释](https://www.dndbeyond.com/sources/dnd/sac/sage-advice-compendium)作出的判断。

## 联合证据矩阵

下表“已验”均限写明的路径；测试在本批当前生产代码上运行。后端文件均位于 `backend/tests/`。单浏览器、ASGI多用户测试与真实双设备不能互相替代。

| 验收项 | 当前证据 | 结论 |
| --- | --- | --- |
| 稳定ID、中文/英文学习与已学资格 | integration/test_mending_admission.py 的真实建角与修复；原学派/数量限制测试 | 已验；不宣称全部特殊来源 |
| 普通五职业、第三施法者、魔法学徒 | admission 的五种专长来源与骑士；mending_focus 的牧师/德鲁伊/吟游诗人真实初始装备；Wizard/Sorcerer材料与来源单元 | 路径分别有证据；不能把单元等同各职业完整建角验收 |
| 有效材料、法器、满手、佩戴与盾徽 | unit/test_mending_focus.py、unit/test_holy_symbol.py、integration/test_holy_symbol.py | 已验当前列明法器；特殊来源和其他变体仍有缺口 |
| 物品、世界物件、构装、破损尺寸和无HP收益 | integration/test_mending_executor.py、test_mending_targets.py、test_construct_mending.py | 已验可信身份与当前二维位置模型 |
| 散片、转交、落地/拾取、重入不重生 | integration/test_mending_fragments.py、test_mending_targets.py；第69批test_mending_nested_symbols.py | 已验对应真实物品路径；嵌套圣徽独立目标/拆装/精确合并已验，详见独立报告 |
| 施法中目标离开、最后触及、世界事件移除 | targets 的 move_away、final_world_event、external_item 等用例 | 已验；不把同场景当可触及 |
| 十轮、额外动作、共享时间、战斗进出 | integration/test_long_casting_actions.py、test_long_casting_clock.py、test_ai_long_casting.py | 已验现有六秒约定 |
| 专注结束、中断、重新开始与旧终态 | integration/test_long_casting_lifecycle.py；本批 acceptance 的 state_change/rage | 已验，旧请求不复活、不取消后来施法 |
| 狂暴与野性变身资格 | integration/test_mending_acceptance.py，新增32项中的23个HTTP；unit/test_mending_casting_state.py 9项 | 已验本批修复术分支；不是所有法术/狂暴能力完整验收 |
| 大德鲁伊无成分、同职业来源与反制可感知 | acceptance 的十轮、AI接续、探索/战斗反制正反例；state 单元 | 已验当前单职业来源；多职业尚无完整等级来源模型 |
| 单次成本、提交前后故障和原请求重放 | executor/fragments/constructs/lifecycle/handoff；acceptance 的rage故障与旧回执 | 已验相应故障点；本批不重复制造此前所有故障 |
| 单人、AI接续、当前控制者与角色转交 | integration/test_long_casting_handoff.py、test_ai_long_casting.py，实际controller/leave/claim API | 已验HTTP多用户；本批未新增双浏览器实玩 |
| 旧v1/v2目标与缺省字段 | targets 的version参数，fragments 的旧snapshot，lifecycle的持久重载 | 已验历史格式；不支持任意未知executor版本 |
| 普通即时/Ready旁路 | admission 的spell-roll/spell/ready-action拒绝，不支付资源 | 一分钟不能Ready，这是合法拒绝 |
| 超魔 | 第66批完成正式学习；第67批31个专项包含于771相关回归，远程30尺/散片、精妙保留M/反制、一次费用、AI十轮/正式交接与旧请求兼容，详见[mending-metamagic-acceptance.md](mending-metamagic-acceptance.md) | 已验修复术远程/精妙限定路径；瞬发/延时不适用仍422。其他法术的这两项效果未实现 |
| 桌面/手机及存档恢复 | 第62–64批目录/盾徽的丢响应与跨进程恢复；本批1280px限制提示、390px十轮与冷读 | 已验所列样本，不重述成完整联网认证 |

本批后端两组893+232=1125个不同用例、40文件全部通过，无跳过；新增32（9单元、23集成）。两组文件不重叠。前端相关2文件23项、strict lint零警告、Vite build4.43秒、OpenAPI124路径/types通过，前端源代码与三份生成契约均未改。不是全仓重新回归。

基线新HTTP20项中14失败/6通过，复现状态限制、豁免和狂暴即时中断缺口；实现后20全过，再增加9单元、两阶段rage故障和AI整轮，共32新增纳入最终回归。证据保留在 `../outputs/eldritch-e00-mending-acceptance-20261101/`，`final.xml`、`joint.xml`与`test-summary.json`共同列出实际集合；`source-hashes.json`和`commit.json`绑定最终本地提交。

## 仍须完成的验收项

第82批补充：[移动中保持接触](mending-contact-walk-acceptance.md)已验普通/主动反应逐格路线与探索靠近的原接触迁移，含准备攻击暂停、多人控制交接、故障重放、桌面/390px盲触完成。全程触及静止目标才保留；未知位置摸索、跟随移动目标与完整三维仍待续。M34/82、完整0/135不变。

第79批补充：[施法前触摸确认与失效](mending-precontact-acceptance.md)已接正式HTTP/页面、探索6秒/战斗完整动作、保存重载与丢响应重启恢复。可信探索写入和正式修订提交会清除位置/持有者/权限变化后的接触，旧回执和旧施法执行对象不能重新授予；正式控制交接后可盲触开始新施法。逐步战斗位移、同事务中未持久化的多次转交、移动中保持接触及未知位置摸索仍待续，不能据此完成第5项或增加完整法术计数。

第78批补充：[开始触及后的盲触续行](mending-contact-acceptance.md)已完成。v5只记录本次普通/精妙施法开始时真实目标与部件接触，支持原位置上的目盲/隐形/雾遮蔽续行；角色/物件/场景或权限变化不借用记录。远程和v1–v4不补造接触，不能给新施法使用。独立摸索/接触、移动中维持接触、完整连续空间感知仍待续；不增加完整法术计数。

第77批复核：下表第2、3、5项以本段更新为准，原第65–70批记录保留作历史。第76批已将护甲限制接入普通/两步/AI/准备声明/反应新施法，见[护甲共用验收](armor-spell-casting-acceptance.md)。第71批[高等精灵戏法](high-elf-cantrip-acceptance.md)、第72–73批[书契学习](pact-tome-learning-acceptance.md)与[影之书生命周期](pact-tome-lifecycle-acceptance.md)、第74–75批[魔法奥秘玩家流程](magical-secrets-player-acceptance.md)已有正式创建/成长/保存与对应执行证据，多职业仍未完成。第77批完成自动目标感知一致性、感官范围/隐形、自身盲触、隐藏信息隔离与页面重启恢复，见[感知验收](mending-perception-acceptance.md)；外部目标接触记录与复杂三维仍未完成。

| 顺序 | 缺口及当前证据 | 实现/验收要求 |
| --- | --- | --- |
| 1（已完成本路径） | 第66批正式学习，第67批远程/精妙长施法、一次术法点、30尺/成分替换、M反制、复验、旧请求及UI恢复已验 | 当前只覆盖修复术；距离沿用二维网格与独立高度差。其他超魔法术与完整几何不借此签收；继续第2项 |
| 2（基础及共用入口已接，来源仍待续） | 第68批修复术护甲资格、第76批普通/两步/AI/准备声明/反应新施法及怪物原装备依据已验，详见[mending-armor-acceptance.md](mending-armor-acceptance.md)与[共用验收](armor-spell-casting-acceptance.md) | 战争/自然/风暴/剑术额外授予仍待2014正文核验，兼职业/护甲专长和正式穿脱耗时未接；旧盾牌状态语义仍需统一，不能标全部护甲规则完成 |
| 3（来源及若干正式学习路径已验） | 第70批职业/魔法学徒与v4来源绑定；第71批高等精灵、第72–73批书契/影之书、第74–75批魔法奥秘正式学习及对应修复执行已验，证据见上方最新复核 | 多职业及其他特殊来源仍待逐项验收；旧v1–v3不伪造历史来源，不能把现有几种学习路径视为所有特殊来源已完成 |
| 4（现有盾徽结构已验） | 第69批候选、真实定位和精确写回识别holy_symbol；32新增含拆装/转交、散片、故障/重放、AI与正式多人接手，桌面/390px重启恢复已验，详见[mending-nested-symbol-acceptance.md](mending-nested-symbol-acceptance.md) | 可直接修补可信破损挂载圣徽，身份随拆装/转交保持；不含任意容器递归、完整感官或正式装配耗时，不据此签收完整修复术 |
| 5（自动感知、原施法盲触及施法前检查已验） | 第77批感知与自身盲触；第78批v5原施法接触；第79批付费独立检查、盲触新施法与交接/重启；第80批17处实际位移、转交/落地/拾取/收起/召回/盾徽事件及旧快照/重放失效，见[事件验收](mending-contact-events-acceptance.md)；第81批补出售/消耗/投掷回收/材料支付/装备变更，见[物品验收](mending-inventory-events-acceptance.md) | 第82批普通/主动反应步行及探索接触保持已验，见[步行验收](mending-contact-walk-acceptance.md)；继续未知位置摸索、跟随移动目标与复杂三维，保守拒绝仍是实现边界 |
| 6 | 本批状态修复只覆盖修复术；rage入口立即清理长施法hold，尚未在这里重构所有普通专注法术及返场父链 | 留在共用施法/专注退出清单；不能据本批称所有狂暴和大德鲁伊法术已完成 |

第77批后的下一步是外部目标的可靠接触/已知位置与失效，再续第2项来源核验及共用专注退出清单；高等精灵、书契、魔法奥秘已有正式学习路径，详见本节最新复核。修复术完整签收仍须消除适用缺口，E00-4c/d与E01–E13继续保留，不能因为本文完成而跳到F/G。M34/82、完整0/135保持；其他134项、57项扩展和三书101子职/高环范围不减。下方浏览器样本和上方1125项统计保留第65批历史边界，第67–77批新增证据见独立验收文档。

## 本批浏览器样本说明

仅localhost8034/3034与新SQLite；初始角色经真实HTTP创建，随后用可信测试脚本调整为Druid19/20、狼形态、沉默、双手持装备并移除材料。这是状态分支夹具，**不是19→20级真实成长证明**，其余原职业资源仍保留作无意改写检查。桌面19级显示明确拒绝；20级390px开始并逐次完成十轮，只修split，dent保持；狼形态时长100→90、HP10/金币20/一环位2保持、专注清除。

十个原施法请求重放及停服冷读一致，共20条请求；未新增丢响应/重启注入，该部分沿用第62–64批证据与本批HTTP回归。截图已目视检查，手机文档宽390；验收页关闭、视口恢复，仅终止本批归属已核对进程，端口无监听。没有调用真实模型/生图、修改真人存档/API配置、推送或部署。
