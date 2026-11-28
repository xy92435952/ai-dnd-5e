"""B07 engineering estimates and acceptance work, not game rule definitions.

Every estimate is a judgment in 8-hour engineer-days, NOT measured Codex time
or a promise. Incremental spell work excludes the shared batch foundation.
Rule-text uncertainty remains explicit and blocks implementing that row from
memory. Public source metadata alone does not authorize a support promotion.
"""

BATCHES = {
    'E00': {'title': '来源、合法学习、费用与持久效果基础', 'depends_on': [], 'shared_days': [4, 8],
        'risk': '高：稳定法术身份、版本/允许书籍、旧档原名额、成分/材料及长施法事务会影响所有入口。'},
    'E01': {'title': '即时伤害、逐弹/逐束与命中附效', 'depends_on': ['E00'], 'shared_days': [1, 2],
        'risk': '高：全体实际目标、同时/逐次事件、禁疗/禁反应/减速要跨主动/AI/准备一致。'},
    'E02': {'title': '反应施法与第三施法者准入', 'depends_on': ['E00', 'E01'], 'shared_days': [0.5, 1],
        'risk': '高：父命令已付费、反制链、不同操作者和已有反应时钟不能重复推进。'},
    'E03': {'title': '持续增益、抗性与属性变更', 'depends_on': ['E00', 'E02'], 'shared_days': [1, 2],
        'risk': '高：同名来源替换、基础AC/体型/临时HP及世界时间与战斗轮次衔接。'},
    'E04': {'title': '感官、光照、隐形与幻象', 'depends_on': ['E00', 'E03'], 'shared_days': [2, 4],
        'risk': '高：每位观察者看到的信息不同；视觉表现不能泄漏识破状态或替代规则。'},
    'E05': {'title': '移动方式、传送与跨场景位置', 'depends_on': ['E03', 'E04'], 'shared_days': [2, 4],
        'risk': '高：垂直/攀爬/坠落、失能/专注结束、落点危险与准备动作嵌套。'},
    'E06': {'title': '控制、重复豁免与自主解除', 'depends_on': ['E03', 'E04', 'E05'], 'shared_days': [1, 2],
        'risk': '高：强制行动与角色控制者分离，来源/豁免/解除动作必须可中断续算。'},
    'E07': {'title': '持久区域、地形与进入触发', 'depends_on': ['E01', 'E05', 'E06'], 'shared_days': [2, 4],
        'risk': '高：每回合首次进入、来源回合时钟、友军/物体、移动区域及危险叠加。'},
    'E08': {'title': '探索侦察、通讯与私有发现', 'depends_on': ['E00', 'E04'], 'shared_days': [1, 2],
        'risk': '高：世界事实不能由模型凭空补齐，秘密/距离/阻挡与多人投影需权威处理。'},
    'E09': {'title': '物体、仪式与长期结界', 'depends_on': ['E00', 'E03', 'E07', 'E08'], 'shared_days': [2, 4],
        'risk': '高：物品身份、材料经济、跨场景时钟、触发条件和场景权限影响存档。'},
    'E10': {'title': '召唤实体与指挥', 'depends_on': ['E05', 'E06', 'E09'], 'shared_days': [2, 4],
        'risk': '高：独立实体/先攻/动作归属、控制到期、驱散/死亡与跨战斗保留。'},
    'E11': {'title': '变形与替换生命池', 'depends_on': ['E03', 'E05', 'E10'], 'shared_days': [1, 2],
        'risk': '高：临时统计/HP、溢出伤害、装备和原角色状态恢复，不复用不匹配的变身捷径。'},
    'E12': {'title': '持续攻击、生成武器与再次发动', 'depends_on': ['E01', 'E03', 'E09'], 'shared_days': [1, 2],
        'risk': '高：初次施法只付一次位，后续动作/召回要绑定原实例与原环级。'},
    'E13': {'title': '驱散/放逐与新增效果联合回归', 'depends_on': ['E02', 'E06', 'E07', 'E09', 'E10', 'E11', 'E12'], 'shared_days': [1, 2],
        'risk': '高：新效果必须能按来源结束；保留B05/C已签收边界，不重写历史验收。'},
}

# S/M/L/XL are relative implementation + focused test/UI effort, not importance.
EFFORT = {'S': [0.25, 0.5], 'M': [0.5, 1], 'L': [1, 2], 'XL': [2, 4], 'A': [0.25, 0.5]}

# name | relative size | spell-specific acceptance focus. Values describe work
# to verify against the linked official 2014 source, not copied spell prose.
WORK = {
    'E01': '''
Acid Splash|M|两目标相邻约束和各自豁免，禁止套用2024范围版本
Chill Touch|M|命中禁疗/亡灵例外及施法者时钟
Fire Bolt|M|生物与可燃物体目标、点燃与伤害成长
Poison Spray|S|2014近距CON豁免与成功无伤，四个成长等级
Ray of Frost|M|命中减速与来源回合到期
Shocking Grasp|M|金属护甲优势、命中禁反应与结束
Burning Hands|M|锥形全体目标、半伤、可燃物与成分
Chromatic Orb|M|可选元素、材料资格、攻击与升环
Magic Missile|L|逐弹目标、护盾免疫、同时伤害/专注事件裁定
Ray of Sickness|M|攻击命中后独立毒性豁免与短时状态
Thunderwave|L|立方原点、伤害后强制位移和物体/声响
Scorching Ray|L|复验逐束目标、防御、专注、反伤和原施法恢复
Shatter|M|无机生物豁免劣势、物体排除与区域全体目标
Fireball|M|区域全体目标、绕角/点燃与伤害半值
Lightning Bolt|M|自身原点、100尺线模板、阻挡与全部目标
Ice Storm|L|300尺射程、混合伤害及到下回合结束的地形
Blight|M|植物最大伤害/劣势，亡灵构装与非生物植物
Toll the Dead|S|受伤目标骰型与原目标HP快照，正文与勘误已单项核实
Frostbite|M|豁免伤害和下一次武器攻击劣势的消费时钟
Gust|M|生物推移、物体和环境效果分支
Infestation|M|毒伤后随机位移与不能移动的合法结果
Thunderclap|M|5尺内除施法者外生物的体质豁免，100尺可闻
Catapult|L|合法物体重量、飞行线碰撞与物体/生物伤害
Earth Tremor|L|10尺内除施法者外生物的豁免与倒地，松土和岩石困难地形及逐片清理
Ice Knife|L|先攻击后爆炸的两个阶段及友军目标
Aganazzar's Scorcher|M|直线区域与豁免半伤
Snilloc's Snowball Swarm|M|半径区域、目标收集与升环
Erupting Earth|L|区域伤害、困难地形与升环
Life Transference|L|自伤不可减免，按所受伤害的两倍治疗另一生物
Thunder Step|L|施法者/同伴传送与原地伤害分阶段
Tidal Wave|L|长宽高区域、倒地、区域内外熄灭无保护火焰及水消失
Vitriolic Sphere|L|20尺球形、首次与回合末酸伤、成功半伤和独立结束
Booming Blade|L|至少值1银币的武器、5尺内近战命中与自愿移动至少5尺的附伤及成长
Green-Flame Blade|L|至少值1银币的武器、5尺内近战命中与可选可见第二目标及成长
Lightning Lure|L|15尺可见目标的力量豁免、拉近最多10尺，结算时在5尺内才受伤
Mind Sliver|M|智力豁免伤害、施法者下回合结束前的下一次豁免减值
Sword Burst|M|5尺内除施法者外所有生物的敏捷豁免与成长
''',
    'E02': '''
Shield|M|按命中窗口自主选环、下一回合开始结束和飞弹免疫
Counterspell|L|可见施法触发、属性检定/选环与反制链恢复
Feather Fall|L|第三施法者已学准入、五目标范围与下降状态/落地
Absorb Elements|L|所有元素受伤入口、可选环级和下回合首近战附伤
''',
    'E03': '''
Blade Ward|S|2014短时武器伤害抗性，非2024攻击减骰
True Strike|M|指定目标、下一回合首攻击优势与专注
False Life|S|自用临时HP池选择、时长与升环
Mage Armor|M|补目标接受/非队伍目标和新来源模型兼容，保留8小时/穿甲结束
Enlarge/Reduce|L|体型/力量检定/武器伤害和物品变化，不能只改图标
Magic Weapon|M|合法非魔法武器身份、攻击/伤害加值及升环档位
Protection from Evil and Good|L|限定类型攻击与魅惑/恐惧/附身防护及材料
Protection from Energy|M|元素选择、抗性来源和专注结束
Stoneskin|M|核触及和自愿、100金币钻石粉、非魔法物理抗性来源及持续效果结束
Fire Shield|L|冷热分支、抗性与近距受击反伤的恢复顺序
Feign Death|L|愿意生物、外观与失能/感官/伤害/毒病计时
Water Breathing|M|多目标、仪式、世界持续时间与呼吸能力
Elemental Bane|L|伤害类型选择、抗性与每回合首次额外伤害
Intellect Fortress|M|精神相关防护、升环多目标与专注
Spirit Shroud|L|类型选择、近距附伤/禁疗/减速和来源结束
''',
    'E04': '''
Dancing Lights|L|四光源位置/间距、附赠移动与专注
Light|M|物体附着、拒绝目标豁免、明暗光和旧效果替换
Minor Illusion|L|声音/物体影像、调查识破、物理穿透和私有视图
Disguise Self|L|外观与实际体型分离、调查识破和物理接触
Fog Cloud|L|遮蔽区域、风力驱散与升环半径
Silent Image|L|可移动影像、调查/接触识破与专注
Arcanist's Magic Aura|L|物体/生物双分支、侦测欺骗及重复施放持久化
Blur|M|视觉例外与攻击劣势、专注结束
Darkness|L|物体光源、遮挡/覆盖、非魔法与魔法光照关系
Darkvision|M|目标感官距离、世界时钟及既有感官兼容
Invisibility|L|升环多目标、携带装备、攻击/施法逐目标结束
Mirror Image|L|分身转移阈值、10+DEX的AC和感官例外
Phantasmal Force|XL|单目标私有幻象、调查、合理互动及限额伤害
See Invisibility|M|不可见/以太感知与视觉条件，非自动解除隐匿
Major Image|XL|多感官移动影像、识破、升环持久化
Greater Invisibility|L|目标与装备、攻击/施法不结束、感官例外
Hallucinatory Terrain|XL|大范围环境外观、物理地形不变、接触识破
Control Flames|M|非魔法火源/范围与有限并行持续效果
Shape Water|M|水体操作、冻结占位限制和并行效果时限
Pyrotechnics|L|可见非魔法火焰的范围和熄灭、闪光/烟雾分支与结束
Skywrite|M|天空文字、风与远处观察者信息投影
''',
    'E05': '''
Expeditious Retreat|M|初次与后续附赠疾走、专注/行动经济
Floating Disk|L|跟随/承重/高度限制和地形不能通过时的状态
Jump|M|跳距倍率与移动预算、助跑和危险触发一致
Longstrider|S|移动速度增加、升环多目标与世界到期
Alter Self|XL|水栖/外貌/天生武器选择、模式切换与装备边界
Levitate|XL|体重/豁免、垂直运动控制、接触借力与结束降落
Misty Step|M|原施法位置保存、可见合法落点、危险/准备触发恢复
Rope Trick|XL|绳索/入口/异空间参与者、容量/进出与结束落地
Spider Climb|L|爬行/顶面位置、专注结束与坠落
Blink|XL|回合掷骰出入以太、返场合法位置和反应目标资格
Fly|XL|垂直位置/飞行速度、升环与坠落，不能只加移动力
Gaseous Form|XL|移动/穿缝/抗性/行动与装备限制，结束返形
Haste|L|速度/AC/DEX优势、受限额外动作与结束虚弱
Phantom Steed|L|坐骑实体、骑乘/速度、受伤消散与结束卸载
Dimension Door|L|坐标/描述落点、愿意同行者及占位失败伤害
Earthbind|L|飞行速度归零、每轮安全下降60尺及结束与落地
''',
    'E06': '''
Friends|L|非敌对目标社交优势、结束意识/态度变化与私有信息
Charm Person|L|人形目标/交战优势、伤害解除、态度与结束知情
Color Spray|L|HP池排序、失明短时结束和升环池
Hideous Laughter|L|智力门槛/失能倒地、回合与受伤豁免
Sleep|M|已有HP池/友军/免疫/叫醒，复验世界计时与新持续来源
Blindness/Deafness|M|失明/耳聋选择、升环目标数与独立重复豁免
Crown of Madness|XL|人形目标先近战攻击再移动、可及目标选择、维持动作与回合末豁免
Hold Person|L|人形目标、升环多目标、麻痹和独立回合末豁免
Ray of Enfeeblement|L|攻击命中、限定力量武器伤害减半与回合末豁免
Suggestion|XL|语言/可理解建议、危害排除、完成/伤害结束与世界任务
Bestow Curse|XL|诅咒模式、自选效果裁定、升环时长/专注边界
Fear|L|恐惧、丢持物、必须远离/疾走和无视线重复豁免
Hypnotic Pattern|L|区域可见目标、魅惑失能、受伤/唤醒解除
Slow|XL|六目标、AC/DEX/移动/反应/攻击/施法延迟与解除
Confusion|XL|控制表、随机移动/攻击、回合末豁免与父命令恢复
Phantasmal Killer|L|首次/后续豁免、恐惧与持续伤害的顺序
Resilient Sphere|XL|体型/豁免、隔绝伤害/穿透、球体移动和结束
Cause Fear|M|目标限制、升环、来源恐惧与重复豁免
Enemies Abound|L|敌友识别改变、目标随机选择/借机与受伤再豁免
Charm Monster|L|生物目标、交战豁免优势、施法方有害行为解除及结束知情
Tasha's Mind Whip|L|智力豁免、禁反应和下回合行动/附赠/移动择一
''',
    'E07': '''
Grease|L|区域困难地形、进入/回合倒地和到期
Cloud of Daggers|L|固定小区域、首次进入/回合开始伤害，不套用2024移动
Flaming Sphere|L|球体附赠移动/碰撞、回合末伤害与燃烧
Gust of Wind|L|风线、进入移动成本、推移和方向变化
Web|XL|区域支撑/进入豁免、束缚动作挣脱、地形/燃烧
Sleet Storm|XL|区域遮蔽、滑倒、专注检定和火焰熄灭
Stinking Cloud|L|区域遮蔽、回合豁免/动作限制、呼吸免疫和风
Black Tentacles|XL|地形、触发伤害/束缚、动作挣脱与不重复触发
Control Water|XL|四种水体模式、每轮控制、船只/生物与场景数据
Wall of Fire|XL|墙体形状/热侧、初次与进入/结束伤害和可见性
Create Bonfire|L|施放落点、移动进入及回合结束触发，点燃未穿戴或携带的可燃物
Mold Earth|M|泥土位移/地形与有限持续效果
Snare|L|长施法/绳料、陷阱私密/触发/悬吊与解除
Dust Devil|L|区域移动/推离、风沙与回合触发
Maximilian's Earthen Grasp|L|土手实体位置、抓握/挤压/换目标与动作挣脱
Warding Wind|L|自身移动风区、听觉/火焰/烟雾/远程攻击影响
Wall of Sand|L|墙体遮蔽、移动成本与结束
Wall of Water|L|墙体火焰/远程攻击/冰冻分段与结束
Sickening Radiance|XL|进入/回合伤害、力竭来源、显形及结束清除
Storm Sphere|XL|持续球区伤害/地形与附赠远程攻击
Watery Sphere|XL|半径5尺、按体型自动成功或自愿失败、球体容量/撞击/随行及释放
Tasha's Caustic Brew|L|30尺乘5尺直线附着酸液、回合开始伤害及本人或他人动作清除
''',
    'E08': '''
Comprehend Languages|M|听读与字面理解范围、触摸文本、密码/暗语边界
Detect Magic|L|专注/动作看灵光、遮挡材料与私有魔法事实
Identify|L|触及目标、施法时间/材料、物品/生物来源信息范围
Message|M|指定接收者私有往返、距离/障碍和组件
Detect Thoughts|XL|表层/深入思想、豁免/对抗及隐私信息来源
Locate Object|L|熟悉目标/类别/距离、阻挡与方向报告
Clairvoyance|L|长施法、感官选择、传感器位置与可见性
Nondetection|L|生物/地点/物体、材料与侦察法术拦截
Sending|L|字数、目标熟悉/回应、跨位面失败与私有记录
Tongues|M|理解/被理解与语言不等于心灵阅读
Arcane Eye|XL|独立传感器、移动/狭缝、视觉来源与私有地图
Locate Creature|L|熟悉/类别目标、方向、流水/形态等阻挡
Mind Spike|L|豁免伤害、升环每环增1d8、同位面追踪及对施法者的隐形交互
Catnap|L|自愿目标、失去意识与打断、完整短休收益及长休恢复资格
''',
    'E09': '''
Alarm|L|长施法/仪式、区域/指定豁免者、私有/声音警报和世界时钟
Mending|M|分钟施法、破口大小、物体材料与非魔法恢复边界
Mage Hand|L|手实体/承重/操控动作、物品权限和距离消散
Prestidigitation|L|效果类型、并行数量/时限和物体身份
Illusory Script|L|材料、两类观察者文本、到期/驱散与隐藏原文
Arcane Lock|L|材料、门窗容器锁定、允许者/口令和Knock交互
Continual Flame|M|材料、物体持续光源、覆盖与无热区别
Gentle Repose|L|尸体目标、腐败/不死保护与复活期限时钟
Knock|L|门/物体多锁逐一处理、秘法锁暂压与声响
Remove Curse|L|触及生物/物体的诅咒来源、魔法物品诅咒与解除同调边界，不能作通用驱散
Magic Mouth|XL|物体/材料、触发条件和长期消息/世界事件
Glyph of Warding|XL|材料/长施法、移动失效、触发条件、爆炸/储法及后续事务
Magic Circle|XL|长施法、限定类型、内外防护/传送豁免和时限
Tiny Hut|XL|仪式/半球、进入权限/施法阻挡和施法者离开结束
Fabricate|XL|原料体积/材料、工具熟练和成品身份，不能凭叙事增资产
Private Sanctum|XL|多种隐私/传送防护选择、长期维持与场景区域
Secret Chest|XL|昂贵大小箱绑定、跨位面库存、召回/遗失时钟
Stone Shape|L|触及石材体积、简单形状、孔洞/通道与地图变化
''',
    'E10': '''
Find Familiar|XL|材料/长施法、伙伴实体/感官/传递触摸法术与消散召回
Unseen Servant|L|无形仆役实体、附赠命令、搬运/伤害/距离消散
Animate Dead|XL|3环/分钟修正、尸骨合法性、召唤和24小时控制/续控
Conjure Minor Elementals|XL|召唤数量/CR选择、实体先攻/命令、专注结束与死亡
Faithful Hound|L|守卫实体、感知警报/近距攻击、范围/时钟与解除
Summon Lesser Demons|XL|召唤骰/数量、敌我无控制、保护圈和结束
Summon Greater Demon|XL|指定召唤/指挥、真名豁免与失控、提前断专注后的1d6轮残留
Tiny Servant|XL|物体转换实体与原数据块、命令和升环、0HP返物及伤害溢出
Summon Fey|XL|材料/stat block版本、形态特性、先攻/命令与结束
Summon Shadowspawn|XL|材料/stat block、情绪形态/能力和独立实体控制
Summon Undead|XL|材料/stat block、形态条件/攻击和独立实体控制
Summon Aberration|XL|材料/stat block、形态能力和独立实体控制
Summon Construct|XL|构装形态与命令，勘误四环40HP、五环起每高一环加15HP
Summon Elemental|XL|材料/stat block、元素形态/移动和独立实体控制
''',
    'E11': '''
Polymorph|XL|兽类/CR/愿意/豁免、临时统计和HP、溢出/死亡/装备及解除
''',
    'E12': '''
Acid Arrow|L|命中/未命中即时酸伤与目标回合末后续伤害
Witch Bolt|L|初次攻击后维持链、后续动作/距离/遮挡与自动结束
Vampiric Touch|L|按实际伤害自疗、后续动作攻击不重复扣位和结束
Shadow Blade|XL|武器身份、目标光照、持握/投掷/回合末消散/召回及升环成长
Dragon's Breath|L|目标获得可重复吐息动作、类型/区域与专注结束
Flame Arrows|L|弹药批次身份、逐发附伤/数量/耗尽和时钟
Melf's Minute Meteors|L|有限实体数量、初次/附赠发射与逐次区域伤害
''',
    'E13': '''
Dispel Magic|L|新区域/物体效果来源及目标侧结束；复用B05回执/检定，保留未支持边界直到验收
Banishment|A|对新增状态/实体复验放逐期间/返场/离场及原命令恢复，保持C已声明位面边界
''',
}


def work_items():
    result = {}
    for batch, content in WORK.items():
        for line in content.strip().splitlines():
            name, size, focus = line.split('|')
            assert name not in result, f'Duplicate planned spell: {name}'
            assert size in EFFORT
            result[name] = {'batch': batch, 'size': size, 'acceptance_focus': focus}
    return result


def validate_dependencies(batches):
    visiting, complete = set(), set()

    def visit(batch):
        assert batch in batches, f'Unknown dependency: {batch}'
        assert batch not in visiting, f'Dependency cycle at {batch}'
        if batch in complete:
            return
        visiting.add(batch)
        for dependency in batches[batch]['depends_on']:
            visit(dependency)
        visiting.remove(batch)
        complete.add(batch)

    for batch in batches:
        visit(batch)


def implementation_plan(row):
    item = work_items()[row['name_en']]
    minimum, maximum = EFFORT[item['size']]
    status = (row.get('runtime_support') or {}).get('status')
    # Preserve the original implementation estimate after acceptance; this
    # historical planning range is not a newly calculated remaining effort.
    if status in {'simplified', 'complete'} and item['size'] != 'A':
        minimum, maximum = max(0.25, minimum * 0.5), max(0.5, maximum * 0.5)
    phase = 'Goal3.1-E' if 'PHB2014' in row['books'] or row['name_en'] in {
        'Absorb Elements', 'Toll the Dead', 'Shadow Blade'} else 'Goal12'
    source_pending = row['rule_text_review'] == 'index_verified_full_2014_text_pending'
    authorized_translation = row['rule_text_review'] == 'user_authorized_phb_2014_translation_verified'
    reviewed_original_book = row['rule_text_review'] == 'third_party_hosted_original_2014_book_verified'
    reviewed_phb_original = row['rule_text_review'] == 'third_party_hosted_phb_2014_body_verified'
    reviewed_tce_original = row['rule_text_review'] == 'third_party_hosted_tce_2020_body_verified'
    reviewed_official_legacy = row['rule_text_review'] == 'official_legacy_body_and_original_book_verified'
    reviewed_eepc_xge = row['rule_text_review'] == 'official_eepc_body_and_xge_reprint_verified'
    reviewed_official_reprint = row['rule_text_review'] == 'official_2014_rules_reprint_verified'
    reviewed_srd_body = row['rule_text_review'] == 'official_SRD_5_1_body_verified'
    source = row.get('rule_text_evidence', {})
    srd_pages = '、'.join(map(str, source.get('srd_5_1_body_pages', [])))
    return {**item, 'phase': phase, 'estimate_days': [minimum, maximum],
        'estimate_status': 'engineering_range_not_elapsed_time',
        'estimate_confidence': 'low_source_text_pending' if source_pending else 'medium_dependency_sensitive',
        'depends_on': [*BATCHES[item['batch']]['depends_on'], item['batch'] + '-shared'],
        'risk': BATCHES[item['batch']]['risk'],
        'source_gate': '已按本批用户授权核对所提供PHB2014社区中译对应页；来源不是官方英文原页，此授权不扩大到其他法术。' if authorized_translation else
                       f"已核对第三方托管的2017年XGE原书第{source['printed_page']}页与官方2020勘误；仅此条目，不表示官方托管或SRD来源。" if reviewed_original_book else
                       f"已核对第三方托管的PHB2014原书第{source['phb2014_printed_page']}页及官方勘误；遵循现有批次依赖。" if reviewed_phb_original else
                       f"已核对第三方托管的2020年TCE原书第{source['tce_printed_page']}页及官方勘误；遵循现有批次依赖。" if reviewed_tce_original else
                       (f"已核对官方旧版正文、官方EEPC第{source['eepc_printed_page']}页、"
                        f"2017年XGE原书第{source['xge_printed_page']}页及官方勘误。") if reviewed_official_legacy else
                       (f"已核对官方EEPC第{source['eepc_printed_page']}页和XGE首印第{source['xge_printed_page']}页。"
                        "按XGE重印及勘误验收。") if reviewed_eepc_xge else
                       '已核对官方冒险附录重印的旧版正文及PHB2014勘误；遵循现有批次依赖。' if reviewed_official_reprint else
                       f'已核对官方SRD5.1第{srd_pages}页正文和PHB2014勘误；遵循现有批次依赖。' if reviewed_srd_body else
                       '取得/核对官方2014正文与勘误后才实现本行；公开索引不够。' if source_pending else
                       '实施前逐项读取官方SRD5.1对应正文并核对PHB2014勘误；不得使用5.2规则。',
        'acceptance_required': ['合法/非法目标及不扣费失败', '动作/法术位/材料只消费一次',
            '正常到期/专注断开/主动结束/驱散适用分支', '保存重载/提交前失败/提交后丢响应/同请求重放',
            '单人/AI/双人权限/控制交接/准备与反应适用入口', '桌面/390px的选择、等待、结果与恢复']}


def summarize_plan(rows):
    validate_dependencies(BATCHES)
    assert len(rows) == len(work_items()), 'Duplicate or missing planned rows'
    assert {row['name_en'] for row in rows} == set(work_items()), 'Each source spell needs exactly one work item'
    result = {}
    for phase in ('Goal3.1-E', 'Goal12'):
        selected = [row for row in rows if row['implementation_plan']['phase'] == phase]
        result[phase] = {'spell_count': len(selected), 'incremental_spell_days': [
            sum(row['estimate_days'][index] for row in selected) for index in (0, 1)], 'batches': {}}
        for batch, info in BATCHES.items():
            items = [row for row in selected if row['implementation_plan']['batch'] == batch]
            if batch != 'E00' and not items:
                continue
            result[phase]['batches'][batch] = {**info,
                'shared_days': info['shared_days'] if phase == 'Goal3.1-E' else [0, 0],
                'spell_count': len(items),
                'incremental_spell_days': [sum(row['estimate_days'][index] for row in items) for index in (0, 1)]}
        # E pays shared foundations once. Expansion estimates reuse them; their
        # adaptation/acceptance reserve is separate, not counted as another E.
        result[phase]['shared_days'] = [sum(info['shared_days'][index] for info in BATCHES.values())
            for index in (0, 1)] if phase == 'Goal3.1-E' else [5, 10]
        result[phase]['shared_basis'] = ('各批公共能力只计一次' if phase == 'Goal3.1-E' else
            '复用E基础，额外5–10工程人日用于扩展适配/验收；不再次累计各批基础。Goal9来源核实后，Goal10依赖项可提前实施。')
        result[phase]['total_engineer_days'] = [result[phase]['shared_days'][index] +
            result[phase]['incremental_spell_days'][index] for index in (0, 1)]
    return result
