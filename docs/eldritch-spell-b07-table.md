# B07 逐项目录与现有执行链审计

由 `backend/scripts/audit_eldritch_spell_catalog.py` 生成；审查输入在 `eldritch_spell_audit_reviews.py`。

这是来源/代码审计检查点，不是完整规则验收。估算仍待拆批，D未完成。完整五维审查、证据路径和别名见JSON。

## 现有条目（45项及1项误标环级）

| 环级/法术 | 来源 | 产品标签 | 实际差距/边界 |
| --- | --- | --- | --- |
| 0 · 酸液飞溅 / Acid Splash | PHB2014 | simplified | 当前单目标校验拒绝第二目标；须实现两目标相距5尺及分别豁免，不能改成2024范围版本。 |
| 0 · 冰刃 / Chill Touch | PHB2014 | simplified | 无命中后的禁疗时钟与亡灵对施法者攻击劣势；中文“冰刃”也易与Ice Knife混淆。 |
| 0 · 幻光术 / Dancing Lights | PHB2014 | unsupported | 四个独立光源、间距/组合、附赠移动、亮度和专注到期均未接入。 |
| 0 · 火焰射线 / Fire Bolt | PHB2014 | simplified | 生物伤害/成长可用；物体目标及未穿戴可燃物点燃没有权威场景效果。 |
| 0 · 光明术 / Light | PHB2014 | narrative | 物体附着、拒绝目标的DEX豁免、亮/暗光半径及同施法者替换旧光源未执行。 |
| 0 · 法师之手 / Mage Hand | PHB2014 | narrative | 独立手位置、10磅限制、动作操控、距离消散和物品权限/交互未执行。 |
| 0 · 次级幻象 / Minor Illusion | PHB2014 | narrative | 声音/物体影像选择、调查检定/识破者私有视图、物理穿透和1分钟结束未执行。 |
| 0 · 毒液喷射 / Poison Spray | PHB2014 | simplified | 2014近距CON豁免伤害可走通用分支；需补同伴/准备/接战中距离与无成功伤害的专项验收。 |
| 0 · 预知 / Prestidigitation | PHB2014 | narrative | 不同效果时限、最多三个持续效果、物体变化和主动解除未执行；中文“预知”误导用途。 |
| 0 · 霜能射线 / Ray of Frost | PHB2014 | simplified | 命中后的减速10尺与来源下一回合开始结束未接入。 |
| 0 · 电击抓握 / Shocking Grasp | PHB2014 | simplified | 金属护甲优势及到目标下一回合开始禁反应未接入；描述把金属护甲泛化为全部穿甲。 |
| 0 · 法力打击 / Toll the Dead | XGE | simplified | 目前固定d8成长，未执行目录描述的受伤目标切换d12；施法时目标HP快照未接入。XGE正文尚待官方来源核实。 |
| 1 · 吸收元素 / Absorb Elements | XGE | simplified | 已有抗性到下回合开始、近战附伤和过期；非射线伤害入口仍有反应缺口，选环仅自动最低。 |
| 1 · 灼热之手 / Burning Hands | PHB2014 | simplified | 锥形与DEX半伤已有通用处理；所有生物收集、引燃可燃物及成分双手要求未完整落实。 |
| 1 · 侦测魔法 / Detect Magic | PHB2014 | narrative | 10分钟专注、30尺感知/动作查看可见灵光、穿透材料限制、仪式及私有发现未执行。 |
| 1 · 跌落之羽 / Feather Fall | PHB2014 | simplified | 实际类白名单只含Bard/Sorcerer/Wizard，阻止已学此术的奥法骑士/诡术师；陷阱一次免伤未建60尺每轮下降/1分钟状态。 |
| 1 · 魔法护甲 / Mage Armor | PHB2014 | simplified | 已有队伍生物战内/外8小时效果、穿甲结束和施法者动作解除；非队伍目标、愿意接受、成分和重复施法独立来源仍有限制。 |
| 1 · 魔法飞弹 / Magic Missile | PHB2014 | simplified | 全部飞弹集中一个目标且合并伤害/专注/濒死事件；需逐弹分配和同时命中裁定。已有护盾免疫链。 |
| 1 · 护盾 / Shield | PHB2014 | simplified | 多个普通/AI/准备入口已有持久选择和1–9环选环；怪物决策、完整成分与其他资源来源待补。 |
| 1 · 睡眠 / Sleep | PHB2014 | simplified | 有HP池、友军排序、免疫、叫醒/受伤解除；装备掉落、物体/位置细节和全部入口组合未完整。 |
| 1 · 雷鸣波 / Thunderwave | PHB2014 | simplified | 只结算CON伤害；失败推10尺、无人持有物品位移与300尺声响未落实，模板原点需复验。 |
| 2 · 失明/耳聋 / Blindness/Deafness | PHB2014 | simplified | 映射固定blinded，没有deafened选择；升环目标上限未专门校验，需独立来源与重复豁免测试。 |
| 2 · 隐形术 / Invisibility | PHB2014 | unsupported | 升环多人、装备随身隐形、攻击/施法结束、发现与不可见目标交互未接成施法链。 |
| 2 · 幻象分身 / Mirror Image | PHB2014 | unsupported | 描述误把转移d20阈值写成分身AC；需3/2/1分身转移、10+DEX的分身AC与感官例外。 |
| 2 · 冥界步伐 / Misty Step | PHB2014 | simplified | 专用瞬移已接30尺可见空格和附赠动作；落点危险/准备触发跨入口仍需本法术复验。 |
| 2 · 灼热射线 / Scorching Ray | PHB2014 | simplified | 逐束选目标/命中/减伤/专注/反伤已有K28专项；准备首束触发目标、AI集火和受反击后停止射线为已声明边界。 |
| 2 · 暗影刃 / Shadow Blade | XGE | simplified | 目录把“创造剑”直接作为一次近战法术攻击，未建武器身份；公开索引时长1分钟而描述8小时。持握/投掷/召回和升环细节需官方2014正文核实后实施。 |
| 2 · 碎裂术 / Shatter | PHB2014 | simplified | 描述“无机物自动失败”不正确；无机物生物为CON劣势，非穿戴携带非魔法物体也受伤；目前缺类型/物体执行。 |
| 2 · 蜘蛛爬行 / Spider Climb | PHB2014 | unsupported | 攀爬速度、墙/顶面位置、空手条件解除与坠落事件缺乏可达执行链。 |
| 2 · 网 / Web | PHB2014 | simplified | 只有初始restrained+专注；未建立区域、每回合/进入豁免、动作逃脱、支撑/燃烧与困难地形，不能把600轮状态当完整网。 |
| 3 · 操控死者 / Animate Dead | PHB2014 | unsupported | 官方2014为3环、1分钟施法；目录误标5环/动作，因而逃过仅筛0–4环的初次库存。尸骨目标、召唤实体/控制24小时/续控与专属命令未接入。 |
| 3 · 反制法术 / Counterspell | PHB2014 | simplified | 实际高环分支是施法属性检定，目录误写“法术攻击”；当前自动选有用最低环，反制链及可选检定/法师特性仍需验。 |
| 3 · 消除魔法 / Dispel Magic | PHB2014 | simplified | B05已验战场生物逐来源环级驱散；物体/独立场景魔法/战外与额外可选检定仍未实现。 |
| 3 · 恐惧术 / Fear | PHB2014 | simplified | 已有来源恐惧/视线下劣势与无视线回合末豁免；丢持物、必须Dash远离、安全无路例外未形成完整强制行动链。 |
| 3 · 火球术 / Fireball | PHB2014 | simplified | DEX半伤/伤害成长已有；范围所有生物、绕角扩散与可燃物点燃仍需修补/验收。 |
| 3 · 飞行术 / Fly | PHB2014 | unsupported | 60尺飞行、立体位置/坠落、升环多人及专注断开后的降落没有可达完整施法流程。 |
| 3 · 闪电箭 / Lightning Bolt | PHB2014 | simplified | 目录range=30格相当150尺，但正文线长100尺；自身原点/方向、100尺线所有生物及点燃需结构化校验。 |
| 3 · 缓慢术 / Slow | PHB2014 | unsupported | 存在通用slowed重复豁免帮助器但未准入/映射施法；至多6目标、-2AC/DEX豁免、单次攻击和延迟施法均待接。 |
| 3 · 吸血鬼之触 / Vampiric Touch | PHB2014 | simplified | 只结算初次伤害；按实际伤害一半自疗、专注期间动作续击不重复扣位及失效后的禁止续击均未接入。 |
| 4 · 驱逐术 / Banishment | PHB2014 | simplified | C已验公开入口及重连/返场/离场；限定二维20×12、十轮、未知原生位面视为本位面，战外/跨位面寻回未实现。 |
| 4 · 枯萎 / Blight | PHB2014 | simplified | CON半伤已有；亡灵/构装无效、植物生物劣势且最大伤害、非生物植物枯萎未执行。 |
| 4 · 混乱术 / Confusion | PHB2014 | unsupported | 有confused回合表服务但目录未准入/映射；不能当已施放。须接范围/升环、首次豁免、状态来源及随机行动父命令恢复。 |
| 4 · 高等隐形 / Greater Invisibility | PHB2014 | unsupported | 通用invisible不等于本法术；须接愿意触及目标、1分钟专注、不会因攻击/施法结束及感官差异。 |
| 4 · 冰风暴 / Ice Storm | PHB2014 | simplified | 双类型伤害及升环钝击已有；目录射程150尺应为300尺，困难地形到施法者下一回合结束未实现。 |
| 4 · 变形术 / Polymorph | PHB2014 | unsupported | 兽类CR、愿意/不愿意/变形生物、替换统计、独立HP池/溢出/死亡、装备/动作和解除未接通。 |
| 4 · 石皮 / Stoneskin | PHB2014 | unsupported | 学派写为变化，官方2014为防护，影响受限名额；描述免疫应为抗性，材料也错写红宝石。禁止将未执行的免材料描述当已批准规则。 |

## PHB2014 缺项

| 环级 | 法术 | 学派 | 普通受限名额 | 官方目录 |
| --- | --- | --- | --- | --- |
| 0 | Blade Ward | 防护 | 戏法不限学派 | [条目](https://www.dndbeyond.com/spells/2307-blade-ward) |
| 0 | Friends | 惑控 | 戏法不限学派 | [条目](https://www.dndbeyond.com/spells/2308-friends) |
| 0 | Mending | 变化 | 戏法不限学派 | [条目](https://www.dndbeyond.com/spells/2187-mending) |
| 0 | Message | 变化 | 戏法不限学派 | [条目](https://www.dndbeyond.com/spells/2188-message) |
| 0 | True Strike | 占卜 | 戏法不限学派 | [条目](https://www.dndbeyond.com/spells/2287-true-strike) |
| 1 | Alarm | 防护 | 是 | [条目](https://www.dndbeyond.com/spells/1991-alarm) |
| 1 | Charm Person | 惑控 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2025-charm-person) |
| 1 | Chromatic Orb | 塑能 | 是 | [条目](https://www.dndbeyond.com/spells/2312-chromatic-orb) |
| 1 | Color Spray | 幻术 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2031-color-spray) |
| 1 | Comprehend Languages | 占卜 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2035-comprehend-languages) |
| 1 | Disguise Self | 幻术 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2069-disguise-self) |
| 1 | Expeditious Retreat | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2088-expeditious-retreat) |
| 1 | False Life | 死灵 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2093-false-life) |
| 1 | Find Familiar | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2097-find-familiar) |
| 1 | Floating Disk | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2110-floating-disk) |
| 1 | Fog Cloud | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2112-fog-cloud) |
| 1 | Grease | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2127-grease) |
| 1 | Hideous Laughter | 惑控 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2145-hideous-laughter) |
| 1 | Identify | 占卜 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2152-identify) |
| 1 | Illusory Script | 幻术 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2153-illusory-script) |
| 1 | Jump | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2161-jump) |
| 1 | Longstrider | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2171-longstrider) |
| 1 | Protection from Evil and Good | 防护 | 是 | [条目](https://www.dndbeyond.com/spells/2221-protection-from-evil-and-good) |
| 1 | Ray of Sickness | 死灵 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2318-ray-of-sickness) |
| 1 | Silent Image | 幻术 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2252-silent-image) |
| 1 | Unseen Servant | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2288-unseen-servant) |
| 1 | Witch Bolt | 塑能 | 是 | [条目](https://www.dndbeyond.com/spells/2323-witch-bolt) |
| 2 | Acid Arrow | 塑能 | 是 | [条目](https://www.dndbeyond.com/spells/1988-acid-arrow) |
| 2 | Alter Self | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/1992-alter-self) |
| 2 | Arcane Lock | 防护 | 是 | [条目](https://www.dndbeyond.com/spells/2003-arcane-lock) |
| 2 | Arcanist's Magic Aura | 幻术 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2005-arcanists-magic-aura) |
| 2 | Blur | 幻术 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2020-blur) |
| 2 | Cloud of Daggers | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2327-cloud-of-daggers) |
| 2 | Continual Flame | 塑能 | 是 | [条目](https://www.dndbeyond.com/spells/2048-continual-flame) |
| 2 | Crown of Madness | 惑控 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2329-crown-of-madness) |
| 2 | Darkness | 塑能 | 是 | [条目](https://www.dndbeyond.com/spells/2058-darkness) |
| 2 | Darkvision | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2059-darkvision) |
| 2 | Detect Thoughts | 占卜 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2067-detect-thoughts) |
| 2 | Enlarge/Reduce | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2084-enlarge-reduce) |
| 2 | Flaming Sphere | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2108-flaming-sphere) |
| 2 | Gentle Repose | 死灵 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2121-gentle-repose) |
| 2 | Gust of Wind | 塑能 | 是 | [条目](https://www.dndbeyond.com/spells/2134-gust-of-wind) |
| 2 | Hold Person | 惑控 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2147-hold-person) |
| 2 | Knock | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2162-knock) |
| 2 | Levitate | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2165-levitate) |
| 2 | Locate Object | 占卜 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2170-locate-object) |
| 2 | Magic Mouth | 幻术 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2177-magic-mouth) |
| 2 | Magic Weapon | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2178-magic-weapon) |
| 2 | Phantasmal Force | 幻术 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2332-phantasmal-force) |
| 2 | Ray of Enfeeblement | 死灵 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2225-ray-of-enfeeblement) |
| 2 | Rope Trick | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2235-rope-trick) |
| 2 | See Invisibility | 占卜 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2242-see-invisibility) |
| 2 | Suggestion | 惑控 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2269-suggestion) |
| 3 | Bestow Curse | 死灵 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2013-bestow-curse) |
| 3 | Blink | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2019-blink) |
| 3 | Clairvoyance | 占卜 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2028-clairvoyance) |
| 3 | Feign Death | 死灵 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2338-feign-death) |
| 3 | Gaseous Form | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2118-gaseous-form) |
| 3 | Glyph of Warding | 防护 | 是 | [条目](https://www.dndbeyond.com/spells/2125-glyph-of-warding) |
| 3 | Haste | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2138-haste) |
| 3 | Hypnotic Pattern | 幻术 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2150-hypnotic-pattern) |
| 3 | Magic Circle | 防护 | 是 | [条目](https://www.dndbeyond.com/spells/2174-magic-circle) |
| 3 | Major Image | 幻术 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2180-major-image) |
| 3 | Nondetection | 防护 | 是 | [条目](https://www.dndbeyond.com/spells/2199-nondetection) |
| 3 | Phantom Steed | 幻术 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2203-phantom-steed) |
| 3 | Protection from Energy | 防护 | 是 | [条目](https://www.dndbeyond.com/spells/2220-protection-from-energy) |
| 3 | Remove Curse | 防护 | 是 | [条目](https://www.dndbeyond.com/spells/2229-remove-curse) |
| 3 | Sending | 塑能 | 是 | [条目](https://www.dndbeyond.com/spells/2243-sending) |
| 3 | Sleet Storm | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2255-sleet-storm) |
| 3 | Stinking Cloud | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2265-stinking-cloud) |
| 3 | Tiny Hut | 塑能 | 是 | [条目](https://www.dndbeyond.com/spells/2340-leomunds-tiny-hut) |
| 3 | Tongues | 占卜 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2281-tongues) |
| 3 | Water Breathing | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2297-water-breathing) |
| 4 | Arcane Eye | 占卜 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2001-arcane-eye) |
| 4 | Black Tentacles | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2014-black-tentacles) |
| 4 | Conjure Minor Elementals | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2043-conjure-minor-elementals) |
| 4 | Control Water | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2049-control-water) |
| 4 | Dimension Door | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2068-dimension-door) |
| 4 | Fabricate | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2090-fabricate) |
| 4 | Faithful Hound | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2092-faithful-hound) |
| 4 | Fire Shield | 塑能 | 是 | [条目](https://www.dndbeyond.com/spells/2104-fire-shield) |
| 4 | Hallucinatory Terrain | 幻术 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2136-hallucinatory-terrain) |
| 4 | Locate Creature | 占卜 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2169-locate-creature) |
| 4 | Phantasmal Killer | 幻术 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2202-phantasmal-killer) |
| 4 | Private Sanctum | 防护 | 是 | [条目](https://www.dndbeyond.com/spells/2348-mordenkainens-private-sanctum) |
| 4 | Resilient Sphere | 塑能 | 是 | [条目](https://www.dndbeyond.com/spells/2349-otilukes-resilient-sphere) |
| 4 | Secret Chest | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2346-leomunds-secret-chest) |
| 4 | Stone Shape | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2267-stone-shape) |
| 4 | Wall of Fire | 塑能 | 是 | [条目](https://www.dndbeyond.com/spells/2291-wall-of-fire) |

## XGE 缺项

| 环级 | 法术 | 学派 | 普通受限名额 | 官方目录 |
| --- | --- | --- | --- | --- |
| 0 | Control Flames | 变化 | 戏法不限学派 | [条目](https://www.dndbeyond.com/spells/2374-control-flames) |
| 0 | Create Bonfire | 咒法 | 戏法不限学派 | [条目](https://www.dndbeyond.com/spells/2373-create-bonfire) |
| 0 | Frostbite | 塑能 | 戏法不限学派 | [条目](https://www.dndbeyond.com/spells/2382-frostbite) |
| 0 | Gust | 变化 | 戏法不限学派 | [条目](https://www.dndbeyond.com/spells/2383-gust) |
| 0 | Infestation | 咒法 | 戏法不限学派 | [条目](https://www.dndbeyond.com/spells/14878-infestation) |
| 0 | Mold Earth | 变化 | 戏法不限学派 | [条目](https://www.dndbeyond.com/spells/2394-mold-earth) |
| 0 | Shape Water | 变化 | 戏法不限学派 | [条目](https://www.dndbeyond.com/spells/2397-shape-water) |
| 0 | Thunderclap | 塑能 | 戏法不限学派 | [条目](https://www.dndbeyond.com/spells/2401-thunderclap) |
| 1 | Catapult | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2372-catapult) |
| 1 | Cause Fear | 死灵 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/14758-cause-fear) |
| 1 | Earth Tremor | 塑能 | 是 | [条目](https://www.dndbeyond.com/spells/2378-earth-tremor) |
| 1 | Ice Knife | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2384-ice-knife) |
| 1 | Snare | 防护 | 是 | [条目](https://www.dndbeyond.com/spells/14600-snare) |
| 2 | Aganazzar's Scorcher | 塑能 | 是 | [条目](https://www.dndbeyond.com/spells/2369-aganazzars-scorcher) |
| 2 | Dragon's Breath | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/14832-dragons-breath) |
| 2 | Dust Devil | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2376-dust-devil) |
| 2 | Earthbind | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2377-earthbind) |
| 2 | Maximilian's Earthen Grasp | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2392-maximilians-earthen-grasp) |
| 2 | Mind Spike | 占卜 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/14482-mind-spike) |
| 2 | Pyrotechnics | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2396-pyrotechnics) |
| 2 | Skywrite | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2398-skywrite) |
| 2 | Snilloc's Snowball Swarm | 塑能 | 是 | [条目](https://www.dndbeyond.com/spells/2399-snillocs-snowball-swarm) |
| 2 | Warding Wind | 塑能 | 是 | [条目](https://www.dndbeyond.com/spells/2407-warding-wind) |
| 3 | Catnap | 惑控 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/14754-catnap) |
| 3 | Enemies Abound | 惑控 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/14836-enemies-abound) |
| 3 | Erupting Earth | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2380-erupting-earth) |
| 3 | Flame Arrows | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2381-flame-arrows) |
| 3 | Life Transference | 死灵 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/14880-life-transference) |
| 3 | Melf's Minute Meteors | 塑能 | 是 | [条目](https://www.dndbeyond.com/spells/2393-melfs-minute-meteors) |
| 3 | Summon Lesser Demons | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/14604-summon-lesser-demons) |
| 3 | Thunder Step | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/14613-thunder-step) |
| 3 | Tidal Wave | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2402-tidal-wave) |
| 3 | Tiny Servant | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/14614-tiny-servant) |
| 3 | Wall of Sand | 塑能 | 是 | [条目](https://www.dndbeyond.com/spells/2405-wall-of-sand) |
| 3 | Wall of Water | 塑能 | 是 | [条目](https://www.dndbeyond.com/spells/2406-wall-of-water) |
| 4 | Charm Monster | 惑控 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/14763-charm-monster) |
| 4 | Elemental Bane | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2379-elemental-bane) |
| 4 | Sickening Radiance | 塑能 | 是 | [条目](https://www.dndbeyond.com/spells/14597-sickening-radiance) |
| 4 | Storm Sphere | 塑能 | 是 | [条目](https://www.dndbeyond.com/spells/2400-storm-sphere) |
| 4 | Summon Greater Demon | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/14603-summon-greater-demon) |
| 4 | Vitriolic Sphere | 塑能 | 是 | [条目](https://www.dndbeyond.com/spells/2404-vitriolic-sphere) |
| 4 | Watery Sphere | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2408-watery-sphere) |

## TCE 缺项

| 环级 | 法术 | 学派 | 普通受限名额 | 官方目录 |
| --- | --- | --- | --- | --- |
| 0 | Booming Blade | 塑能 | 戏法不限学派 | [条目](https://www.dndbeyond.com/spells/2410-booming-blade) |
| 0 | Green-Flame Blade | 塑能 | 戏法不限学派 | [条目](https://www.dndbeyond.com/spells/2411-green-flame-blade) |
| 0 | Lightning Lure | 塑能 | 戏法不限学派 | [条目](https://www.dndbeyond.com/spells/2412-lightning-lure) |
| 0 | Mind Sliver | 惑控 | 戏法不限学派 | [条目](https://www.dndbeyond.com/spells/718568-mind-sliver) |
| 0 | Sword Burst | 咒法 | 戏法不限学派 | [条目](https://www.dndbeyond.com/spells/2413-sword-burst) |
| 1 | Tasha's Caustic Brew | 塑能 | 是 | [条目](https://www.dndbeyond.com/spells/719953-tashas-caustic-brew) |
| 2 | Tasha's Mind Whip | 惑控 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/719959-tashas-mind-whip) |
| 3 | Intellect Fortress | 防护 | 是 | [条目](https://www.dndbeyond.com/spells/718549-intellect-fortress) |
| 3 | Spirit Shroud | 死灵 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/718581-spirit-shroud) |
| 3 | Summon Fey | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/721204-summon-fey) |
| 3 | Summon Shadowspawn | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/719948-summon-shadowspawn) |
| 3 | Summon Undead | 死灵 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/719951-summon-undead) |
| 4 | Summon Aberration | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/718613-summon-aberration) |
| 4 | Summon Construct | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/721195-summon-construct) |
| 4 | Summon Elemental | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/721199-summon-elemental) |

缺项不表示只有目录数据工作量；每项仍需执行、状态结束、持久化/重放、多人和玩家入口。
