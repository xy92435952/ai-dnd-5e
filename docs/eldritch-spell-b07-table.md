# B07 逐项目录与现有执行链审计

由 `backend/scripts/audit_eldritch_spell_catalog.py` 生成；审查输入在 `eldritch_spell_audit_reviews.py`。

这是来源/代码/依赖审计，不是完整规则验收。完整五维审查、证据路径和别名见JSON；D签收见专项报告。

## 现有条目（45项及1项误标环级）

| 环级/法术 | 来源 | 产品标签 | 实际差距/边界 |
| --- | --- | --- | --- |
| 0 · 酸液飞溅 / Acid Splash | PHB2014 | complete | 逐项签收；[适用范围与五维证据](eldritch-e01-p1-142.md) |
| 0 · 冰刃 / Chill Touch | PHB2014 | complete | 逐项签收；[适用范围与五维证据](eldritch-e01-p2-143.md) |
| 0 · 幻光术 / Dancing Lights | PHB2014 | unsupported | 四个独立光源、间距/组合、附赠移动、亮度和专注到期均未接入。 |
| 0 · 火焰射线 / Fire Bolt | PHB2014 | complete | 逐项签收；[适用范围与五维证据](eldritch-e01-firebolt-145.md) |
| 0 · 光明术 / Light | PHB2014 | narrative | 物体附着、拒绝目标的DEX豁免、亮/暗光半径及同施法者替换旧光源未执行。 |
| 0 · 法师之手 / Mage Hand | PHB2014 | narrative | 独立手位置、10磅限制、动作操控、距离消散和物品权限/交互未执行。 |
| 0 · 修复术 / Mending | PHB2014 | simplified | 长施法与目标执行器已接正式目录，魔法学徒五种合法职业来源已验；有限游戏范围为simplified，其他特殊施法来源/超魔、立体触及及独立联合签收仍待验，不能按目录准入计完整。 |
| 0 · 次级幻象 / Minor Illusion | PHB2014 | simplified | 玩家普通战斗、准备和可信探索支持预设或自定义声响/图像、六秒时点分段声响与三档音量、整分钟跳时的观察、接触穿透、原DC、个人识破与反制。已有戏法来源的2014年2级幻术学派法师可以声画并用，两种感官按观察者分别判定。托管队友和有正式来源及DC的敌方可普通施放或准备木椅和脚步声，合资格角色可选组合。建角、升至2级、旧卡补领及新生成队友都记录独立额外戏法。未知时授予次级幻象，已知时玩家另选，生成队友沿合法未学名单选取。敌方天生施法按明示成分及次数结算，具名NPC在作者安排的长休完成后恢复天生次数。玩家和符合条件的托管者可以选择移动、进出5尺或进入指定三维格，指定格须可察觉到达。托管声明绑定引擎候选和转回玩家后的原回执。反制、原落点和回执沿原声明。指定生物完成闪避可触发。玩家、托管队友和敌方的准备声明已接入，标准战斗动作、武僧 Patient Defense、战斗文字行动与AI回合均可产生触发。 |
| 0 · 毒液喷射 / Poison Spray | PHB2014 | complete | 逐项签收；[适用范围与五维证据](eldritch-e01-p1-142.md) |
| 0 · 预知 / Prestidigitation | PHB2014 | narrative | 不同效果时限、最多三个持续效果、物体变化和主动解除未执行；中文“预知”误导用途。 |
| 0 · 霜能射线 / Ray of Frost | PHB2014 | complete | 逐项签收；[适用范围与五维证据](eldritch-e01-p1-142.md) |
| 0 · 电击抓握 / Shocking Grasp | PHB2014 | complete | 逐项签收；[适用范围与五维证据](eldritch-e01-p2-143.md) |
| 0 · 法力打击 / Toll the Dead | XGE | complete | 逐项签收；[适用范围与五维证据](eldritch-e01-toll-153.md) |
| 1 · 吸收元素 / Absorb Elements | XGE | complete | [适用范围与五维证据](eldritch-e02-absorb-elements-317.md)。奇械师入门可使用一环免费次数或所选普通法术位。普通战斗、移动危险、探索陷阱和放逐返场沿原伤害与环级结算，原反制和回执保留支付来源。 |
| 1 · 灼热之手 / Burning Hands | PHB2014 | complete | 逐项签收；[适用范围与五维证据](eldritch-e01-burning-hands-147.md) |
| 1 · 繁彩球 / Chromatic Orb | PHB2014 | complete | 逐项签收；[适用范围与五维证据](eldritch-e01-p3-144.md) |
| 1 · 侦测魔法 / Detect Magic | PHB2014 | narrative | 10分钟专注、30尺感知/动作查看可见灵光、穿透材料限制、仪式及私有发现未执行。 |
| 1 · 跌落之羽 / Feather Fall | PHB2014 | simplified | 可信坠落可选择60尺内至多5名坠落者，含可信拆除失败和战外放逐返场的作者落差。探索中其余合资格施法者可保护原事件的剩余坠落者。高环羽落与反制按已付环级结算，已核实机恢复。战内返场、NPC自主移动、普通推撞、雷鸣波、武器战技推离、普通与反应移动拖带及传奇与巢穴推离中，后备同侧NPC可接续被反制的羽落。普通、反应或准备移动同一步坠落的两名敌方乘客可共享一次施法，准备移动的敌方自行施放、两次私窗及原声明、释放和托管触发回执已核。敌方NPC移动也可触发该保护，缺回执的旧托管准备窗口可沿已保存的原路线恢复。普通拖带的载体可在两敌已获保护后独立接受队伍羽落。准备拖带各等待回执核对原坠落位置，准备与普通拖带、奥能冲锋、怪物充能及传奇与巢穴落差在战斗关闭后沿内外层终态重放。机动攻击和准备移动的拖带在已付羽落等待时结束战斗，原移动、已付反应和原攻击回执收口，保留经过的路径与已支付资源。敌方羽落下，托管机动的原回合战报也收口。普通推撞和直接雷鸣波触发的准备移动也支持关战终态，保留原对抗、伤害骰、实际位移及已付费用。武器战技推离触发准备移动时，独立伤害回执与托管回合在已付羽落反制期间可原样重放，结束战斗后保留原结算和实际位移。借机和准备武器攻击的关联推离也能关闭嵌套准备移动的已付羽落等待，沿原移动和武器回执保留结算。奇械师入门可用一环免费次数或明确选择法术位，真实手持的所选工匠工具可替代羽毛。探索、托管、战斗组坠落、原反制与回执已复核。一般到期的落地伤害仍待项目裁定。 [退出复核](eldritch-e02-exit-evidence-343.md) |
| 1 · 易容术 / Disguise Self | PHB2014 | simplified | 探索、玩家普通战斗和准备支持自施、预设或自定义外观、轮廓差异、调查、个人识破与反制。探索支持具名NPC观察及询问。托管队友可用法术位或魔法学徒次数，敌方可按资料使用法术位、随意施放或天生施法。具名NPC在作者安排的长休完成后恢复天生次数。反制、可感知移动和指定生物完成闪避沿原支付、专注和DC续行。AI闪避后的真人反应结束后继续原AI回合。武僧 Patient Defense 和战斗文字行动复用闪避触发。托管术士有环准备接通现有07–08涌动及子火球反应。可信站位上的具名敌方NPC离战及重入沿原外观、DC、期限和各观察者识破状态。自定义描述可呈现脸部、衣装、护甲和随身物品。角色卡可使用真实魔能祈唤名额学习万面大师，一环魅力随意施法已覆盖探索、普通战斗、准备与托管，沿原有成分、反制与回执。真实随身物品的逐件外观、轮廓接触、收起、转交与掉落已使用装备实例核验。新增的幻象配饰可指向性触碰，按原施法绑定并只让亲手触碰者识破，托管可选预设帽饰。战斗和探索均可按原施放环级结算驱散并结束整个易容。具名 NPC 可从作者允许、可见且够得到的物品参与接触裁定，其他观察者的知识独立。托管角色可花一个动作解除自身的原易容。玩家在战斗、准备和探索均可用延时法术，探索也支持精妙法术。托管术士的易容可选择延时、精妙或普通施法时的瞬发，按原超魔和费用完成反制、准备、释放及回执。精妙易容的公开战报和回执按观察者投影，已验普通战斗、托管、准备释放、终止及探索。2014 诡术牧师 1 级常备，建卡、升级、每日备法和施法资格已经核验，使用感知及普通法术位。XGE 暗域潜行者从游侠 3 级额外学会易容术，使用感知及普通法术位。新建、升级、普通名额、换法与探索／战斗／准备／托管已核验。2014 奥法骑士通过不限学派名额学习或换入，诡术师可用普通幻术名额。二者已从原生建卡及换法验证到智力施放，覆盖探索、普通战斗、准备释放及托管。引擎校验跨学派来源，并独立核对魔法学徒的次数。战斗施放及准备面板按服务器资格显示资源，已选来源失效时要求重选。桌面仅用魔法学徒次数，窄屏准备及刷新释放共用一格普通法术位。TCE 奇械师的一环易容术已接通公开建角、工具熟练选择、初始及每日备法和智力施放。熟练工具须真实在手，探索、普通战斗、准备释放及托管一次支付普通法术位，魔法学徒次数独立验证。奇械师入门专长可用独立长休次数或普通法术位，均使用智力。建角、升级、探索、战斗、准备与托管的易容术入口已核验。灌注物法器、仪式及专精仍待接入。完整验收仍需核对其他已承诺的职业及子职业来源。 |
| 1 · 魔法护甲 / Mage Armor | PHB2014 | simplified | 已有队伍生物战内/外8小时效果、穿甲结束和施法者动作解除；非队伍目标、愿意接受、成分和重复施法独立来源仍有限制。 |
| 1 · 魔法飞弹 / Magic Missile | PHB2014 | complete | 逐项签收；[适用范围与五维证据](eldritch-e01-p2-143.md) |
| 1 · 致病射线 / Ray of Sickness | PHB2014 | complete | 逐项签收；[适用范围与五维证据](eldritch-e01-p3-144.md) |
| 1 · 护盾 / Shield | PHB2014 | simplified | 被攻击命中或成为魔法飞弹目标时，可按实际环位或资源施放。加5点AC并免疫飞弹，至施法者实际下一回合开始。传奇回合末、分投飞弹、混乱术强制近战（涵盖旧AI首回合及合资格NPC受击）及敌方多段回执已验。移动借机、传奇与巢穴攻击的真人护盾回执保存实际AC及命中结果。作者限定的传奇、巢穴直击已支持合资格NPC施放护盾、反制及原伤害续行。 原动作重放按当前资源和参与者显示可用反制选项。 已保存原武器攻击关系的文字命令可重取盾后命中及伤害。 同一文字攻击的真人护盾已在桌面及390像素现场恢复，原攻击与反应可精确重取。同职业术士魔法学徒的法术位和专长次数独立。退战期限及横扫次目标的新护盾触发仍待项目裁定。 [退出复核](eldritch-e02-exit-evidence-343.md) |
| 1 · 塔莎狂笑术 / Hideous Laughter | PHB2014 | simplified | 战斗单目标、回合末豁免、受伤后的优势豁免及玩家准备／反制续行已接入。探索施放已支持法术位与魔法学徒、可信单目标、反制续行、世界时钟及匍匐限制，实际探索伤害沿用优势豁免，主动结束原专注不耗时并保留倒地。同名重施后原回执可安全重放。桌面二环法术位、390像素魔法学徒、主动结束专注及原回执已通过实机验收。已核敌方既存已付准备的移动触发、释放与回执。魔法飞弹逐弹伤害和玩家主动武器命中支持真人在伤后豁免使用吟游激励与不屈，原伤害与辅助选择可恢复。敌方 AI 的法术位、随意施放和每日限次已接普通主动施放及准备，覆盖资源结算、反制、触发和过期。战斗普通施法的首次豁免已支持受术者查看原骰后选择吟游激励，仍失败时可使用不屈，并可恢复原施法和选择回执。怪物准备释放后也接通首次辅助豁免，桌面和390像素实测暂停、刷新、续走和冷启动回执。单目标法术的一次伤害也接通受术者的伤后选择，验证玩家和敌方普通施法、玩家准备施放及致病射线的独立附效豁免。灼热射线独立结算每束伤害及仍在的原豁免，普通与准备释放均可恢复原回执。已开始匍匐的多格路线可恢复并按原代价继续。区域法术与酸液飞溅在统一扣除各目标生命值后衔接独立的伤后豁免。火球术的玩家和敌方主动施放、酸液飞溅的敌方主动施放和玩家准备释放已验证原共享伤害骰、受术者私有选择及父请求回执。怪物主动武器多次攻击也会逐次触发伤后选择，同时保留原攻击与反伤结算。普通移动中的怪物借机攻击也能暂停原路线进行伤后选择，原移动、反应及哨兵停步保留。普通移入与回合开始的地格伤害已接伤后选择，保留原地格豁免、伤害、路线及回合回执。推撞、雷鸣波推离和反应移动造成的地格伤害也接通独立伤后选择，并可恢复原位移。普通移动、武器推撞及机动攻击拖带的实际坠落伤害已分别接通原狂笑术豁免，羽落保护时无这次伤后豁免。雷鸣波推离坠落也可独立结算原受术者的伤后选择，并恢复原共享伤害、其余目标和准备移动回执。推撞动作与准备攻击联动推离造成的坠落也已接通伤后选择，恢复原对抗或攻击、武器资源和移动回执。返场地格及坠落的伤后选择也已接通，覆盖结束专注及回合交接，保留原地格骰、落点和回执。传奇、巢穴及怪物充能动作的坠落也可恢复原伤害、羽落保护和受术者私有豁免。战斗中羽落保护期满的事件也已接通原陷阱伤害、狂笑术伤后选择与回合回执；地图落差另外验证了剩余距离候选。探索中羽落保护到期的原陷阱伤害也接通自动受伤豁免，保留原伤害和推进时间回执。伤后辅助选择实机验收待核。[战斗与准备证据](eldritch-e06-hideous-laughter-414.md) |
| 1 · 七彩喷射 / Color Spray | PHB2014 | complete | 逐项签收；[适用范围与五维证据](eldritch-e06-color-spray-complete-413.md) |
| 1 · 睡眠 / Sleep | PHB2014 | complete | 逐项签收；[适用范围与五维证据](eldritch-e06-sleep-complete-409.md) |
| 1 · 雷鸣波 / Thunderwave | PHB2014 | complete | 逐项签收；[适用范围与五维证据](eldritch-e01-thunderwave-148.md) |
| 2 · 失明/耳聋 / Blindness/Deafness | PHB2014 | simplified | 映射固定blinded，没有deafened选择；升环目标上限未专门校验，需独立来源与重复豁免测试。 |
| 2 · 隐形术 / Invisibility | PHB2014 | unsupported | 升环多人、装备随身隐形、攻击/施法结束、发现与不可见目标交互未接成施法链。 |
| 2 · 幻象分身 / Mirror Image | PHB2014 | unsupported | 描述误把转移d20阈值写成分身AC；需3/2/1分身转移、10+DEX的分身AC与感官例外。 |
| 2 · 冥界步伐 / Misty Step | PHB2014 | simplified | 专用瞬移已接30尺可见空格和附赠动作；落点危险/准备触发跨入口仍需本法术复验。 |
| 2 · 灼热射线 / Scorching Ray | PHB2014 | complete | 逐项签收；[适用范围与五维证据](eldritch-e01-p2-143.md) |
| 2 · 暗影刃 / Shadow Blade | XGE | simplified | 目录把“创造剑”直接作为一次近战法术攻击，未建武器身份；公开索引时长1分钟而描述8小时。持握/投掷/召回和升环细节需官方2014正文核实后实施。 |
| 2 · 碎裂术 / Shatter | PHB2014 | complete | 逐项签收；[适用范围与五维证据](eldritch-e01-shatter-146.md) |
| 2 · 蜘蛛爬行 / Spider Climb | PHB2014 | unsupported | 攀爬速度、墙/顶面位置、空手条件解除与坠落事件缺乏可达执行链。 |
| 2 · 网 / Web | PHB2014 | simplified | 只有初始restrained+专注；未建立区域、每回合/进入豁免、动作逃脱、支撑/燃烧与困难地形，不能把600轮状态当完整网。 |
| 3 · 操控死者 / Animate Dead | PHB2014 | unsupported | 官方2014为3环、1分钟施法；目录误标5环/动作，因而逃过仅筛0–4环的初次库存。尸骨目标、召唤实体/控制24小时/续控与专属命令未接入。 |
| 3 · 反制法术 / Counterspell | PHB2014 | complete | 逐项签收；[适用范围与五维证据](eldritch-e02-counterspell-complete-316.md) |
| 3 · 消除魔法 / Dispel Magic | PHB2014 | simplified | B05已验战场生物逐来源环级驱散；物体/独立场景魔法/战外与额外可选检定仍未实现。 |
| 3 · 恐惧术 / Fear | PHB2014 | simplified | 已有来源恐惧/视线下劣势与无视线回合末豁免；丢持物、必须Dash远离、安全无路例外未形成完整强制行动链。 |
| 3 · 火球术 / Fireball | PHB2014 | complete | 逐项签收；[适用范围与五维证据](eldritch-e01-fireball-149.md) |
| 3 · 飞行术 / Fly | PHB2014 | unsupported | 60尺飞行、立体位置/坠落、升环多人及专注断开后的降落没有可达完整施法流程。 |
| 3 · 闪电箭 / Lightning Bolt | PHB2014 | complete | 逐项签收；[适用范围与五维证据](eldritch-e01-lightning-bolt-150.md) |
| 3 · 缓慢术 / Slow | PHB2014 | simplified | 普通延后施法可在完成时重选，覆盖玩家、自动AI和AI转玩家。延后的新专注法术声明时结束旧专注，完成时生效。AI转玩家的飞弹改分配、护盾反制、碎裂术改点、火焰射线和枯萎术的场景目标，雷鸣波改方向与偏移、冰风暴改圆心与高度，缓慢术立方改出发面、高度与原点纳入，以及混乱术球心改高度均有浏览器验收。石皮术的目标同意已在内部准入实测。跨回合中断和受迟缓时准备施法仍待完成。 |
| 3 · 吸血鬼之触 / Vampiric Touch | PHB2014 | simplified | 只结算初次伤害；按实际伤害一半自疗、专注期间动作续击不重复扣位及失效后的禁止续击均未接入。 |
| 4 · 驱逐术 / Banishment | PHB2014 | simplified | C已验公开入口及重连/返场/离场；限定二维20×12、十轮、未知原生位面视为本位面，战外/跨位面寻回未实现。 |
| 4 · 枯萎 / Blight | PHB2014 | complete | 逐项签收；[适用范围与五维证据](eldritch-e01-blight-151.md) |
| 4 · 混乱术 / Confusion | PHB2014 | complete | [适用范围与五维证据](eldritch-e06-confusion-378.md)，[延后施法改球心高度](eldritch-e06-slow-confusion-height-396.md) |
| 4 · 高等隐形 / Greater Invisibility | PHB2014 | unsupported | 通用invisible不等于本法术；须接愿意触及目标、1分钟专注、不会因攻击/施法结束及感官差异。 |
| 4 · 冰风暴 / Ice Storm | PHB2014 | complete | 逐项签收；[适用范围与五维证据](eldritch-e01-ice-storm-152.md) |
| 4 · 变形术 / Polymorph | PHB2014 | unsupported | 兽类CR、愿意/不愿意/变形生物、替换统计、独立HP池/溢出/死亡、装备/动作和解除未接通。 |
| 4 · 石皮 / Stoneskin | PHB2014 | unsupported | 目录已设防护学派和非魔法物理抗性，成分为价值100金币且消耗的钻石粉。生产施放仍拒绝。内部已验缓慢术延后时的同意重验、重新请求、撤回和改选，以及部分材料、伤害与结束路径。 |

## PHB2014 缺项

| 环级 | 法术 | 学派 | 普通受限名额 | 官方目录 |
| --- | --- | --- | --- | --- |
| 0 | Blade Ward | 防护 | 戏法不限学派 | [条目](https://www.dndbeyond.com/spells/2307-blade-ward) |
| 0 | Friends | 惑控 | 戏法不限学派 | [条目](https://www.dndbeyond.com/spells/2308-friends) |
| 0 | Message | 变化 | 戏法不限学派 | [条目](https://www.dndbeyond.com/spells/2188-message) |
| 0 | True Strike | 占卜 | 戏法不限学派 | [条目](https://www.dndbeyond.com/spells/2287-true-strike) |
| 1 | Alarm | 防护 | 是 | [条目](https://www.dndbeyond.com/spells/1991-alarm) |
| 1 | Charm Person | 惑控 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2025-charm-person) |
| 1 | Comprehend Languages | 占卜 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2035-comprehend-languages) |
| 1 | Expeditious Retreat | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2088-expeditious-retreat) |
| 1 | False Life | 死灵 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2093-false-life) |
| 1 | Find Familiar | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2097-find-familiar) |
| 1 | Floating Disk | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2110-floating-disk) |
| 1 | Fog Cloud | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2112-fog-cloud) |
| 1 | Grease | 咒法 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2127-grease) |
| 1 | Identify | 占卜 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2152-identify) |
| 1 | Illusory Script | 幻术 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2153-illusory-script) |
| 1 | Jump | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2161-jump) |
| 1 | Longstrider | 变化 | 需不限学派名额 | [条目](https://www.dndbeyond.com/spells/2171-longstrider) |
| 1 | Protection from Evil and Good | 防护 | 是 | [条目](https://www.dndbeyond.com/spells/2221-protection-from-evil-and-good) |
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

## 实现批次与预算

单位为8小时工程人日，是判断区间，不是AI运行耗时或日历承诺。逐法术增量不含共用基础；实现前须核对官方2014正文，Chromatic Orb与Ray of Sickness本批按用户明确授权核对所供PHB社区中译。

| 阶段 | 法术数 | 逐项增量 | 共用/适配 | 合计 |
| --- | ---: | --- | --- | --- |
| Goal3.1-E | 135 | 136.5–273 | 21.5–43 | 158–316 |
| Goal12 | 57 | 62–124 | 5–10 | 67–134 |

E范围为PHB132项与已存在的3个XGE条目修复；其余57项保留在Goal9来源核实后的Goal10–12序列，主账列Goal12，相关子职依赖可提前。Tasha可选新增职业列表须另核实，不包含在192中。

| 批次 | 交付 | 前置批次 | E共用基础人日 | 风险 |
| --- | --- | --- | --- | --- |
| E00 | 来源、合法学习、费用与持久效果基础 | 无 | 4–8 | 高：稳定法术身份、版本/允许书籍、旧档原名额、成分/材料及长施法事务会影响所有入口。 |
| E01 | 即时伤害、逐弹/逐束与命中附效 | E00 | 1–2 | 高：全体实际目标、同时/逐次事件、禁疗/禁反应/减速要跨主动/AI/准备一致。 |
| E02 | 反应施法与第三施法者准入 | E00, E01 | 0.5–1 | 高：父命令已付费、反制链、不同操作者和已有反应时钟不能重复推进。 |
| E03 | 持续增益、抗性与属性变更 | E00, E02 | 1–2 | 高：同名来源替换、基础AC/体型/临时HP及世界时间与战斗轮次衔接。 |
| E04 | 感官、光照、隐形与幻象 | E00, E03 | 2–4 | 高：每位观察者看到的信息不同；视觉表现不能泄漏识破状态或替代规则。 |
| E05 | 移动方式、传送与跨场景位置 | E03, E04 | 2–4 | 高：垂直/攀爬/坠落、失能/专注结束、落点危险与准备动作嵌套。 |
| E06 | 控制、重复豁免与自主解除 | E03, E04, E05 | 1–2 | 高：强制行动与角色控制者分离，来源/豁免/解除动作必须可中断续算。 |
| E07 | 持久区域、地形与进入触发 | E01, E05, E06 | 2–4 | 高：每回合首次进入、来源回合时钟、友军/物体、移动区域及危险叠加。 |
| E08 | 探索侦察、通讯与私有发现 | E00, E04 | 1–2 | 高：世界事实不能由模型凭空补齐，秘密/距离/阻挡与多人投影需权威处理。 |
| E09 | 物体、仪式与长期结界 | E00, E03, E07, E08 | 2–4 | 高：物品身份、材料经济、跨场景时钟、触发条件和场景权限影响存档。 |
| E10 | 召唤实体与指挥 | E05, E06, E09 | 2–4 | 高：独立实体/先攻/动作归属、控制到期、驱散/死亡与跨战斗保留。 |
| E11 | 变形与替换生命池 | E03, E05, E10 | 1–2 | 高：临时统计/HP、溢出伤害、装备和原角色状态恢复，不复用不匹配的变身捷径。 |
| E12 | 持续攻击、生成武器与再次发动 | E01, E03, E09 | 1–2 | 高：初次施法只付一次位，后续动作/召回要绑定原实例与原环级。 |
| E13 | 驱散/放逐与新增效果联合回归 | E02, E06, E07, E09, E10, E11, E12 | 1–2 | 高：新效果必须能按来源结束；保留B05/C已签收边界，不重写历史验收。 |

## 全部192项的增量工作

每行还必须通过目标/成本、结束、保存重载/提交故障/原请求重放、多人权限和桌面/窄屏检查；具体适用分支及缺口见JSON，不以自动生成的表代表这些测试已通过。

| 法术 | 阶段/批次 | 人日 | 专属实现与验收重点 | 正文门禁 |
| --- | --- | --- | --- | --- |
| 0 · Acid Splash | Goal3.1-E/E01 | 0.25–0.5 | 两目标相邻约束和各自豁免，禁止套用2024范围版本 | SRD5.1可读，实施前逐项复核 |
| 0 · Blade Ward | Goal3.1-E/E03 | 0.25–0.5 | 2014短时武器伤害抗性，非2024攻击减骰 | 官方旧版重印正文及PHB2014勘误已核 |
| 0 · Booming Blade | Goal12/E01 | 1–2 | 至少值1银币的武器、5尺内近战命中与自愿移动至少5尺的附伤及成长 | TCE原书及勘误已核（第三方托管） |
| 0 · Chill Touch | Goal3.1-E/E01 | 0.25–0.5 | 命中禁疗/亡灵例外及施法者时钟 | SRD5.1可读，实施前逐项复核 |
| 0 · Control Flames | Goal12/E04 | 0.5–1 | 非魔法火源/范围与有限并行持续效果 | 官方EEPC正文与XGE重印、勘误已核 |
| 0 · Create Bonfire | Goal12/E07 | 1–2 | 施放落点、移动进入及回合结束触发，点燃未穿戴或携带的可燃物 | 官方EEPC正文与XGE重印、勘误已核 |
| 0 · Dancing Lights | Goal3.1-E/E04 | 1–2 | 四光源位置/间距、附赠移动与专注 | SRD5.1可读，实施前逐项复核 |
| 0 · Fire Bolt | Goal3.1-E/E01 | 0.25–0.5 | 生物与可燃物体目标、点燃与伤害成长 | SRD5.1可读，实施前逐项复核 |
| 0 · Friends | Goal3.1-E/E06 | 1–2 | 非敌对目标社交优势、结束意识/态度变化与私有信息 | PHB2014原书及勘误已核（第三方托管） |
| 0 · Frostbite | Goal12/E01 | 0.5–1 | 豁免伤害和下一次武器攻击劣势的消费时钟 | 官方EEPC正文与XGE重印、勘误已核 |
| 0 · Green-Flame Blade | Goal12/E01 | 1–2 | 至少值1银币的武器、5尺内近战命中与可选可见第二目标及成长 | TCE原书及勘误已核（第三方托管） |
| 0 · Gust | Goal12/E01 | 0.5–1 | 生物推移、物体和环境效果分支 | 官方EEPC正文与XGE重印、勘误已核 |
| 0 · Infestation | Goal12/E01 | 0.5–1 | 毒伤后随机位移与不能移动的合法结果 | 原书2014正文及勘误已核（第三方托管） |
| 0 · Light | Goal3.1-E/E04 | 0.5–1 | 物体附着、拒绝目标豁免、明暗光和旧效果替换 | SRD5.1可读，实施前逐项复核 |
| 0 · Lightning Lure | Goal12/E01 | 1–2 | 15尺可见目标的力量豁免、拉近最多10尺，结算时在5尺内才受伤 | TCE原书及勘误已核（第三方托管） |
| 0 · Mage Hand | Goal3.1-E/E09 | 1–2 | 手实体/承重/操控动作、物品权限和距离消散 | SRD5.1可读，实施前逐项复核 |
| 0 · Mending | Goal3.1-E/E09 | 0.25–0.5 | 分钟施法、破口大小、物体材料与非魔法恢复边界 | SRD5.1可读，实施前逐项复核 |
| 0 · Message | Goal3.1-E/E08 | 0.5–1 | 指定接收者私有往返、距离/障碍和组件 | SRD5.1可读，实施前逐项复核 |
| 0 · Mind Sliver | Goal12/E01 | 0.5–1 | 智力豁免伤害、施法者下回合结束前的下一次豁免减值 | TCE原书及勘误已核（第三方托管） |
| 0 · Minor Illusion | Goal3.1-E/E04 | 1–2 | 声音/物体影像、调查识破、物理穿透和私有视图 | SRD5.1可读，实施前逐项复核 |
| 0 · Mold Earth | Goal12/E07 | 0.5–1 | 泥土位移/地形与有限持续效果 | 官方EEPC正文与XGE重印、勘误已核 |
| 0 · Poison Spray | Goal3.1-E/E01 | 0.25–0.5 | 2014近距CON豁免与成功无伤，四个成长等级 | SRD5.1可读，实施前逐项复核 |
| 0 · Prestidigitation | Goal3.1-E/E09 | 1–2 | 效果类型、并行数量/时限和物体身份 | SRD5.1可读，实施前逐项复核 |
| 0 · Ray of Frost | Goal3.1-E/E01 | 0.25–0.5 | 命中减速与来源回合到期 | SRD5.1可读，实施前逐项复核 |
| 0 · Shape Water | Goal12/E04 | 0.5–1 | 水体操作、冻结占位限制和并行效果时限 | 官方EEPC正文与XGE重印、勘误已核 |
| 0 · Shocking Grasp | Goal3.1-E/E01 | 0.25–0.5 | 金属护甲优势、命中禁反应与结束 | SRD5.1可读，实施前逐项复核 |
| 0 · Sword Burst | Goal12/E01 | 0.5–1 | 5尺内除施法者外所有生物的敏捷豁免与成长 | TCE原书及勘误已核（第三方托管） |
| 0 · Thunderclap | Goal12/E01 | 0.5–1 | 5尺内除施法者外生物的体质豁免，100尺可闻 | 官方EEPC正文与XGE重印、勘误已核 |
| 0 · Toll the Dead | Goal3.1-E/E01 | 0.25–0.5 | 受伤目标骰型与原目标HP快照，正文与勘误已单项核实 | 原书2014正文及勘误已核（第三方托管） |
| 0 · True Strike | Goal3.1-E/E03 | 0.5–1 | 指定目标、下一回合首攻击优势与专注 | 官方SRD5.1正文及PHB2014勘误已核，[正文](https://media.wizards.com/2023/downloads/dnd/SRD_CC_v5.1.pdf#page=189) |
| 1 · Absorb Elements | Goal3.1-E/E02 | 0.5–1 | 所有元素受伤入口、可选环级和下回合首近战附伤 | 官方旧版正文及XGE原书、勘误已核 |
| 1 · Alarm | Goal3.1-E/E09 | 1–2 | 长施法/仪式、区域/指定豁免者、私有/声音警报和世界时钟 | SRD5.1可读，实施前逐项复核 |
| 1 · Burning Hands | Goal3.1-E/E01 | 0.25–0.5 | 锥形全体目标、半伤、可燃物与成分 | SRD5.1可读，实施前逐项复核 |
| 1 · Catapult | Goal12/E01 | 1–2 | 合法物体重量、飞行线碰撞与物体/生物伤害 | 官方EEPC正文与XGE重印、勘误已核 |
| 1 · Cause Fear | Goal12/E06 | 0.5–1 | 目标限制、升环、来源恐惧与重复豁免 | 原书2014正文及勘误已核（第三方托管） |
| 1 · Charm Person | Goal3.1-E/E06 | 1–2 | 人形目标/交战优势、伤害解除、态度与结束知情 | SRD5.1可读，实施前逐项复核 |
| 1 · Chromatic Orb | Goal3.1-E/E01 | 0.25–0.5 | 可选元素、材料资格、攻击与升环 | 用户授权PHB社区中译已核；非官方英文原页 |
| 1 · Color Spray | Goal3.1-E/E06 | 1–2 | HP池排序、失明短时结束和升环池 | 官方SRD5.1正文及PHB2014勘误已核，[正文](https://media.wizards.com/2023/downloads/dnd/SRD_CC_v5.1.pdf#page=125) |
| 1 · Comprehend Languages | Goal3.1-E/E08 | 0.5–1 | 听读与字面理解范围、触摸文本、密码/暗语边界 | SRD5.1可读，实施前逐项复核 |
| 1 · Detect Magic | Goal3.1-E/E08 | 1–2 | 专注/动作看灵光、遮挡材料与私有魔法事实 | SRD5.1可读，实施前逐项复核 |
| 1 · Disguise Self | Goal3.1-E/E04 | 1–2 | 外观与实际体型分离、调查识破和物理接触 | SRD5.1可读，实施前逐项复核 |
| 1 · Earth Tremor | Goal12/E01 | 1–2 | 10尺内除施法者外生物的豁免与倒地，松土和岩石困难地形及逐片清理 | 官方EEPC正文与XGE重印、勘误已核 |
| 1 · Expeditious Retreat | Goal3.1-E/E05 | 0.5–1 | 初次与后续附赠疾走、专注/行动经济 | SRD5.1可读，实施前逐项复核 |
| 1 · False Life | Goal3.1-E/E03 | 0.25–0.5 | 自用临时HP池选择、时长与升环 | 官方SRD5.1正文及PHB2014勘误已核，[正文](https://media.wizards.com/2023/downloads/dnd/SRD_CC_v5.1.pdf#page=142) |
| 1 · Feather Fall | Goal3.1-E/E02 | 0.5–1 | 第三施法者已学准入、五目标范围与下降状态/落地 | SRD5.1可读，实施前逐项复核 |
| 1 · Find Familiar | Goal3.1-E/E10 | 2–4 | 材料/长施法、伙伴实体/感官/传递触摸法术与消散召回 | SRD5.1可读，实施前逐项复核 |
| 1 · Floating Disk | Goal3.1-E/E05 | 1–2 | 跟随/承重/高度限制和地形不能通过时的状态 | SRD5.1可读，实施前逐项复核 |
| 1 · Fog Cloud | Goal3.1-E/E04 | 1–2 | 遮蔽区域、风力驱散与升环半径 | SRD5.1可读，实施前逐项复核 |
| 1 · Grease | Goal3.1-E/E07 | 1–2 | 区域困难地形、进入/回合倒地和到期 | SRD5.1可读，实施前逐项复核 |
| 1 · Hideous Laughter | Goal3.1-E/E06 | 1–2 | 智力门槛/失能倒地、回合与受伤豁免 | SRD 5.1 正文已核，[正文](https://media.wizards.com/2023/downloads/dnd/SRD_CC_v5.1.pdf#page=154) |
| 1 · Ice Knife | Goal12/E01 | 1–2 | 先攻击后爆炸的两个阶段及友军目标 | 官方EEPC正文与XGE重印、勘误已核 |
| 1 · Identify | Goal3.1-E/E08 | 1–2 | 触及目标、施法时间/材料、物品/生物来源信息范围 | SRD5.1可读，实施前逐项复核 |
| 1 · Illusory Script | Goal3.1-E/E09 | 1–2 | 材料、两类观察者文本、到期/驱散与隐藏原文 | SRD5.1可读，实施前逐项复核 |
| 1 · Jump | Goal3.1-E/E05 | 0.5–1 | 跳距倍率与移动预算、助跑和危险触发一致 | SRD5.1可读，实施前逐项复核 |
| 1 · Longstrider | Goal3.1-E/E05 | 0.25–0.5 | 移动速度增加、升环多目标与世界到期 | SRD5.1可读，实施前逐项复核 |
| 1 · Mage Armor | Goal3.1-E/E03 | 0.25–0.5 | 补目标接受/非队伍目标和新来源模型兼容，保留8小时/穿甲结束 | 官方SRD5.1正文及PHB2014勘误已核，[正文](https://media.wizards.com/2023/downloads/dnd/SRD_CC_v5.1.pdf#page=160) |
| 1 · Magic Missile | Goal3.1-E/E01 | 0.5–1 | 逐弹目标、护盾免疫、同时伤害/专注事件裁定 | SRD5.1可读，实施前逐项复核 |
| 1 · Protection from Evil and Good | Goal3.1-E/E03 | 1–2 | 限定类型攻击与魅惑/恐惧/附身防护及材料 | 官方SRD5.1正文及PHB2014勘误已核，[正文](https://media.wizards.com/2023/downloads/dnd/SRD_CC_v5.1.pdf#page=173) |
| 1 · Ray of Sickness | Goal3.1-E/E01 | 0.25–0.5 | 攻击命中后独立毒性豁免与短时状态 | 用户授权PHB社区中译已核；非官方英文原页 |
| 1 · Shield | Goal3.1-E/E02 | 0.25–0.5 | 按命中窗口自主选环、下一回合开始结束和飞弹免疫 | SRD5.1可读，实施前逐项复核 |
| 1 · Silent Image | Goal3.1-E/E04 | 1–2 | 可移动影像、调查/接触识破与专注 | SRD5.1可读，实施前逐项复核 |
| 1 · Sleep | Goal3.1-E/E06 | 0.25–0.5 | 已有HP池/友军/免疫/叫醒，复验世界计时与新持续来源 | 官方SRD5.1正文及PHB2014勘误已核，[正文](https://media.wizards.com/2023/downloads/dnd/SRD_CC_v5.1.pdf#page=180) |
| 1 · Snare | Goal12/E07 | 1–2 | 长施法/绳料、陷阱私密/触发/悬吊与解除 | 原书2014正文及勘误已核（第三方托管） |
| 1 · Tasha's Caustic Brew | Goal12/E07 | 1–2 | 30尺乘5尺直线附着酸液、回合开始伤害及本人或他人动作清除 | TCE原书及勘误已核（第三方托管） |
| 1 · Thunderwave | Goal3.1-E/E01 | 0.5–1 | 立方原点、伤害后强制位移和物体/声响 | SRD5.1可读，实施前逐项复核 |
| 1 · Unseen Servant | Goal3.1-E/E10 | 1–2 | 无形仆役实体、附赠命令、搬运/伤害/距离消散 | SRD5.1可读，实施前逐项复核 |
| 1 · Witch Bolt | Goal3.1-E/E12 | 1–2 | 初次攻击后维持链、后续动作/距离/遮挡与自动结束 | PHB2014原书及勘误已核（第三方托管） |
| 2 · Acid Arrow | Goal3.1-E/E12 | 1–2 | 命中/未命中即时酸伤与目标回合末后续伤害 | SRD5.1可读，实施前逐项复核 |
| 2 · Aganazzar's Scorcher | Goal12/E01 | 0.5–1 | 直线区域与豁免半伤 | 官方EEPC正文与XGE重印、勘误已核 |
| 2 · Alter Self | Goal3.1-E/E05 | 2–4 | 水栖/外貌/天生武器选择、模式切换与装备边界 | SRD5.1可读，实施前逐项复核 |
| 2 · Arcane Lock | Goal3.1-E/E09 | 1–2 | 材料、门窗容器锁定、允许者/口令和Knock交互 | SRD5.1可读，实施前逐项复核 |
| 2 · Arcanist's Magic Aura | Goal3.1-E/E04 | 1–2 | 物体/生物双分支、侦测欺骗及重复施放持久化 | SRD5.1可读，实施前逐项复核 |
| 2 · Blindness/Deafness | Goal3.1-E/E06 | 0.25–0.5 | 失明/耳聋选择、升环目标数与独立重复豁免 | SRD5.1可读，实施前逐项复核 |
| 2 · Blur | Goal3.1-E/E04 | 0.5–1 | 视觉例外与攻击劣势、专注结束 | SRD5.1可读，实施前逐项复核 |
| 2 · Cloud of Daggers | Goal3.1-E/E07 | 1–2 | 固定小区域、首次进入/回合开始伤害，不套用2024移动 | PHB2014原书及勘误已核（第三方托管） |
| 2 · Continual Flame | Goal3.1-E/E09 | 0.5–1 | 材料、物体持续光源、覆盖与无热区别 | SRD5.1可读，实施前逐项复核 |
| 2 · Crown of Madness | Goal3.1-E/E06 | 2–4 | 人形目标先近战攻击再移动、可及目标选择、维持动作与回合末豁免 | PHB2014原书及勘误已核（第三方托管） |
| 2 · Darkness | Goal3.1-E/E04 | 1–2 | 物体光源、遮挡/覆盖、非魔法与魔法光照关系 | SRD5.1可读，实施前逐项复核 |
| 2 · Darkvision | Goal3.1-E/E04 | 0.5–1 | 目标感官距离、世界时钟及既有感官兼容 | SRD5.1可读，实施前逐项复核 |
| 2 · Detect Thoughts | Goal3.1-E/E08 | 2–4 | 表层/深入思想、豁免/对抗及隐私信息来源 | SRD5.1可读，实施前逐项复核 |
| 2 · Dragon's Breath | Goal12/E12 | 1–2 | 目标获得可重复吐息动作、类型/区域与专注结束 | 原书2014正文及勘误已核（第三方托管） |
| 2 · Dust Devil | Goal12/E07 | 1–2 | 区域移动/推离、风沙与回合触发 | 官方EEPC正文与XGE重印、勘误已核 |
| 2 · Earthbind | Goal12/E05 | 1–2 | 飞行速度归零、每轮安全下降60尺及结束与落地 | 官方EEPC正文与XGE重印、勘误已核 |
| 2 · Enlarge/Reduce | Goal3.1-E/E03 | 1–2 | 体型/力量检定/武器伤害和物品变化，不能只改图标 | 官方SRD5.1正文及PHB2014勘误已核，[正文](https://media.wizards.com/2023/downloads/dnd/SRD_CC_v5.1.pdf#page=140) |
| 2 · Flaming Sphere | Goal3.1-E/E07 | 1–2 | 球体附赠移动/碰撞、回合末伤害与燃烧 | SRD5.1可读，实施前逐项复核 |
| 2 · Gentle Repose | Goal3.1-E/E09 | 1–2 | 尸体目标、腐败/不死保护与复活期限时钟 | SRD5.1可读，实施前逐项复核 |
| 2 · Gust of Wind | Goal3.1-E/E07 | 1–2 | 风线、进入移动成本、推移和方向变化 | SRD5.1可读，实施前逐项复核 |
| 2 · Hold Person | Goal3.1-E/E06 | 1–2 | 人形目标、升环多目标、麻痹和独立回合末豁免 | SRD5.1可读，实施前逐项复核 |
| 2 · Invisibility | Goal3.1-E/E04 | 1–2 | 升环多目标、携带装备、攻击/施法逐目标结束 | SRD5.1可读，实施前逐项复核 |
| 2 · Knock | Goal3.1-E/E09 | 1–2 | 门/物体多锁逐一处理、秘法锁暂压与声响 | SRD5.1可读，实施前逐项复核 |
| 2 · Levitate | Goal3.1-E/E05 | 2–4 | 体重/豁免、垂直运动控制、接触借力与结束降落 | SRD5.1可读，实施前逐项复核 |
| 2 · Locate Object | Goal3.1-E/E08 | 1–2 | 熟悉目标/类别/距离、阻挡与方向报告 | SRD5.1可读，实施前逐项复核 |
| 2 · Magic Mouth | Goal3.1-E/E09 | 2–4 | 物体/材料、触发条件和长期消息/世界事件 | SRD5.1可读，实施前逐项复核 |
| 2 · Magic Weapon | Goal3.1-E/E03 | 0.5–1 | 合法非魔法武器身份、攻击/伤害加值及升环档位 | 官方SRD5.1正文及PHB2014勘误已核，[正文](https://media.wizards.com/2023/downloads/dnd/SRD_CC_v5.1.pdf#page=161) |
| 2 · Maximilian's Earthen Grasp | Goal12/E07 | 1–2 | 土手实体位置、抓握/挤压/换目标与动作挣脱 | 官方EEPC正文与XGE重印、勘误已核 |
| 2 · Mind Spike | Goal12/E08 | 1–2 | 豁免伤害、升环每环增1d8、同位面追踪及对施法者的隐形交互 | 原书2014正文及勘误已核（第三方托管） |
| 2 · Mirror Image | Goal3.1-E/E04 | 1–2 | 分身转移阈值、10+DEX的AC和感官例外 | SRD5.1可读，实施前逐项复核 |
| 2 · Misty Step | Goal3.1-E/E05 | 0.25–0.5 | 原施法位置保存、可见合法落点、危险/准备触发恢复 | SRD5.1可读，实施前逐项复核 |
| 2 · Phantasmal Force | Goal3.1-E/E04 | 2–4 | 单目标私有幻象、调查、合理互动及限额伤害 | PHB2014原书及勘误已核（第三方托管） |
| 2 · Pyrotechnics | Goal12/E04 | 1–2 | 可见非魔法火焰的范围和熄灭、闪光/烟雾分支与结束 | 官方EEPC正文与XGE重印、勘误已核 |
| 2 · Ray of Enfeeblement | Goal3.1-E/E06 | 1–2 | 攻击命中、限定力量武器伤害减半与回合末豁免 | SRD5.1可读，实施前逐项复核 |
| 2 · Rope Trick | Goal3.1-E/E05 | 2–4 | 绳索/入口/异空间参与者、容量/进出与结束落地 | SRD5.1可读，实施前逐项复核 |
| 2 · Scorching Ray | Goal3.1-E/E01 | 0.5–1 | 复验逐束目标、防御、专注、反伤和原施法恢复 | SRD5.1可读，实施前逐项复核 |
| 2 · See Invisibility | Goal3.1-E/E04 | 0.5–1 | 不可见/以太感知与视觉条件，非自动解除隐匿 | SRD5.1可读，实施前逐项复核 |
| 2 · Shadow Blade | Goal3.1-E/E12 | 1–2 | 武器身份、目标光照、持握/投掷/回合末消散/召回及升环成长 | 原书2014正文及勘误已核（第三方托管） |
| 2 · Shatter | Goal3.1-E/E01 | 0.25–0.5 | 无机生物豁免劣势、物体排除与区域全体目标 | SRD5.1可读，实施前逐项复核 |
| 2 · Skywrite | Goal12/E04 | 0.5–1 | 天空文字、风与远处观察者信息投影 | 官方EEPC正文与XGE重印、勘误已核 |
| 2 · Snilloc's Snowball Swarm | Goal12/E01 | 0.5–1 | 半径区域、目标收集与升环 | 官方EEPC正文与XGE重印、勘误已核 |
| 2 · Spider Climb | Goal3.1-E/E05 | 1–2 | 爬行/顶面位置、专注结束与坠落 | SRD5.1可读，实施前逐项复核 |
| 2 · Suggestion | Goal3.1-E/E06 | 2–4 | 语言/可理解建议、危害排除、完成/伤害结束与世界任务 | SRD5.1可读，实施前逐项复核 |
| 2 · Tasha's Mind Whip | Goal12/E06 | 1–2 | 智力豁免、禁反应和下回合行动/附赠/移动择一 | TCE原书及勘误已核（第三方托管） |
| 2 · Warding Wind | Goal12/E07 | 1–2 | 自身移动风区、听觉/火焰/烟雾/远程攻击影响 | 官方EEPC正文与XGE重印、勘误已核 |
| 2 · Web | Goal3.1-E/E07 | 1–2 | 区域支撑/进入豁免、束缚动作挣脱、地形/燃烧 | SRD5.1可读，实施前逐项复核 |
| 3 · Animate Dead | Goal3.1-E/E10 | 2–4 | 3环/分钟修正、尸骨合法性、召唤和24小时控制/续控 | SRD5.1可读，实施前逐项复核 |
| 3 · Bestow Curse | Goal3.1-E/E06 | 2–4 | 诅咒模式、自选效果裁定、升环时长/专注边界 | SRD5.1可读，实施前逐项复核 |
| 3 · Blink | Goal3.1-E/E05 | 2–4 | 回合掷骰出入以太、返场合法位置和反应目标资格 | SRD5.1可读，实施前逐项复核 |
| 3 · Catnap | Goal12/E08 | 1–2 | 自愿目标、失去意识与打断、完整短休收益及长休恢复资格 | 原书2014正文及勘误已核（第三方托管） |
| 3 · Clairvoyance | Goal3.1-E/E08 | 1–2 | 长施法、感官选择、传感器位置与可见性 | SRD5.1可读，实施前逐项复核 |
| 3 · Counterspell | Goal3.1-E/E02 | 0.5–1 | 可见施法触发、属性检定/选环与反制链恢复 | SRD5.1可读，实施前逐项复核 |
| 3 · Dispel Magic | Goal3.1-E/E13 | 0.5–1 | 新区域/物体效果来源及目标侧结束；复用B05回执/检定，保留未支持边界直到验收 | SRD5.1可读，实施前逐项复核 |
| 3 · Enemies Abound | Goal12/E06 | 1–2 | 敌友识别改变、目标随机选择/借机与受伤再豁免 | 原书2014正文及勘误已核（第三方托管） |
| 3 · Erupting Earth | Goal12/E01 | 1–2 | 区域伤害、困难地形与升环 | 官方EEPC正文与XGE重印、勘误已核 |
| 3 · Fear | Goal3.1-E/E06 | 0.5–1 | 恐惧、丢持物、必须远离/疾走和无视线重复豁免 | SRD5.1可读，实施前逐项复核 |
| 3 · Feign Death | Goal3.1-E/E03 | 1–2 | 愿意生物、外观与失能/感官/伤害/毒病计时 | PHB2014原书及勘误已核（第三方托管） |
| 3 · Fireball | Goal3.1-E/E01 | 0.25–0.5 | 区域全体目标、绕角/点燃与伤害半值 | SRD5.1可读，实施前逐项复核 |
| 3 · Flame Arrows | Goal12/E12 | 1–2 | 弹药批次身份、逐发附伤/数量/耗尽和时钟 | 官方EEPC正文与XGE重印、勘误已核 |
| 3 · Fly | Goal3.1-E/E05 | 2–4 | 垂直位置/飞行速度、升环与坠落，不能只加移动力 | SRD5.1可读，实施前逐项复核 |
| 3 · Gaseous Form | Goal3.1-E/E05 | 2–4 | 移动/穿缝/抗性/行动与装备限制，结束返形 | SRD5.1可读，实施前逐项复核 |
| 3 · Glyph of Warding | Goal3.1-E/E09 | 2–4 | 材料/长施法、移动失效、触发条件、爆炸/储法及后续事务 | SRD5.1可读，实施前逐项复核 |
| 3 · Haste | Goal3.1-E/E05 | 1–2 | 速度/AC/DEX优势、受限额外动作与结束虚弱 | SRD5.1可读，实施前逐项复核 |
| 3 · Hypnotic Pattern | Goal3.1-E/E06 | 1–2 | 区域可见目标、魅惑失能、受伤/唤醒解除 | SRD5.1可读，实施前逐项复核 |
| 3 · Intellect Fortress | Goal12/E03 | 0.5–1 | 精神相关防护、升环多目标与专注 | TCE原书及勘误已核（第三方托管） |
| 3 · Life Transference | Goal12/E01 | 1–2 | 自伤不可减免，按所受伤害的两倍治疗另一生物 | 原书2014正文及勘误已核（第三方托管） |
| 3 · Lightning Bolt | Goal3.1-E/E01 | 0.25–0.5 | 自身原点、100尺线模板、阻挡与全部目标 | SRD5.1可读，实施前逐项复核 |
| 3 · Magic Circle | Goal3.1-E/E09 | 2–4 | 长施法、限定类型、内外防护/传送豁免和时限 | SRD5.1可读，实施前逐项复核 |
| 3 · Major Image | Goal3.1-E/E04 | 2–4 | 多感官移动影像、识破、升环持久化 | SRD5.1可读，实施前逐项复核 |
| 3 · Melf's Minute Meteors | Goal12/E12 | 1–2 | 有限实体数量、初次/附赠发射与逐次区域伤害 | 官方EEPC正文与XGE重印、勘误已核 |
| 3 · Nondetection | Goal3.1-E/E08 | 1–2 | 生物/地点/物体、材料与侦察法术拦截 | SRD5.1可读，实施前逐项复核 |
| 3 · Phantom Steed | Goal3.1-E/E05 | 1–2 | 坐骑实体、骑乘/速度、受伤消散与结束卸载 | SRD5.1可读，实施前逐项复核 |
| 3 · Protection from Energy | Goal3.1-E/E03 | 0.5–1 | 元素选择、抗性来源和专注结束 | 官方SRD5.1正文及PHB2014勘误已核，[正文](https://media.wizards.com/2023/downloads/dnd/SRD_CC_v5.1.pdf#page=173) |
| 3 · Remove Curse | Goal3.1-E/E09 | 1–2 | 触及生物/物体的诅咒来源、魔法物品诅咒与解除同调边界，不能作通用驱散 | SRD5.1可读，实施前逐项复核 |
| 3 · Sending | Goal3.1-E/E08 | 1–2 | 字数、目标熟悉/回应、跨位面失败与私有记录 | SRD5.1可读，实施前逐项复核 |
| 3 · Sleet Storm | Goal3.1-E/E07 | 2–4 | 区域遮蔽、滑倒、专注检定和火焰熄灭 | SRD5.1可读，实施前逐项复核 |
| 3 · Slow | Goal3.1-E/E06 | 1–2 | 六目标、AC/DEX/移动/反应/攻击/施法延迟与解除 | 官方SRD5.1正文及PHB2014勘误已核，[正文](https://media.wizards.com/2023/downloads/dnd/SRD_CC_v5.1.pdf#page=180) |
| 3 · Spirit Shroud | Goal12/E03 | 1–2 | 类型选择、近距附伤/禁疗/减速和来源结束 | TCE原书及勘误已核（第三方托管） |
| 3 · Stinking Cloud | Goal3.1-E/E07 | 1–2 | 区域遮蔽、回合豁免/动作限制、呼吸免疫和风 | SRD5.1可读，实施前逐项复核 |
| 3 · Summon Fey | Goal12/E10 | 2–4 | 材料/stat block版本、形态特性、先攻/命令与结束 | TCE原书及勘误已核（第三方托管） |
| 3 · Summon Lesser Demons | Goal12/E10 | 2–4 | 召唤骰/数量、敌我无控制、保护圈和结束 | 原书2014正文及勘误已核（第三方托管） |
| 3 · Summon Shadowspawn | Goal12/E10 | 2–4 | 材料/stat block、情绪形态/能力和独立实体控制 | TCE原书及勘误已核（第三方托管） |
| 3 · Summon Undead | Goal12/E10 | 2–4 | 材料/stat block、形态条件/攻击和独立实体控制 | TCE原书及勘误已核（第三方托管） |
| 3 · Thunder Step | Goal12/E01 | 1–2 | 施法者/同伴传送与原地伤害分阶段 | 原书2014正文及勘误已核（第三方托管） |
| 3 · Tidal Wave | Goal12/E01 | 1–2 | 长宽高区域、倒地、区域内外熄灭无保护火焰及水消失 | 官方EEPC正文与XGE重印、勘误已核 |
| 3 · Tiny Hut | Goal3.1-E/E09 | 2–4 | 仪式/半球、进入权限/施法阻挡和施法者离开结束 | SRD5.1可读，实施前逐项复核 |
| 3 · Tiny Servant | Goal12/E10 | 2–4 | 物体转换实体与原数据块、命令和升环、0HP返物及伤害溢出 | 原书2014正文及勘误已核（第三方托管） |
| 3 · Tongues | Goal3.1-E/E08 | 0.5–1 | 理解/被理解与语言不等于心灵阅读 | SRD5.1可读，实施前逐项复核 |
| 3 · Vampiric Touch | Goal3.1-E/E12 | 0.5–1 | 按实际伤害自疗、后续动作攻击不重复扣位和结束 | SRD5.1可读，实施前逐项复核 |
| 3 · Wall of Sand | Goal12/E07 | 1–2 | 墙体遮蔽、移动成本与结束 | 官方EEPC正文与XGE重印、勘误已核 |
| 3 · Wall of Water | Goal12/E07 | 1–2 | 墙体火焰/远程攻击/冰冻分段与结束 | 官方EEPC正文与XGE重印、勘误已核 |
| 3 · Water Breathing | Goal3.1-E/E03 | 0.5–1 | 多目标、仪式、世界持续时间与呼吸能力 | 官方SRD5.1正文及PHB2014勘误已核，[正文](https://media.wizards.com/2023/downloads/dnd/SRD_CC_v5.1.pdf#page=191) |
| 4 · Arcane Eye | Goal3.1-E/E08 | 2–4 | 独立传感器、移动/狭缝、视觉来源与私有地图 | SRD5.1可读，实施前逐项复核 |
| 4 · Banishment | Goal3.1-E/E13 | 0.25–0.5 | 对新增状态/实体复验放逐期间/返场/离场及原命令恢复，保持C已声明位面边界 | SRD5.1可读，实施前逐项复核 |
| 4 · Black Tentacles | Goal3.1-E/E07 | 2–4 | 地形、触发伤害/束缚、动作挣脱与不重复触发 | SRD5.1可读，实施前逐项复核 |
| 4 · Blight | Goal3.1-E/E01 | 0.25–0.5 | 植物最大伤害/劣势，亡灵构装与非生物植物 | SRD5.1可读，实施前逐项复核 |
| 4 · Charm Monster | Goal12/E06 | 1–2 | 生物目标、交战豁免优势、施法方有害行为解除及结束知情 | 原书2014正文及勘误已核（第三方托管） |
| 4 · Confusion | Goal3.1-E/E06 | 2–4 | 控制表、随机移动/攻击、回合末豁免与父命令恢复 | 官方SRD5.1正文及PHB2014勘误已核，[正文](https://media.wizards.com/2023/downloads/dnd/SRD_CC_v5.1.pdf#page=127) |
| 4 · Conjure Minor Elementals | Goal3.1-E/E10 | 2–4 | 召唤数量/CR选择、实体先攻/命令、专注结束与死亡 | SRD5.1可读，实施前逐项复核 |
| 4 · Control Water | Goal3.1-E/E07 | 2–4 | 四种水体模式、每轮控制、船只/生物与场景数据 | SRD5.1可读，实施前逐项复核 |
| 4 · Dimension Door | Goal3.1-E/E05 | 1–2 | 坐标/描述落点、愿意同行者及占位失败伤害 | SRD5.1可读，实施前逐项复核 |
| 4 · Elemental Bane | Goal12/E03 | 1–2 | 伤害类型选择、抗性与每回合首次额外伤害 | 官方旧版正文及XGE原书、勘误已核 |
| 4 · Fabricate | Goal3.1-E/E09 | 2–4 | 原料体积/材料、工具熟练和成品身份，不能凭叙事增资产 | SRD5.1可读，实施前逐项复核 |
| 4 · Faithful Hound | Goal3.1-E/E10 | 1–2 | 守卫实体、感知警报/近距攻击、范围/时钟与解除 | SRD5.1可读，实施前逐项复核 |
| 4 · Fire Shield | Goal3.1-E/E03 | 1–2 | 冷热分支、抗性与近距受击反伤的恢复顺序 | 官方SRD5.1正文及PHB2014勘误已核，[正文](https://media.wizards.com/2023/downloads/dnd/SRD_CC_v5.1.pdf#page=144) |
| 4 · Greater Invisibility | Goal3.1-E/E04 | 1–2 | 目标与装备、攻击/施法不结束、感官例外 | SRD5.1可读，实施前逐项复核 |
| 4 · Hallucinatory Terrain | Goal3.1-E/E04 | 2–4 | 大范围环境外观、物理地形不变、接触识破 | SRD5.1可读，实施前逐项复核 |
| 4 · Ice Storm | Goal3.1-E/E01 | 0.5–1 | 300尺射程、混合伤害及到下回合结束的地形 | SRD5.1可读，实施前逐项复核 |
| 4 · Locate Creature | Goal3.1-E/E08 | 1–2 | 熟悉/类别目标、方向、流水/形态等阻挡 | SRD5.1可读，实施前逐项复核 |
| 4 · Phantasmal Killer | Goal3.1-E/E06 | 1–2 | 首次/后续豁免、恐惧与持续伤害的顺序 | SRD5.1可读，实施前逐项复核 |
| 4 · Polymorph | Goal3.1-E/E11 | 2–4 | 兽类/CR/愿意/豁免、临时统计和HP、溢出/死亡/装备及解除 | SRD5.1可读，实施前逐项复核 |
| 4 · Private Sanctum | Goal3.1-E/E09 | 2–4 | 多种隐私/传送防护选择、长期维持与场景区域 | SRD5.1可读，实施前逐项复核 |
| 4 · Resilient Sphere | Goal3.1-E/E06 | 2–4 | 体型/豁免、隔绝伤害/穿透、球体移动和结束 | SRD5.1可读，实施前逐项复核 |
| 4 · Secret Chest | Goal3.1-E/E09 | 2–4 | 昂贵大小箱绑定、跨位面库存、召回/遗失时钟 | SRD5.1可读，实施前逐项复核 |
| 4 · Sickening Radiance | Goal12/E07 | 2–4 | 进入/回合伤害、力竭来源、显形及结束清除 | 原书2014正文及勘误已核（第三方托管） |
| 4 · Stone Shape | Goal3.1-E/E09 | 1–2 | 触及石材体积、简单形状、孔洞/通道与地图变化 | SRD5.1可读，实施前逐项复核 |
| 4 · Stoneskin | Goal3.1-E/E03 | 0.5–1 | 核触及和自愿、100金币钻石粉、非魔法物理抗性来源及持续效果结束 | 官方SRD5.1正文及PHB2014勘误已核，[正文](https://media.wizards.com/2023/downloads/dnd/SRD_CC_v5.1.pdf#page=183) |
| 4 · Storm Sphere | Goal12/E07 | 2–4 | 持续球区伤害/地形与附赠远程攻击 | 官方EEPC正文与XGE重印、勘误已核 |
| 4 · Summon Aberration | Goal12/E10 | 2–4 | 材料/stat block、形态能力和独立实体控制 | TCE原书及勘误已核（第三方托管） |
| 4 · Summon Construct | Goal12/E10 | 2–4 | 构装形态与命令，勘误四环40HP、五环起每高一环加15HP | TCE原书及勘误已核（第三方托管） |
| 4 · Summon Elemental | Goal12/E10 | 2–4 | 材料/stat block、元素形态/移动和独立实体控制 | TCE原书及勘误已核（第三方托管） |
| 4 · Summon Greater Demon | Goal12/E10 | 2–4 | 指定召唤/指挥、真名豁免与失控、提前断专注后的1d6轮残留 | 原书2014正文及勘误已核（第三方托管） |
| 4 · Vitriolic Sphere | Goal12/E01 | 1–2 | 20尺球形、首次与回合末酸伤、成功半伤和独立结束 | 官方EEPC正文与XGE重印、勘误已核 |
| 4 · Wall of Fire | Goal3.1-E/E07 | 2–4 | 墙体形状/热侧、初次与进入/结束伤害和可见性 | SRD5.1可读，实施前逐项复核 |
| 4 · Watery Sphere | Goal12/E07 | 2–4 | 半径5尺、按体型自动成功或自愿失败、球体容量/撞击/随行及释放 | 官方EEPC正文与XGE重印、勘误已核 |

具体依赖由前置批次和共用基础构成。估算按原192项计算。TCE可选名单另见[名单核验](eldritch-tce-additional-wizard-spells-350.md)。
