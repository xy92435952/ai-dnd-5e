"""Player-visible implementation scope, independent of spell names in prompts.

This describes the executable implementation, not completeness of the 2014
rules. Keep admission checks before any resource/state mutation. Catalog data
cannot opt itself into an executor by supplying a support annotation.
"""

LABELS = {'complete': '完整支持', 'simplified': '简化支持',
          'narrative': '叙事用途', 'unsupported': '未支持'}

REACTIONS = {'Shield', 'Counterspell', 'Hellish Rebuke', 'Absorb Elements', 'Feather Fall'}
CONDITIONS = {'Guidance', 'Resistance', 'Bless', 'Hold Person', 'Entangle', 'Web',
              'Command', 'Faerie Fire', 'Blindness/Deafness', 'Fear', 'Silence',
              'Hex', "Hunter's Mark", 'Divine Favor', 'Bane'}
NARRATIVE = {'Mage Hand', 'Light', 'Prestidigitation', 'Druidcraft',
             'Thaumaturgy', 'Message', 'Detect Magic', 'Speak with Animals'}
# These descriptions promise specific mechanics which a generic status cannot
# reproduce. Enable each only when its own executor and persistence are present.
MISSING = {
    'Stoneskin': '材料扣费与持续效果执行器正在内部验收；完整伤害来源、自愿目标及施法成分尚待补齐，暂不开放施放。',
    'Mass Heal': '共享治疗池的分配流程正在补齐，不能按每个目标各恢复700点结算。',
    'Delayed Blast Fireball': '蓄能、触碰与延迟引爆流程正在补齐。',
    'Regenerate': '一分钟施法与逐回合再生流程正在补齐。',
    'Resurrection': '一小时施法、复活材料及恢复后果正在补齐。',
}


def support_entry(status, summary, *, combat_mode='unavailable', limitations=()):
    return {'status': status, 'label': LABELS[status], 'summary': summary,
            'combat_mode': combat_mode, 'limitations': list(limitations),
            'rules_version': '5e_2014', 'scope': '当前游戏实现'}


def _registry_names():
    from services.spell_service import SPELL_REGISTRY
    return {**{k.casefold(): v.get('name_en', k) for k, v in SPELL_REGISTRY.items()},
            **{str(v.get('name_en', k)).casefold(): v.get('name_en', k) for k, v in SPELL_REGISTRY.items()}}


def spell_support(name, spell, *, _names=None):
    canonical = str(spell.get('name_en') or name)
    # Resolve localized names from the authoritative registry only. A caller's
    # support field is intentionally ignored.
    from services.combat_spell_effect_service import SPELL_CONDITIONS, RESURRECTION_SPELLS
    lookup = _registry_names() if _names is None else _names
    aliases = {'睡眠术': 'Sleep', '迷踪步': 'Misty Step'}
    canonical = aliases.get(canonical, lookup.get(canonical.casefold(), canonical))
    canonical = next((key for key in REACTIONS | CONDITIONS | NARRATIVE | set(MISSING)
                      if key.casefold() == canonical.casefold()), canonical)
    if canonical in MISSING:
        return support_entry('unsupported', MISSING[canonical])
    if canonical == 'Disguise Self':
        return support_entry('simplified', '使用动作改变自己的外观。形体轮廓保持原结构，最多显得高或矮一尺，一小时后结束。', combat_mode='action', limitations=[
            '普通战斗、玩家准备与可信探索可按观察者显示外观。支持随身物品、幻象配饰、接触检查、调查辨析、主动解消和战斗内驱散。',
            '托管队友和敌方可选预设装束或帽饰，普通施放或准备后在所选生物满足触发条件时释放，也可用动作解除自己的易容。敌方可按资料使用法术位、随意施放或天生施法。',
            '玩家已学延时法术时，支付 1 点术法点可将持续时间延至两小时。探索也支持精妙法术。'])
    if canonical == 'Minor Illusion':
        return support_entry('simplified', '在30尺内的有路径落点创造声响或五尺物体图像，持续一分钟。图像可被穿过、触碰或辨析。', combat_mode='action',
            limitations=['普通战斗及玩家准备选择一项预设声响或图像；探索可由主持从相同范围的表现中选择。',
                '可解消、重施替换。托管队友和有正式来源的敌方可普通施放或准备木椅和脚步声。天生施法按资料结算次数、成分和反制。'])
    if canonical == 'Mending':
        return support_entry('simplified', '在修复术面板选择具体破损，花费一分钟持续施法；支持随身物品、他人持有物、地面物件及场景物体与构装体。可暂停等待反应或恢复原请求。',
            combat_mode='long_casting', limitations=[
                '目标须有明确的物品或世界身份、破损尺寸、部件关系及可触及位置；不会从对话自动推断或创建破损。',
                '一分钟按十个六秒时段计时；战斗中每个自己的回合使用动作，期间保持专注。已完成的物理修复不再需要专注。',
                '仅修复所选一处物理破损，不恢复生命值、充能或失去的魔力。采用当前二维位置与触及模型。'])
    from services.combat_core_spell_service import core_spell_kind
    core = core_spell_kind(canonical, spell)
    if core == 'stoneskin':
        return support_entry('unsupported', MISSING['Stoneskin'])
    if core == 'banishment':
        return support_entry('simplified', '选择60尺内可见生物进行魅力豁免；4环一个目标，每升一环增加一个。提前结束专注会返场；维持十轮后，本位面原生目标返场，异位面原生目标离场并保留角色与世界记录。',
            combat_mode='action', limitations=[
                '一分钟按十个六秒游戏时段计时，不按现实时间。结束战斗后仍保持原专注和剩余时限，探索和后续遭遇继续计时；未知原生位面的旧生物视为本位面原生。',
                '保留原场地的二维5尺方格、起点、障碍和危险；返场优先原格，否则最近合法空格，同距按行列排序。全图占满时等待空格，不覆盖棋子。',
                '原地点站位不明时保留待返状态，主持者可复核已知占位。隐藏人物从未提供位置或旧站位已失效时，可明确选择一次私有站位裁定；旧坐标及高度记录保留，新裁定按原场地平面格占位，重试不重抽。仍可信的高度站位保持不变。',
                '返场接入格子危险、豁免选择及战内现有准备动作。施放时验证已实现的成分条件；完整立体空间、感官和特殊成分豁免尚未完整模拟。新施放仍只提供战斗入口。',
                '完整时限离场的角色保留归属、HP和已知信息，不参加当前场景行动、休息或新战斗；尚无跨位面寻回的游戏流程。'])
    if core == 'dispel':
        return support_entry('simplified', '选择120尺内一名生物；按每个已记录持续法术的实际环级分别驱散。低于或等于所用法术位自动结束，更高环级进行施法属性检定（DC 10＋环级）。',
            combat_mode='action', limitations=['仅结束选中目标上的法术，包括有益效果；不清除其他目标或非法术能力。旧来源环级未知时保留并提示。',
                '战外在探索施法面板选择可信站位的队友或可定位的具名NPC，含言语、姿势与反制。物体和独立场景魔法仍待接入。',
                '支持诗人半熟练、防护法师10级熟练加值与能力检定劣势；神导术自动用于首个检定，可选吟游激励等额外窗口未接入。'])
    if core == 'mage_armor':
        return support_entry('simplified', '触及一名未穿甲的队伍角色，基础 AC 采用 13＋敏捷；与其他基础公式取较高值，可持盾，持续 8 小时且无需专注，穿甲时结束。',
            combat_mode='action', limitations=['当前默认队伍角色愿意接受增益；战外采用同场景可接近触及的抽象；非队伍 NPC 与怪物目标尚未接入。',
                '角色卡支持战外施放和原施法者用动作解除；材料不消耗。法器须持握，材料包须有空手取用；材料或法器所在手可同时完成姿势，沉默或被堵嘴时无法施放。特殊成分豁免与延时超魔尚未接入；重复施放刷新一个效果，不叠加。'])
    if core == 'sleep':
        return support_entry('complete', '用一个动作在90尺内选点。20尺范围内，按当前生命值从低到高分配5d8睡眠池，每升一环增加2d8，持续一分钟。', combat_mode='action',
            limitations=[
                '需要言语、姿势和材料。范围含施法者和友军，跳过已昏迷、亡灵及符合免疫条件的生物。完全掩护阻挡，三维格中心边界计入。',
                '受术者昏迷、倒地并放下手持物。受到伤害、被用动作接触唤醒或效果到期时结束昏迷来源。战斗和探索共用六秒游戏时钟。',
                '支持普通施法、AI、准备释放及原反制链。探索施法需要可信场景坐标，地图NPC还须有明确身份和生命值。'])
    if core:
        summaries = {'teleport': '附赠动作瞬移至 30 尺内可见空格，不消耗移动力，不触发借机攻击。',
            'stabilize': '触及一个仍活着的 0 HP 生物并稳定伤势；不治疗、不复活，对亡灵和构装体无效。'}
        return support_entry('simplified', summaries[core], combat_mode='action',
            limitations=['采用当前 5 尺方格战场；光照、材料和装备掉落细节未完整模拟。'])
    if canonical == 'Absorb Elements':
        return support_entry('complete', '受到强酸、寒冷、火焰、闪电或雷鸣伤害时可用反应。选择实际伤害类型和可用环位，抗性持续至下一回合开始。',
            combat_mode='reaction', limitations=['需要姿势成分。已学精妙施法的术士可以免除。合法魔法学徒次数与普通环位分别选择。',
                '下一回合首次近战命中额外造成原类型伤害，每一环1d6。可信探索沿六秒世界时钟。',
                '同一击的多个合格元素只选择一种。新请求和原回执保留实际选择。'])
    if canonical == 'Scorching Ray':
        return support_entry('complete', '支持看完上一束结果再选下一目标，也可提前分配全部射线；独立攻击与防御选择，整次施法消耗一个法术位。',
            combat_mode='action', limitations=['普通施法和角色准备释放可逐束选目标；准备释放的第一束仍沿用移动触发目标。AI与敌人既存准备释放目前默认集火。',
                '逐束减伤、专注不屈与伤后地狱斥责已接入，含反击自身的豁免和减伤选择；地狱斥责目前仅支持已学法术与1环普通法术位。',
                '采用逐束结算的项目裁定：施法者受反击失去行动能力后停止尚未结算的射线；已结算伤害和法术位保留。',
                '射程120尺，每束2d6火焰伤害，升环每环多一束；言语和姿势受施法条件限制。已知位置不可见时按双方视线处理攻击优劣势；怪物护盾自主决策不在当前策略中。'])
    if canonical == 'Eldritch Blast':
        return support_entry('simplified', '当前仅结算一条1d10射线；高等级多束攻击尚未接通。',
            combat_mode='action', limitations=['5／11／17级的2／3／4束射线必须分别选目标和掷攻击，不能合并为一次伤害。'])
    if canonical == 'Fire Bolt':
        return support_entry('complete', '用一个动作向120尺内一名生物或一个物体作远程法术攻击。命中造成1d10火焰伤害，角色总等级5／11／17级增至2／3／4d10；暴击加倍伤害骰。未穿戴或携带的可燃物体被命中时点燃。',
            combat_mode='action', limitations=[
                '需要言语和姿势，不消耗法术位；生物攻击处理双方视线、掩护及已知位置，物体只使用当前场景公开且已有明确耐久与位置的目标。',
                '物体伤害按场景明确的火焰抗性、免疫、易伤和伤害门槛处理；穿戴或携带物仍可被攻击，但不自动点燃，也不使持有者受到伤害或触发其受伤反应。',
                '项目裁定：保存点燃状态，后续燃烧按明确场景规则或主持裁定处理；未配置时不自动逐轮扣血或蔓延，驱散魔法不熄灭实际火焰。',
                '支持普通及AI生物施法、玩家准备法术的释放和恢复；玩家可分别选择移动触发者与受术物体。敌方既存准备法术仅支持生物目标，不新增自主物体准备策略。'])
    if canonical == 'Burning Hands':
        return support_entry('complete', '用一个动作从自己向所选方向喷射15尺锥形火焰；范围内所有生物作敏捷豁免，失败受3d6火焰伤害，成功减半，每升一环增加1d6。未穿戴或携带的可燃物体被点燃。',
            combat_mode='action', limitations=[
                '采用当前二维5尺方格；项目裁定沿八方向按格中心落入长15尺、末端宽15尺的锥形判定，边界计入，墙体阻断。默认不包含施法者所在格，可明确选择包含；友军和仍存活的0HP生物也受影响。',
                '需要言语和姿势；项目裁定双手须可用，战争施法者仅免武器或盾牌占手，擒抱、救援及其他持物仍限制手势。精妙施法免除言语、姿势及相应的双手手势。',
                '生物共享一次伤害骰，分别处理敏捷掩护、豁免与防御选择。物体不受本法术伤害，不排除魔法物体；纯点燃不掷伤害骰，也不产生切割之语窗口。点燃须有可信场景资料，无配置不自动逐轮伤害或蔓延。',
                '支持普通、AI及玩家准备法术；准备时保存方向和原点选项，释放时从施法者当时的位置判定。移动生物只是触发者。敌方既存准备法术可恢复释放，不新增自主准备策略。'])
    if canonical == 'Thunderwave':
        return support_entry('complete', '一个动作从自身发出雷鸣波，形成15尺立方范围。范围内所有生物作体质豁免，失败受2d8雷鸣伤害并向外推10尺，成功伤害减半。每升一环增加1d8。',
            combat_mode='action', limitations=[
                '在当前二维战场从八方向选定立方，可调整出发面偏移；按格中心及边界取范围，墙体阻断。默认排除施法者原点，可纳入受伤，自己没有推离方向。',
                '需要言语和姿势。整次施法共享伤害骰，先完成伤害与后果，再依保存先攻逐个推离。推移沿5尺格处理占位、墙体和边界，并可触发危险及准备反应。',
                '完全在范围内的未固定物体自动推移，需要可信的场景位置及尺寸。物体不受雷鸣波伤害。空范围也会发出300尺内可闻的响声；位置暴露沿当前全局隐藏状态处理。',
                '支持普通、AI及玩家准备施法。准备时保存相对方向和偏移，释放时从施法者当时的位置计算。敌方已保存的准备法术也可释放。'])
    if canonical == 'Lightning Bolt':
        return support_entry('complete', '用一个动作从自身发出长100尺、宽5尺的直线。线内所有生物作敏捷豁免，失败受8d6闪电伤害，成功减半。每升一环增加1d6。范围内未穿戴或携带的可燃物点燃。',
            combat_mode='action', limitations=[
                '当前二维战场采用八方向与格中心取样，完全掩护阻断，部分掩护计入敏捷豁免。默认排除施法者原点，玩家可主动纳入。',
                '需要言语、姿势和材料。整次施法共享伤害骰。可信场景物体仅点燃，后续燃烧按场景规则或主持裁定处理。',
                '支持普通施法、AI、玩家准备释放及敌方既存准备释放。已保存的准备方向从原施法者释放当时的位置起算。'])
    if canonical == 'Fireball':
        from services.combat_fireball_target_service import FIREBALL_SPREAD_RULE
        if FIREBALL_SPREAD_RULE == 'radius_only':
            return support_entry('complete', '用一个动作在150尺内选点。爆点20尺半径内可达生物分别作敏捷豁免，失败受8d6火焰伤害，成功减半，每升一环增加1d6。',
                combat_mode='action', limitations=[
                    '需要言语、姿势和材料。选点受完全掩护阻挡时取近侧实际爆点。采用当前二维5尺方格，按格中心距爆点的直线距离判定半径。火焰可沿开放路径绕角，完全封闭区域被阻隔。',
                    '生物共享一次伤害骰。未穿戴或携带且有可信场景资料的可燃物点燃，后续按场景规则或主持裁定处理。',
                    '普通、AI、玩家及敌方既存准备释放可恢复原记录。准备保存选点，释放时重新检查路径。狂野魔法产生的自身火球也使用此范围结算。'])
    if canonical == 'Slow':
        return support_entry('simplified', '在120尺内放置40尺立方，最多选择六个生物分别作感知豁免。', combat_mode='action',
            limitations=[
                '普通与AI施法的专注、回合末感知豁免、速度减半、护甲和敏捷豁免减2、禁止反应已接入。',
                '战棋可选立方原点与出发面，再逐个勾选受术者。迟缓中的动作与附赠动作互斥，整回合武器和法术攻击合计至多一次。',
                '动作法术的延后与准备释放仍待完成。'])
    if canonical == 'Hideous Laughter':
        return support_entry('simplified', '用一个动作选择30尺内一个可见生物。智力4或更低无效。感知豁免失败后倒地、失能且无法起身，专注至多一分钟。', combat_mode='action',
            limitations=['战斗施法和回合末再次豁免已接入。受伤触发的优势豁免、准备与反制专项验收及探索施法待完成。'])
    if canonical == 'Color Spray':
        return support_entry('complete', '用一个动作沿选定方向放出15尺锥形闪光。以6d10的共享生命池按当前生命值从低到高结算，每升一环增加2d10。', combat_mode='action',
            limitations=['需要言语、姿势和红黄蓝三色粉末或沙，可用合格材料包或法器。三维格中心与边界计入，完全掩护阻挡。',
                '跳过昏迷、无法看见闪光或免疫失明的生物。失明至原施法者下一回合结束，探索沿六秒游戏时钟推进。'])
    if canonical == 'Confusion':
        return support_entry('complete', '用一个动作选择90尺内一点。球形范围内的生物分别作感知豁免。失败者不能反应，在回合开始掷d10，并可在回合末再次豁免。', combat_mode='action',
            limitations=[
                '需要言语、姿势和材料，专注最多一分钟。四环半径10尺，每升一环增加5尺。范围按三维格中心直线距离判定，包含受影响的敌我生物和施法者。',
                '选点被墙阻挡时球心落在墙近侧，完全掩护也阻断球心向外的效果。重复豁免使用当前生效来源的原DC，其余来源按各自期限计时。',
                '六秒游戏时钟跨战斗进退连续推进。准备施法在声明时处理反制，释放后开始效果期限。'])
    if canonical == 'Ice Storm':
        from services.combat_ice_storm_rules import (
            ICE_STORM_CUTTING_WORDS_ORDER, ICE_STORM_POST_COMBAT_POLICY, ice_storm_area_enabled,
        )
        if (ICE_STORM_CUTTING_WORDS_ORDER, ICE_STORM_POST_COMBAT_POLICY) == ('bludgeoning', 'world_clock'):
            return support_entry('complete', '用一个动作在300尺内选点。半径20尺、高40尺圆柱内分别作敏捷豁免，失败受2d8钝击和4d6冷冻伤害，成功减半。每升一环增加1d8钝击。冰雹持续至施法者下回合结束。',
                combat_mode='action', limitations=[
                    '需要言语、姿势和材料。当前战场支持选地面底心或40尺顶心，按格中心及已知高度判定，边界计入。完全掩护阻挡，目标按各自掩护与抗性结算。',
                    '切割之语先扣钝击，剩余减值再扣冷冻。冰雹在空范围也形成困难地形。若战斗提前结束，剩余期限沿现有六秒游戏时钟继续，同地重入沿原期限。',
                    '支持普通、AI、玩家和敌方既存准备释放及原回执恢复。准备保存固定圆心，移动生物只是触发者。'])
        if ice_storm_area_enabled():
            return support_entry('simplified', '以300尺内的选点为圆心，结算半径20尺、高40尺圆柱内的敏捷豁免、钝击与冷冻伤害，并留下短暂冰雹。', combat_mode='action')
    if canonical == 'Blight':
        return support_entry('complete', '用一个动作选择30尺内可见目标。生物作体质豁免，失败受8d8坏死伤害，成功减半。每升一环增加1d8。亡灵和构装体不受影响。', combat_mode='action',
            limitations=['需要言语和姿势。植物生物及魔法植物作劣势体质豁免，以固定最大伤害结算，成功减半。',
                '可信场景内的非魔法非生物植物直接枯死。魔法场景植物使用已记录的体质、耐久与坏死伤害响应。',
                '支持普通施法、AI生物施法、玩家准备及敌方既存准备的生物目标。玩家可准备以独立场景植物为受术者。'])
    if canonical == 'Toll the Dead':
        return support_entry('complete', '用一个动作选择60尺内可见的单个生物。感知豁免成功不受伤害，失败受1d8坏死伤害。目标生命值未满时改用1d12。角色总等级5／11／17级增至2／3／4颗骰子。',
            combat_mode='action', limitations=[
                '需要言语和姿势。以目标作首次豁免时的有效生命池为准，包含当前野性变身形态。临时生命值不改变骰型。',
                '支持普通施法、AI、玩家准备释放及敌方既存准备释放。准备释放时检查目标视线和射程。'])
    if canonical == 'Shatter':
        return support_entry('complete', '用一个动作选择60尺内一点，10尺半径内所有生物作体质豁免；失败受3d8雷鸣伤害，成功减半，每升一环增加1d8。无机材质生物的豁免具有劣势；范围内未穿戴或携带的非魔法物体也受到伤害。',
            combat_mode='action', limitations=[
                '采用当前二维5尺方格；项目裁定按格中心直线距离不超过10尺纳入，墙体从法术中心阻断效果。范围包含友军、施法者和仍存活的0HP生物。',
                '需要言语、姿势和一小片云母；合格材料包或法器可替代，材料不消耗。无机材质与物体位置、耐久和雷鸣响应须有明确场景资料，不从名称猜测。',
                '整次施法共享伤害骰；多名诗人的切割之语按项目裁定只取最大减值，各自原骰和消耗保留。物体不作生物豁免，不因雷鸣伤害自动点燃。',
                '支持普通、AI及玩家准备法术，准备时固定法术中心，释放时检查射程与实际范围。敌方已保存的准备法术可恢复释放，不新增自主准备策略。'])
    first_cantrips = {
        'Poison Spray': '用一个动作选择10尺内可见生物；体质豁免成功不受伤，失败受1d12毒素伤害，5／11／17级增至2／3／4d12。',
        'Acid Splash': '用一个动作选择60尺内一或两名可见生物，两目标须相距不超过5尺；分别作敏捷豁免，成功不受伤，失败共用同一伤害骰。伤害为1d6，5／11／17级增至2／3／4d6；掩护计入各自豁免。',
        'Ray of Frost': '用一个动作对60尺内生物作远程法术攻击；命中受1d8寒冷伤害，5／11／17级增至2／3／4d8，暴击加倍伤害骰。命中使速度降低10尺，直到原施法者下一回合开始；已知位置但不可见时按双方视线处理优劣势。',
    }
    if canonical in first_cantrips:
        limitations = ['采用当前二维5尺方格与已知生物位置；通过战斗入口施放，校验言语和姿势，不需材料或法术位。',
            '支持玩家正式准备施法和已保存准备法术的释放、恢复；敌方自主选择新的准备动作不在当前策略中。']
        if canonical == 'Ray of Frost':
            limitations.append('战斗结束后，剩余减速沿六秒游戏时钟推进，时间未推进时保留；这是项目裁定。')
        return support_entry('complete', first_cantrips[canonical], combat_mode='action', limitations=limitations)
    if canonical == 'Shield':
        return support_entry('simplified', '你被攻击命中或成为魔法飞弹目标时可用反应。护盾提供5点AC并免疫魔法飞弹伤害，持续至你的下一回合开始。',
            combat_mode='reaction', limitations=['可以选择可用环位或合法的魔法学徒次数，支持精妙施法。升环不增加AC，反制按所付环级判定。',
                '护盾跨战斗的最后六秒与横扫次目标的新施盾窗口仍待项目裁定。'])
    if canonical == 'Feather Fall':
        return support_entry('simplified', '你或60尺内有生物坠落时可用反应，可选最多五名范围内正在坠落的生物。可用环位按实际支付。',
            combat_mode='reaction', limitations=['保护最多持续一分钟。使用更高环位时，保护效果相同，反制按实际施法环级判定。',
                '一般坠落保护到期后的计伤方式仍待项目裁定。'])
    if canonical == 'Magic Missile':
        return support_entry('complete', '用一个动作向120尺内可见生物发射三枚同时命中的飞弹，可集中或分别分配；每升一环多一枚。消耗一次法术位，需要言语和姿势，不掷攻击骰。',
            combat_mode='action', limitations=['项目裁定：整次施法共掷一次1d4+1，所有飞弹共用；每枚分别作为伤害事件，结算专注与0HP受伤的死亡豁免失败。护盾术挡住指向该目标的全部飞弹。',
                '支持玩家准备释放时分配目标，第一枚须指向触发者；AI默认集火，敌方既存准备法术可释放，但不新增自主准备或怪物护盾策略。',
                '采用当前二维5尺战场；历史已付费、已保存的施法沿原结算事实恢复。'])
    hit_cantrips = {
        'Chill Touch': '用一个动作向120尺内生物作远程法术攻击。命中造成1d8坏死伤害，并禁止目标恢复生命值至原施法者下回合开始；亡灵对该施法者的攻击劣势持续至该回合结束。',
        'Shocking Grasp': '用一个动作作触及生物的近战法术攻击，目标实际穿着金属护甲时有优势。命中造成1d8闪电伤害，并使目标不能反应至其下一回合开始；命中前仍可选择护盾术。',
    }
    if canonical in hit_cantrips:
        limits = ['言语和姿势成分，不消耗法术位；5／11／17级伤害为2／3／4d8，暴击加倍伤害骰；零伤害的命中仍触发附效。',
            '采用当前二维5尺战场和已知生物位置；不可见攻击按双方视线处理，支持玩家准备施法及已保存准备法术的释放。',
            '项目裁定：战后剩余附效沿六秒游戏时钟推进；未推进时保留，重新进入战斗不重置。']
        limits.append('两个期限分别结束；驱散魔法可解除这份持续来源。' if canonical == 'Chill Touch' else
            '金属护甲以实际装备和明确材质判断，盾牌本身不授予优势；禁反应是瞬时法术后果，驱散魔法不移除。')
        return support_entry('complete', hit_cantrips[canonical], combat_mode='action', limitations=limits)
    if canonical == 'Chromatic Orb':
        return support_entry('complete', '用一个动作选择90尺内可见生物，再选择强酸、冷冻、火焰、闪电、毒素或雷鸣。远程法术攻击命中造成3d8所选伤害，每升一环增加1d8；重击加倍伤害骰。',
            combat_mode='action', limitations=[
                '需要言语、姿势及一颗至少50金币的钻石；钻石不消耗，不能拼凑多颗价值，也不能用金币或法器替代。',
                '准备施法时固定所选元素并支付法术位；之后的释放、反应选择和恢复沿原施法继续，不重新选择元素或重复付费。',
                '适用当前二维5尺战场的可见生物；支持普通施法、AI及已声明准备动作的释放，不新增敌方自主准备策略。'])
    if canonical == 'Ray of Sickness':
        return support_entry('complete', '用一个动作向60尺内生物作远程法术攻击。命中造成2d8毒素伤害，每升一环增加1d8；再独立进行体质豁免，失败则中毒至原施法者下一回合结束。',
            combat_mode='action', limitations=[
                '需要言语和姿势；重击加倍伤害骰。体质豁免成功不减免已经命中的伤害；毒伤免疫与中毒状态免疫分别判断，零伤命中仍有对应豁免。',
                '同名中毒不叠加，按保存的较高豁免DC生效，等DC取最近来源；其余来源继续计时。中毒属于瞬时法术后果，不能用驱散魔法解除。',
                '用户裁定：战后剩余中毒沿六秒游戏时钟，未推进时保留、推进一个时段到期，重入战斗不重置。',
                '适用当前二维5尺战场和已知生物位置；不要求目标可见，攻击仍处理双向视线和掩护。支持普通施法、AI及已声明准备动作的释放。'])
    if canonical == 'Counterspell':
        return support_entry('complete', '看见60尺内的生物正在施法时可用反应。选择三环或更高环位，所用环位足够时自动打断，否则作施法属性检定。', combat_mode='reaction',
            limitations=['需要姿势成分。已学精妙施法的术士可以同时选择相应超魔。保留可感知成分的施法仍可被反制。',
                '准备法术在声明施放时可被反制，触发时释放已保存的效果。探索使用当前可信场景位置。',
                '原法术和每层反制各自保存已付费用、结算及回执。'])
    if canonical in REACTIONS:
        return support_entry('simplified', '通过对应反应提示使用；不能作为普通行动直接施放。',
                             combat_mode='reaction', limitations=['仅覆盖已实现的触发条件与目标。'])
    if spell.get('type') in {'damage', 'heal'}:
        return support_entry('simplified', '支持当前伤害或治疗结算；特殊附加效果请查看限制。',
                             combat_mode='action', limitations=[
                                 '持续区域、再次施放、特殊目标与附加效果尚未逐项完成规则验收。',
                                 '物质材料和仪式施法流程尚未完整实现。'])
    if canonical in CONDITIONS or canonical in SPELL_CONDITIONS or spell.get('condition'):
        return support_entry('simplified', '支持已映射的状态与专注；不代表描述中的全部特殊效果。',
                             combat_mode='action', limitations=[
                                 '目标数量、区域持续与特殊解除条件仍需逐法术验收。'])
    if canonical in {'Armor of Agathys', '寒冰护甲'} or canonical in RESURRECTION_SPELLS:
        return support_entry('simplified', '支持临时生命或复活的基础结算。', combat_mode='action',
                             limitations=['昂贵材料、死亡时限与全部恢复后果未完整实现。'])
    if canonical in NARRATIVE:
        return support_entry('narrative', '可向主持描述用途；没有自动战斗效果，叙事不代表数值已经生效。')
    return support_entry('unsupported', '此能力尚无已接入的战斗效果，暂不能在战斗中施放。')


def catalog_with_support(entries):
    """Build the alias lookup once per catalog read, including during draft validation."""
    names = _registry_names()
    return [with_spell_support(name, spell, _names=names) for name, spell in entries]


def with_spell_support(name, spell, *, _names=None):
    from services.spell_reference_service import public_spell_identity
    from services.spell_material_service import material_requirement
    from services.spell_component_service import component_definition
    from services.combat_ice_storm_cast_service import is_ice_storm
    from services.combat_ice_storm_rules import ice_storm_area_enabled
    material = material_requirement(spell)
    entry = {'name': name, **spell, 'support': spell_support(name, spell, _names=_names),
            **({'area_shape': 'cylinder'} if is_ice_storm(spell) and ice_storm_area_enabled() else {}),
            **({'material_component': material} if material else {}),
            'identity': public_spell_identity(name, spell), 'component_definition': component_definition(spell)}
    if spell.get('name_en') == 'Fireball':
        from services.combat_fireball_target_service import FIREBALL_SPREAD_RULE, FIREBALL_SPREAD_LIMITS
        if FIREBALL_SPREAD_RULE in FIREBALL_SPREAD_LIMITS:
            entry['fireball_spread_rule'] = FIREBALL_SPREAD_RULE
    return entry


def spell_admission_error(name, spell, *, has_illusion_placement=False, has_disguise_cast=False):
    from services.combat_minor_illusion_service import is_minor_illusion
    if is_minor_illusion(spell) and not has_illusion_placement:
        return '次级幻象须通过普通施法选择形式、表现及落点；未消耗本次行动或法术位。'
    if spell.get('name_en') == 'Disguise Self' and not has_disguise_cast:
        return '易容术须通过普通施法选择自己的外观与施法资源；未消耗本次行动或法术位。'
    support = spell_support(name, spell)
    if support['combat_mode'] == 'long_casting':
        return f'{name}需要长时间施法，请在修复术面板选择破损并开始；未消耗本次行动或法术位。'
    if support['combat_mode'] == 'unavailable':
        return f"{name}：{support['summary']}未消耗本次行动或法术位。"
    return None


CLASS_SUPPORT = {
    'Barbarian': ('狂暴、鲁莽攻击与基础成长', '子职业和特殊交互仍需逐项验收。'),
    'Bard': ('吟游激励与施法资源', '法术效果、子职业与激励变体的覆盖程度不同。'),
    'Cleric': ('治疗、备法与部分引导神力', '领域效果并非全部完整；请查看具体法术限制。'),
    'Druid': ('施法与四种陆地野性变身', '形态按等级和月亮结社筛选；基础形态视为已见过，装备融入。已实现生命池、护甲、速度、天生攻击、持续与恢复原形；兽类特性、游泳飞行形态和全部子职业互动未完整实现。'),
    'Fighter': ('额外攻击、回气与动作如潮', '战斗风格及子职业细节仍需逐项验收。'),
    'Monk': ('气、连击与基础职业动作', '特殊移动与子职业交互仍需逐项验收。'),
    'Paladin': ('至圣斩、圣疗与施法资源', '誓言、光环和全部目标限制仍需逐项验收。'),
    'Ranger': ('武器战斗、施法与部分子职业效果', '动物伙伴及完整追踪、生存流程尚未完成。'),
    'Rogue': ('偷袭与灵巧动作等基础能力', '子职业、环境和复杂隐匿交互仍需逐项验收。'),
    'Sorcerer': ('法术位、术法点与超魔学习', '支持2014超魔建角、成长和旧档空缺补选；瞬发及部分延时按已学选项执行，未记录选择的旧档保留原瞬发/延时预设。精妙已接入成分经过核实的普通战斗施法和准备法术，修复术长施法仍支持远程与精妙。法术位兑换、其余超魔执行与全部血脉互动尚未完整实现。'),
    'Warlock': ('契约法术位与短休恢复', '契约恩赐、魔能祈唤与全部组合未完整实现。'),
    'Wizard': ('法术书、准备法术与基础施法', '仪式、抄录与全部学派能力未完整实现。'),
    'Artificer': ('工具熟练、施法成长和长休备法', '已接通持工具施放易容术。仪式、灌注、专精和兼职业规则待接入。'),
}


def class_support_catalog():
    return {name: support_entry('simplified', summary, limitations=[limitation,
            '可创建与升级不代表所有子职业、专长或兼职业组合已完整支持。'])
            for name, (summary, limitation) in CLASS_SUPPORT.items()}
