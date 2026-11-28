# B07 学习、替换与旧档审计

2026-10-30，本地只读审计；运行时基线`57d6eda`。本报告完成的是依赖检查，不是B08完整玩家路线验收。完整官方成长表尚未取得的部分逐项保留来源门禁，不用实现代码自证2014规则。

## 官方证据与机器复核

- [Wizards官方Essentials规则书](https://media.wizards.com/2020/dnd/downloads/dnd_essentials_rulebook.pdf)，印刷页18 / PDF页19：已下载、SHA256留存、Poppler渲染后检查两栏正文和表格。此书只到6级；可独立核对3–6级的戏法/已知法术/法术位数量、法师列表、INT和学习替换基本约束，不能证明7–20级整张表。
- [PHB2014勘误：Fighter p.75](https://www.dndbeyond.com/sources/dnd/sae/players-handbook-2014)：不限学派替换例外绑定3/8/14/20级得到的原法术名额。这个勘误能核对例外身份，不能补齐所有成长数字。
- [来源事实及未决问题](eldritch-spell-learning-sources.json)记录独立期望值。审计脚本输出1–20级**当前代码观测值**，仅3–6级与官方表作独立比较；7–20级明确标为`not_independently_verified_by_full_table`。不得把这些观测值复制为新“官方期望值”。

| 等级 | 官方戏法数 | 已知法术数 | 一环位 | 当前代码 |
| --- | ---: | ---: | ---: | --- |
| 3 | 2 | 3 | 2 | 相符 |
| 4 | 2 | 4 | 3 | 相符 |
| 5 | 2 | 4 | 3 | 相符 |
| 6 | 2 | 4 | 3 | 相符 |

## 逐约束结论

下列文件路径均相对仓库根。表中“已存在”只指代码/既有证据，不声称本次跑过浏览器或真实多人。E00为共同基础预算，避免再按每条约束重复加人日。

| ID | 约束及代码事实 | 缺口/验收动作 | 归属 |
| --- | --- | --- | --- |
| L01 | `third_caster_service`按Fighter/Eldritch Knight/3级准入；`subclass_spell_service.available_spells_with_subclass_bonus`使用Wizard列表；`third_caster_catalog`提供INT | 目录来源/版本和可选名单尚无明确身份；列表正确不代表法术可执行。补官方完整职业正文及反例，不能用其他职业子职扩展污染基础名单 | E00，S01/S04 |
| L02 | `third_caster_service`已有1–20数量/法术位阈值；3–6独立来源相符，3/8/14/20例外阈值与勘误相符 | 7–20完整成长数字未独立核实；旧2→20服务层循环部分使用同一实现表作为期望值。E补官方全文及独立期望，F再验实际完整玩家路线 | E00→F，S01 |
| L03 | `character_starting_spell_service.validate_starting_spell_choices`校验数量、重复、职业表、最高环级；调用`assign_unrestricted_spells` | 现有Stoneskin学派和Animate Dead环级错误会影响合法选法；来源过滤/能力可用性须服务端同源，不能仅前端隐藏 | E00及各法术批次 |
| L04 | `third_caster_learning_service.assign_unrestricted_spells`保存不限学派名额；普通防护/塑能也能占该名额，供未来跨学派替换 | 旧档无元数据时按当前顺序作确定性推断；这是兼容策略，无法证明玩家最初意图。缺目录/改译名不能导致重新分配；E需稳定ID、别名解析及显式兼容记录 | E00 |
| L05 | `character_leveling_service`至多替换1个、旧法术必须已知、新法术不得已知/与本次新学重合；最高环级/职业表检查 | 原不限名额随替换移动，已有受限名额不可借新等级挪入例外；新增目录与来源策略后重验“合法替换、非法替换无成本、换源冲突” | E00→F |
| L06 | 已知戏法列表单独管理；Fighter不要求法师之手，Rogue要求；普通日常准备服务拒绝骑士重新准备子集 | 审计范围为2014单职业；Tasha可选能力不能暗中赋予戏法替换/仪式能力。其他可选/多职业变体另核实，不能用此审计宣称已支持 | E00，Goal9 |
| L07 | `third_caster_spell_access_error`检查已知戏法/法术，接受现有中英别名及已实现Magic Initiate资源路径 | `feather_fall_service`两处基础职业白名单阻挡已学羽落的骑士；反应/探索/AI/Ready入口需逐一核实，知道法术也不等于有免费反应/材料或法术位 | E02及逐项批次 |
| L08 | `character_leveling_service`增量更新法术位，升级不是免费长休；`subclass_choice_service.preserve_learned_resources`保留名额记录 | 新身份/关闭来源后的旧档、休息、换机和旧回执解析必须保留原支出/原选择；不能因GET或兼容转换补满资源 | E00→F |
| L09 | `api/character_progression.py`有锁、当前控制者、session/expected_level、request_id+payload回执及显式JSON持久化；战斗/待定选择阻止升级 | 既有HTTP仅代表部分创建/3→4等路径，未构成完整1→20联机验收。新增来源/身份字段要进入请求指纹，重复/改选、控制移交及提交故障逐项复验 | E00→F |
| L10 | `ThirdCasterSpellChoices.jsx`和`utils/thirdCaster.js`使用服务器规则表，显示受限学派/不限名额与预设调整 | 目前没有书籍策略/稳定身份显示；需要标清来源、尚未实现与阻止原因，桌面和390px选择/恢复不能只看组件测试 | E00及逐项UI→F |
| L11 | 当前注册表和创建/学习/替换入口没有允许书籍/规则版本策略 | 必须先定义“新增学习资格”与“已保存法术的可解析性”两件事；禁用来源不得删除旧法术、重掷、退款或改名额。默认兼容现有三个XGE选项，旧战役不自动启用Tasha可选规则 | E00，Goal9 |
| L12 | 本次只核对Wizard归属、0–4环与学派，不把法师的所有职业特性附赠给骑士 | 仪式标签、法器、材料、长施法、准备动作等使用资格须从职业/专长能力单独核实并测试。学会目录中的仪式法术不自动获得仪式施法能力 | E00/E09 |

现有证据入口：`backend/tests/unit/test_third_caster_learning.py`、`test_character_starting_spell_service.py`、`backend/tests/integration/test_third_caster_endpoints.py`；新增来源保护在`test_eldritch_spell_audit.py`。最终实际运行结果见[B07签收报告](eldritch-spell-b07-audit.md)。

## 来源问题及实施门禁

| ID | 未决内容 | 对实现/验收的影响 | 处理预算 |
| --- | --- | --- | --- |
| S01 | 官方PHB2014奥法骑士完整7–20成长表/相关正文 | E00先取得并逐项核对，F不得凭现有循环测试签收。已有不依赖该正文的稳定ID、加载/兼容工作可先做 | 包含E00的4–8工程人日；访问等待不计工时 |
| S02 | 9项非SRD PHB正文/勘误 | 名称/环级/学派已由官方索引核对，逐法术细节仍待官方2014正文；对应E批次不能凭记忆晋级 | 已在逐项区间与低置信度标记内，取得正文后重估 |
| S03 | XGE45/TCE15正文/勘误 | 索引不等于完整法术定义。已存在3项修复归E，剩余57项在Goal9核实后归Goal10–12；不删扩展范围 | 见机器表；访问等待另记录 |
| S04 | TCE 可选新增法师名单及第三施法者适用条件 | [第 350 批核实](eldritch-tce-additional-wizard-spells-350.md)原书 23 项，0–4 环有 19 项，4 项在原 192 项之外。明文为 1 级法师可选特性 | Goal9 仍需分开处理战役选择、个人取得特性与第三施法者适用策略，并独立验收 |

来源无法取得时保留具体门禁，继续可独立完成的E基础；不把未核实条目标成完整支持，也不通过2024/论坛或用户角色卡补空。D允许明确列出无法核实项，因此本表可以完成**审计**；上述问题仍是E/F及扩展阶段的真实验收前置条件。
