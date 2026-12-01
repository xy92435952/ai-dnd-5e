"""Static DnD 5e rule tables used by character, combat, and inventory services."""

# ── 基础数据 ──────────────────────────────────────────────

ABILITY_SCORE_COSTS = {8: 0, 9: 1, 10: 2, 11: 3, 12: 4, 13: 5, 14: 7, 15: 9}
STANDARD_ARRAY = [15, 14, 13, 12, 10, 8]

HIT_DICE = {
    "Barbarian": 12, "Fighter": 10, "Paladin": 10, "Ranger": 10,
    "Monk": 8, "Rogue": 8, "Bard": 8, "Cleric": 8, "Druid": 8, "Warlock": 8,
    "Sorcerer": 6, "Wizard": 6, "Artificer": 8,
}

BASE_AC = {
    "Fighter": 16, "Paladin": 18, "Barbarian": 14,
    "Rogue": 13, "Ranger": 14, "Monk": 14,
    "Wizard": 12, "Sorcerer": 12, "Warlock": 13,
    "Cleric": 16, "Druid": 14, "Bard": 13,
}

SPELLCASTING_ABILITY = {
    "Wizard": "int", "Sorcerer": "cha", "Warlock": "cha",
    "Cleric": "wis", "Druid": "wis", "Bard": "cha",
    "Paladin": "cha", "Ranger": "wis", "Artificer": "int",
}

# ── 法术位表（按施法者类型分三张表）────────────────────────

# 全职施法者：法师/牧师/德鲁伊/术士/吟游诗人（1-9环，按等级）
SPELL_SLOTS_FULL = {
    1:  {"1st":2,"2nd":0,"3rd":0,"4th":0,"5th":0,"6th":0,"7th":0,"8th":0,"9th":0},
    2:  {"1st":3,"2nd":0,"3rd":0,"4th":0,"5th":0,"6th":0,"7th":0,"8th":0,"9th":0},
    3:  {"1st":4,"2nd":2,"3rd":0,"4th":0,"5th":0,"6th":0,"7th":0,"8th":0,"9th":0},
    4:  {"1st":4,"2nd":3,"3rd":0,"4th":0,"5th":0,"6th":0,"7th":0,"8th":0,"9th":0},
    5:  {"1st":4,"2nd":3,"3rd":2,"4th":0,"5th":0,"6th":0,"7th":0,"8th":0,"9th":0},
    6:  {"1st":4,"2nd":3,"3rd":3,"4th":0,"5th":0,"6th":0,"7th":0,"8th":0,"9th":0},
    7:  {"1st":4,"2nd":3,"3rd":3,"4th":1,"5th":0,"6th":0,"7th":0,"8th":0,"9th":0},
    8:  {"1st":4,"2nd":3,"3rd":3,"4th":2,"5th":0,"6th":0,"7th":0,"8th":0,"9th":0},
    9:  {"1st":4,"2nd":3,"3rd":3,"4th":3,"5th":1,"6th":0,"7th":0,"8th":0,"9th":0},
    10: {"1st":4,"2nd":3,"3rd":3,"4th":3,"5th":2,"6th":0,"7th":0,"8th":0,"9th":0},
    11: {"1st":4,"2nd":3,"3rd":3,"4th":3,"5th":2,"6th":1,"7th":0,"8th":0,"9th":0},
    12: {"1st":4,"2nd":3,"3rd":3,"4th":3,"5th":2,"6th":1,"7th":0,"8th":0,"9th":0},
    13: {"1st":4,"2nd":3,"3rd":3,"4th":3,"5th":2,"6th":1,"7th":1,"8th":0,"9th":0},
    14: {"1st":4,"2nd":3,"3rd":3,"4th":3,"5th":2,"6th":1,"7th":1,"8th":0,"9th":0},
    15: {"1st":4,"2nd":3,"3rd":3,"4th":3,"5th":2,"6th":1,"7th":1,"8th":1,"9th":0},
    16: {"1st":4,"2nd":3,"3rd":3,"4th":3,"5th":2,"6th":1,"7th":1,"8th":1,"9th":0},
    17: {"1st":4,"2nd":3,"3rd":3,"4th":3,"5th":2,"6th":1,"7th":1,"8th":1,"9th":1},
    18: {"1st":4,"2nd":3,"3rd":3,"4th":3,"5th":3,"6th":1,"7th":1,"8th":1,"9th":1},
    19: {"1st":4,"2nd":3,"3rd":3,"4th":3,"5th":3,"6th":2,"7th":1,"8th":1,"9th":1},
    20: {"1st":4,"2nd":3,"3rd":3,"4th":3,"5th":3,"6th":2,"7th":2,"8th":1,"9th":1},
}

# 半职施法者：圣武士/游侠（2级起，最高5环）
SPELL_SLOTS_HALF = {
    1:  {"1st":0,"2nd":0,"3rd":0,"4th":0,"5th":0},
    2:  {"1st":2,"2nd":0,"3rd":0,"4th":0,"5th":0},
    3:  {"1st":3,"2nd":0,"3rd":0,"4th":0,"5th":0},
    4:  {"1st":3,"2nd":0,"3rd":0,"4th":0,"5th":0},
    5:  {"1st":4,"2nd":2,"3rd":0,"4th":0,"5th":0},
    6:  {"1st":4,"2nd":2,"3rd":0,"4th":0,"5th":0},
    7:  {"1st":4,"2nd":3,"3rd":0,"4th":0,"5th":0},
    8:  {"1st":4,"2nd":3,"3rd":0,"4th":0,"5th":0},
    9:  {"1st":4,"2nd":3,"3rd":2,"4th":0,"5th":0},
    10: {"1st":4,"2nd":3,"3rd":2,"4th":0,"5th":0},
    11: {"1st":4,"2nd":3,"3rd":3,"4th":0,"5th":0},
    12: {"1st":4,"2nd":3,"3rd":3,"4th":0,"5th":0},
    13: {"1st":4,"2nd":3,"3rd":3,"4th":1,"5th":0},
    14: {"1st":4,"2nd":3,"3rd":3,"4th":1,"5th":0},
    15: {"1st":4,"2nd":3,"3rd":3,"4th":2,"5th":0},
    16: {"1st":4,"2nd":3,"3rd":3,"4th":2,"5th":0},
    17: {"1st":4,"2nd":3,"3rd":3,"4th":3,"5th":1},
    18: {"1st":4,"2nd":3,"3rd":3,"4th":3,"5th":1},
    19: {"1st":4,"2nd":3,"3rd":3,"4th":3,"5th":2},
    20: {"1st":4,"2nd":3,"3rd":3,"4th":3,"5th":2},
}

# 邪术师契约魔法（法术位少但等级高，短休复原）
# {"slots": 位数, "slot_level": 法术位等级}
SPELL_SLOTS_WARLOCK = {
    1:  {"slots":1,"slot_level":"1st"},
    2:  {"slots":2,"slot_level":"1st"},
    3:  {"slots":2,"slot_level":"2nd"},
    4:  {"slots":2,"slot_level":"2nd"},
    5:  {"slots":2,"slot_level":"3rd"},
    6:  {"slots":2,"slot_level":"3rd"},
    7:  {"slots":2,"slot_level":"4th"},
    8:  {"slots":2,"slot_level":"4th"},
    9:  {"slots":2,"slot_level":"5th"},
    10: {"slots":2,"slot_level":"5th"},
    11: {"slots":3,"slot_level":"5th"},
    12: {"slots":3,"slot_level":"5th"},
    13: {"slots":3,"slot_level":"5th"},
    14: {"slots":3,"slot_level":"5th"},
    15: {"slots":3,"slot_level":"5th"},
    16: {"slots":3,"slot_level":"5th"},
    17: {"slots":4,"slot_level":"5th"},
    18: {"slots":4,"slot_level":"5th"},
    19: {"slots":4,"slot_level":"5th"},
    20: {"slots":4,"slot_level":"5th"},
}

# 职业 → 施法者类型
CASTER_TYPE = {
    "Wizard": "full", "Cleric": "full", "Druid": "full",
    "Sorcerer": "full", "Bard": "full",
    "Paladin": "half", "Ranger": "half", "Artificer": "half",
    "Warlock": "pact",
    # 非施法者
    "Fighter": None, "Barbarian": None, "Monk": None,
    "Rogue": None,
}

# 各职业每级可知/可备戏法数
CANTRIPS_KNOWN = {
    "Wizard":   {1:3, 4:4, 10:5},
    "Cleric":   {1:3, 4:4, 10:5},
    "Druid":    {1:2, 4:3, 10:4},
    "Sorcerer": {1:4, 4:5, 10:6},
    "Bard":     {1:2, 4:3, 10:4},
    "Warlock":  {1:2, 4:3, 10:4},
    "Artificer": {1:2, 10:3, 14:4},
}

# 各施法职业1级时的起始已知法术数（不含戏法）
STARTING_SPELLS_COUNT: dict[str, int] = {
    "Wizard":    6,   # 法术书：3+INT修正，简化为6
    "Cleric":    4,   # 准备施法，取前4个
    "Druid":     4,
    "Sorcerer":  2,
    "Bard":      4,
    "Warlock":   2,
    "Paladin":   0,   # 半施法者，1级无法术位
    "Ranger":    0,
    "Fighter":   0,
    "Barbarian": 0,
    "Rogue":     0,
    "Monk":      0,
}

# 有施法能力的职业（戏法或已知法术 > 0）
SPELLCASTER_CLASSES = [
    "Wizard", "Cleric", "Druid", "Sorcerer", "Bard", "Warlock",
]

# ── 种族能力值加值表（SRD 5.1）────────────────────────────

RACIAL_ABILITY_BONUSES: dict[str, dict[str, int]] = {
    # 英文名
    "Human":      {"str":1,"dex":1,"con":1,"int":1,"wis":1,"cha":1},
    "Elf":        {"dex":2,"int":1},        # 高精灵，SRD默认
    "Dwarf":      {"con":2},                # 丘陵矮人（+1 WIS 含在种族特性里）
    "Halfling":   {"dex":2},
    "Gnome":      {"int":2},                # 森林侏儒 +1 DEX 含在种族特性里
    "Half-Elf":   {"cha":2,"dex":1,"wis":1},  # 另外+1+1玩家自选，默认给DEX+WIS
    "Half-Orc":   {"str":2,"con":1},
    "Dragonborn": {"str":2,"cha":1},
    "Tiefling":   {"int":1,"cha":2},
    # 中文名（相同数值）
    "人类":   {"str":1,"dex":1,"con":1,"int":1,"wis":1,"cha":1},
    "精灵":   {"dex":2,"int":1},
    "矮人":   {"con":2},
    "半身人": {"dex":2},
    "侏儒":   {"int":2},
    "半精灵": {"cha":2,"dex":1,"wis":1},
    "半兽人": {"str":2,"con":1},
    "龙裔":   {"str":2,"cha":1},
    "提夫林": {"int":1,"cha":2},
}

# ── 职业豁免熟练（SRD 标准）────────────────────────────────

CLASS_SAVE_PROFICIENCIES: dict[str, list[str]] = {
    "Barbarian": ["str","con"],
    "Fighter":   ["str","con"],
    "Paladin":   ["wis","cha"],
    "Ranger":    ["str","dex"],
    "Rogue":     ["dex","int"],
    "Monk":      ["str","dex"],
    "Cleric":    ["wis","cha"],
    "Druid":     ["int","wis"],
    "Bard":      ["dex","cha"],
    "Wizard":    ["int","wis"],
    "Sorcerer":  ["con","cha"],
    "Warlock":   ["wis","cha"],
    "Artificer": ["con","int"],
}

# ── 职业技能选择（可选项 + 选择数量）─────────────────────

ALL_SKILLS = [
    "运动","杂技","巧手","隐匿",
    "奥秘","历史","调查","自然","宗教",
    "驯兽","洞悉","医疗","感知","求生",
    "欺瞒","恐吓","表演","说服",
]

CLASS_SKILL_CHOICES: dict[str, dict] = {
    "Barbarian": {"count":2, "options":["运动","驯兽","恐吓","自然","感知","求生"]},
    "Fighter":   {"count":2, "options":["杂技","驯兽","历史","洞悉","恐吓","感知","运动","求生"]},
    "Paladin":   {"count":2, "options":["运动","洞悉","恐吓","医疗","说服","宗教"]},
    "Ranger":    {"count":3, "options":["驯兽","运动","洞悉","调查","自然","感知","隐匿","求生"]},
    "Rogue":     {"count":4, "options":["杂技","运动","欺瞒","洞悉","恐吓","调查","感知","表演","说服","巧手","隐匿"]},
    "Monk":      {"count":2, "options":["杂技","运动","历史","洞悉","宗教","隐匿"]},
    "Cleric":    {"count":2, "options":["历史","洞悉","医疗","说服","宗教"]},
    "Druid":     {"count":2, "options":["奥秘","驯兽","洞悉","医疗","自然","感知","宗教","求生"]},
    "Bard":      {"count":3, "options": ALL_SKILLS},  # 吟游诗人可选任意技能
    "Wizard":    {"count":2, "options":["奥秘","历史","洞悉","调查","医疗","宗教"]},
    "Sorcerer":  {"count":2, "options":["奥秘","欺瞒","洞悉","恐吓","说服","宗教"]},
    "Warlock":   {"count":2, "options":["奥秘","历史","调查","自然","宗教"]},
    "Artificer": {"count":2, "options":["奥秘","历史","调查","医疗","自然","感知","巧手"]},
}

RACES = [
    "人类", "精灵", "矮人", "半身人", "侏儒", "半精灵", "半兽人", "龙裔", "提夫林",
]

CLASSES = [
    "战士", "圣武士", "野蛮人", "游侠", "游荡者", "武僧",
    "牧师", "德鲁伊", "吟游诗人",
    "法师", "术士", "邪术师", "奇械师",
]

BACKGROUNDS = [
    "侍从", "罪犯", "民间英雄", "贵族", "学者", "士兵", "娱乐表演者", "隐士",
    "骗子", "异乡人", "公会工匠", "流浪儿",
]

ALIGNMENTS = [
    "守序善良", "中立善良", "混乱善良",
    "守序中立", "绝对中立", "混乱中立",
    "守序邪恶", "中立邪恶", "混乱邪恶",
]

# ── 技能 → 关联能力值映射 ──────────────────────────────────

SKILL_ABILITY_MAP: dict[str, str] = {
    "运动": "str",
    "杂技": "dex", "巧手": "dex", "隐匿": "dex",
    "奥秘": "int", "历史": "int", "调查": "int", "自然": "int", "宗教": "int",
    "驯兽": "wis", "洞悉": "wis", "医疗": "wis", "感知": "wis", "求生": "wis",
    "欺瞒": "cha", "恐吓": "cha", "表演": "cha", "说服": "cha",
    # English aliases
    "Athletics": "str",
    "Acrobatics": "dex", "Sleight of Hand": "dex", "Stealth": "dex",
    "Arcana": "int", "History": "int", "Investigation": "int",
    "Nature": "int", "Religion": "int",
    "Animal Handling": "wis", "Insight": "wis", "Medicine": "wis",
    "Perception": "wis", "Survival": "wis",
    "Deception": "cha", "Intimidation": "cha",
    "Performance": "cha", "Persuasion": "cha",
}

# ── 战斗风格（Fighter Lv1, Paladin Lv2, Ranger Lv2）────────

FIGHTING_STYLES = {
    "Archery":               {"zh": "射箭", "desc": "远程武器攻击检定+2", "ranged_attack_bonus": 2},
    "Defense":               {"zh": "防御", "desc": "穿着护甲时AC+1", "ac_bonus": 1},
    "Dueling":               {"zh": "决斗", "desc": "单手持一件近战武器且未持其他武器时，该武器伤害+2；可同时持盾", "melee_damage_bonus": 2},
    "Great Weapon Fighting": {"zh": "巨武器战斗", "desc": "双手武器伤害骰1或2可重掷（取新值）", "reroll_low": True},
    "Protection":            {"zh": "护卫", "desc": "持盾且看见攻击者时，可用反应使其对你5尺内另一目标的一次攻击劣势（掷骰前选择）", "reaction_protection": True},
    "Two-Weapon Fighting":   {"zh": "双武器战斗", "desc": "双持时副手攻击也加属性修正", "two_weapon_fighting": True},
}

FIGHTING_STYLE_CLASSES = {
    "Fighter": {"level": 1, "styles": list(FIGHTING_STYLES.keys())},
    "Paladin": {"level": 2, "styles": ["Defense", "Dueling", "Great Weapon Fighting", "Protection"]},
    "Ranger":  {"level": 2, "styles": ["Archery", "Defense", "Dueling", "Two-Weapon Fighting"]},
}

BATTLE_MASTER_MANEUVERS = {
    "precision": {"name": "Precision Attack", "desc": "Add superiority die to an attack roll."},
    "trip": {"name": "Trip Attack", "desc": "Add damage and try to knock the target prone."},
    "disarm": {"name": "Disarming Attack", "desc": "Add damage and try to make the target drop an item."},
    "riposte": {"name": "Riposte", "desc": "Strike back when a melee attacker misses."},
    "menacing": {"name": "Menacing Attack", "desc": "Add damage and try to frighten the target."},
    "pushing": {"name": "Pushing Attack", "desc": "Add damage and push the target away."},
    "goading": {"name": "Goading Attack", "desc": "On a weapon hit, add damage; a failed Wisdom save penalizes attacks against others until your next turn ends."},
    "sweeping": {"name": "Sweeping Attack", "desc": "Carry part of the attack into a nearby target."},
    "parry": {"name": "Parry", "desc": "Reduce incoming melee damage as a reaction."},
    "commanders": {"name": "Commander's Strike", "desc": "Direct an ally to strike with their reaction."},
    "distracting": {"name": "Distracting Strike", "desc": "On a weapon hit, add one superiority die to damage; the next attack against the target by someone other than you has advantage before your next turn starts. No saving throw."},
    "evasive": {"name": "Evasive Footwork", "desc": "Add a superiority die to AC while this movement continues."},
    "feinting": {"name": "Feinting Attack", "desc": "Spend one superiority die and a bonus action to feint at another creature within 5 feet. Your next attack against it this turn has advantage and adds the die to damage on a hit."},
    "lunging": {"name": "Lunging Attack", "desc": "Extend one melee weapon attack's reach by 5 feet and add the die on a hit."},
    "maneuvering": {"name": "Maneuvering Attack", "desc": "A weapon hit lets an ally use a reaction to move up to half their speed."},
    "rally": {"name": "Rally", "desc": "Use a bonus action to grant an ally temporary hit points from the die and Charisma."},
}

BATTLE_MASTER_MANEUVERS_KNOWN_BY_LEVEL = {
    3: 3,
    7: 5,
    10: 7,
    15: 9,
}

# ── 野兽形态表（Moon Druid Wild Shape）──────────────────────

WILD_SHAPE_FORMS = {
    "Wolf":    {"cr": 0.25, "hp": 11, "ac": 13, "speed": 40, "attack": {"name": "撕咬", "bonus": 4, "damage": "2d4+2", "type": "穿刺"}},
    "Bear":    {"cr": 1, "hp": 34, "ac": 11, "speed": 40, "attack": {"name": "爪击", "bonus": 5, "damage": "2d6+4", "type": "挥砍"}, "multiattack": 2},
    "Giant Spider": {"cr": 1, "hp": 26, "ac": 14, "speed": 30, "attack": {"name": "毒牙", "bonus": 5, "damage": "1d8+3", "type": "穿刺"}},
    "Giant Eagle": {"cr": 1, "hp": 26, "ac": 13, "speed": 10, "fly": 80, "attack": {"name": "利爪", "bonus": 5, "damage": "2d6+3", "type": "挥砍"}},
    "Dire Wolf": {"cr": 1, "hp": 37, "ac": 14, "speed": 50, "attack": {"name": "撕咬", "bonus": 5, "damage": "2d6+3", "type": "穿刺"}},
    "Giant Scorpion": {"cr": 3, "hp": 52, "ac": 15, "speed": 40, "attack": {"name": "钳击", "bonus": 4, "damage": "1d8+2", "type": "钝击"}, "multiattack": 3},
    "Fire Elemental": {"cr": 5, "hp": 102, "ac": 13, "speed": 50, "attack": {"name": "触碰", "bonus": 6, "damage": "2d6+3", "type": "火焰"}, "multiattack": 2, "immunities": ["火焰"], "resistances": ["钝击","穿刺","挥砍"]},
    "Earth Elemental": {"cr": 5, "hp": 126, "ac": 17, "speed": 30, "attack": {"name": "猛击", "bonus": 8, "damage": "2d8+5", "type": "钝击"}, "multiattack": 2, "immunities": ["毒素"], "resistances": ["钝击","穿刺","挥砍"]},
}

# ── 狂野魔法涌动表（Wild Magic Surge）───────────────────────

WILD_MAGIC_TABLE = [
    "你身上的皮肤变为亮蓝色，持续10分钟",
    "你周围30尺内每个生物都变得隐形，持续到下一回合",
    "你在接下来1分钟内对所有伤害获得抗性",
    "你施放了以自己为中心的火球术（3级）",
    "你恢复了一个已消耗的最低环法术位",
    "你周围30尺内的所有门窗打开",
    "你获得30天的隐形术效果，但在攻击或施法时消失",
    "你身上长出翅膀，获得30尺飞行速度，持续1分钟",
    "你对一个随机目标施放了困惑术",
    "你恢复 2d10 点生命值",
    "你变成一盆盆栽，持续到下一回合开始。你处于失能和速度为0的状态",
    "你周围10尺内每个生物受到1d10力场伤害",
    "你下一次施法不消耗法术位",
    "你的年龄变化 1d10 年（偶数变老，奇数变年轻）",
    "1d6 只猫围着你出现",
    "你获得2d10临时生命值",
    "你和一个随机可见生物互换位置",
    "你周围30尺内下起小雨，持续1分钟",
    "你的头发脱落，24小时后重新长出",
    "你接下来1分钟每说一句话都会冒出肥皂泡",
]

# ── 武器表（SRD 5.1）────────────────────────────────────────

WEAPONS = {
    # ── 简易近战 ──
    "Club":         {"zh": "棍棒",   "damage": "1d4",  "damage_type": "bludgeoning", "type": "simple_melee",  "weight": 2,  "cost": 1,   "properties": ["light"]},
    "Dagger":       {"zh": "匕首",   "damage": "1d4",  "damage_type": "piercing",    "type": "simple_melee",  "weight": 1,  "cost": 2,   "properties": ["finesse", "light", "thrown(20/60)"]},
    "Greatclub":    {"zh": "巨棒",   "damage": "1d8",  "damage_type": "bludgeoning", "type": "simple_melee",  "weight": 10, "cost": 2,   "properties": ["two-handed"]},
    "Handaxe":      {"zh": "手斧",   "damage": "1d6",  "damage_type": "slashing",    "type": "simple_melee",  "weight": 2,  "cost": 5,   "properties": ["light", "thrown(20/60)"]},
    "Javelin":      {"zh": "标枪",   "damage": "1d6",  "damage_type": "piercing",    "type": "simple_melee",  "weight": 2,  "cost": 5,   "properties": ["thrown(30/120)"]},
    "Light Hammer": {"zh": "轻锤",   "damage": "1d4",  "damage_type": "bludgeoning", "type": "simple_melee",  "weight": 2,  "cost": 2,   "properties": ["light", "thrown(20/60)"]},
    "Mace":         {"zh": "钉锤",   "damage": "1d6",  "damage_type": "bludgeoning", "type": "simple_melee",  "weight": 4,  "cost": 5,   "properties": []},
    "Quarterstaff": {"zh": "长棍",   "damage": "1d6",  "damage_type": "bludgeoning", "type": "simple_melee",  "weight": 4,  "cost": 2,   "properties": ["versatile(1d8)"]},
    "Sickle":       {"zh": "镰刀",   "damage": "1d4",  "damage_type": "slashing",    "type": "simple_melee",  "weight": 2,  "cost": 1,   "properties": ["light"]},
    "Spear":        {"zh": "矛",     "damage": "1d6",  "damage_type": "piercing",    "type": "simple_melee",  "weight": 3,  "cost": 1,   "properties": ["thrown(20/60)", "versatile(1d8)"]},
    # ── 简易远程 ──
    "Light Crossbow": {"zh": "轻弩",   "damage": "1d8",  "damage_type": "piercing", "type": "simple_ranged", "weight": 5,  "cost": 25,  "properties": ["ammunition", "range(80/320)", "loading", "two-handed"]},
    "Dart":           {"zh": "飞镖",   "damage": "1d4",  "damage_type": "piercing", "type": "simple_ranged", "weight": 0.25,"cost": 0.5, "properties": ["finesse", "thrown(20/60)"]},
    "Shortbow":       {"zh": "短弓",   "damage": "1d6",  "damage_type": "piercing", "type": "simple_ranged", "weight": 2,  "cost": 25,  "properties": ["ammunition", "range(80/320)", "two-handed"]},
    "Sling":          {"zh": "投石索", "damage": "1d4",  "damage_type": "bludgeoning","type": "simple_ranged","weight": 0,  "cost": 1,   "properties": ["ammunition", "range(30/120)"]},
    # ── 军用近战 ──
    "Battleaxe":    {"zh": "战斧",   "damage": "1d8",  "damage_type": "slashing",    "type": "martial_melee", "weight": 4,  "cost": 10,  "properties": ["versatile(1d10)"]},
    "Flail":        {"zh": "连枷",   "damage": "1d8",  "damage_type": "bludgeoning", "type": "martial_melee", "weight": 2,  "cost": 10,  "properties": []},
    "Glaive":       {"zh": "薙刀",   "damage": "1d10", "damage_type": "slashing",    "type": "martial_melee", "weight": 6,  "cost": 20,  "properties": ["heavy", "reach", "two-handed"]},
    "Greataxe":     {"zh": "巨斧",   "damage": "1d12", "damage_type": "slashing",    "type": "martial_melee", "weight": 7,  "cost": 30,  "properties": ["heavy", "two-handed"]},
    "Greatsword":   {"zh": "巨剑",   "damage": "2d6",  "damage_type": "slashing",    "type": "martial_melee", "weight": 6,  "cost": 50,  "properties": ["heavy", "two-handed"]},
    "Halberd":      {"zh": "戟",     "damage": "1d10", "damage_type": "slashing",    "type": "martial_melee", "weight": 6,  "cost": 20,  "properties": ["heavy", "reach", "two-handed"]},
    "Lance":        {"zh": "骑枪",   "damage": "1d12", "damage_type": "piercing",    "type": "martial_melee", "weight": 6,  "cost": 10,  "properties": ["reach", "special"]},
    "Longsword":    {"zh": "长剑",   "damage": "1d8",  "damage_type": "slashing",    "type": "martial_melee", "weight": 3,  "cost": 15,  "properties": ["versatile(1d10)"]},
    "Maul":         {"zh": "重锤",   "damage": "2d6",  "damage_type": "bludgeoning", "type": "martial_melee", "weight": 10, "cost": 10,  "properties": ["heavy", "two-handed"]},
    "Morningstar":  {"zh": "流星锤", "damage": "1d8",  "damage_type": "piercing",    "type": "martial_melee", "weight": 4,  "cost": 15,  "properties": []},
    "Pike":         {"zh": "长矛",   "damage": "1d10", "damage_type": "piercing",    "type": "martial_melee", "weight": 18, "cost": 5,   "properties": ["heavy", "reach", "two-handed"]},
    "Rapier":       {"zh": "细剑",   "damage": "1d8",  "damage_type": "piercing",    "type": "martial_melee", "weight": 2,  "cost": 25,  "properties": ["finesse"]},
    "Scimitar":     {"zh": "弯刀",   "damage": "1d6",  "damage_type": "slashing",    "type": "martial_melee", "weight": 3,  "cost": 25,  "properties": ["finesse", "light"]},
    "Shortsword":   {"zh": "短剑",   "damage": "1d6",  "damage_type": "piercing",    "type": "martial_melee", "weight": 2,  "cost": 10,  "properties": ["finesse", "light"]},
    "Trident":      {"zh": "三叉戟", "damage": "1d6",  "damage_type": "piercing",    "type": "martial_melee", "weight": 4,  "cost": 5,   "properties": ["thrown(20/60)", "versatile(1d8)"]},
    "War Pick":     {"zh": "战镐",   "damage": "1d8",  "damage_type": "piercing",    "type": "martial_melee", "weight": 2,  "cost": 5,   "properties": []},
    "Warhammer":    {"zh": "战锤",   "damage": "1d8",  "damage_type": "bludgeoning", "type": "martial_melee", "weight": 2,  "cost": 15,  "properties": ["versatile(1d10)"]},
    "Whip":         {"zh": "鞭子",   "damage": "1d4",  "damage_type": "slashing",    "type": "martial_melee", "weight": 3,  "cost": 2,   "properties": ["finesse", "reach"]},
    # ── 军用远程 ──
    "Longbow":        {"zh": "长弓",   "damage": "1d8",  "damage_type": "piercing", "type": "martial_ranged", "weight": 2, "cost": 50, "properties": ["ammunition", "range(150/600)", "heavy", "two-handed"]},
    "Hand Crossbow":  {"zh": "手弩",   "damage": "1d6",  "damage_type": "piercing", "type": "martial_ranged", "weight": 3, "cost": 75, "properties": ["ammunition", "range(30/120)", "light", "loading"]},
    "Heavy Crossbow": {"zh": "重弩",   "damage": "1d10", "damage_type": "piercing", "type": "martial_ranged", "weight": 18,"cost": 50, "properties": ["ammunition", "range(100/400)", "heavy", "loading", "two-handed"]},
}

# ── 护甲表（SRD 5.1）────────────────────────────────────────

ARMOR = {
    # 轻甲
    "Padded":       {"zh": "棉甲",     "ac": 11, "type": "light",  "dex_bonus": "full",  "stealth_disadvantage": True,  "weight": 8,  "cost": 5},
    "Leather":      {"zh": "皮甲",     "ac": 11, "type": "light",  "dex_bonus": "full",  "stealth_disadvantage": False, "weight": 10, "cost": 10},
    "Studded Leather":{"zh": "镶嵌皮甲","ac": 12,"type": "light", "dex_bonus": "full",  "stealth_disadvantage": False, "weight": 13, "cost": 45},
    # 中甲
    "Hide":         {"zh": "兽皮甲",   "ac": 12, "type": "medium", "dex_bonus": "max2",  "stealth_disadvantage": False, "weight": 12, "cost": 10},
    "Chain Shirt":  {"zh": "链甲衫",   "ac": 13, "type": "medium", "dex_bonus": "max2",  "stealth_disadvantage": False, "weight": 20, "cost": 50},
    "Scale Mail":   {"zh": "鳞甲",     "ac": 14, "type": "medium", "dex_bonus": "max2",  "stealth_disadvantage": True,  "weight": 45, "cost": 50},
    "Breastplate":  {"zh": "胸甲",     "ac": 14, "type": "medium", "dex_bonus": "max2",  "stealth_disadvantage": False, "weight": 20, "cost": 400},
    "Half Plate":   {"zh": "半身板甲", "ac": 15, "type": "medium", "dex_bonus": "max2",  "stealth_disadvantage": True,  "weight": 40, "cost": 750},
    # 重甲
    "Ring Mail":    {"zh": "环甲",     "ac": 14, "type": "heavy",  "dex_bonus": "none",  "stealth_disadvantage": True,  "weight": 40, "cost": 30},
    "Chain Mail":   {"zh": "锁甲",     "ac": 16, "type": "heavy",  "dex_bonus": "none",  "stealth_disadvantage": True,  "weight": 55, "cost": 75},
    "Splint":       {"zh": "夹板甲",   "ac": 17, "type": "heavy",  "dex_bonus": "none",  "stealth_disadvantage": True,  "weight": 60, "cost": 200},
    "Plate":        {"zh": "全身板甲", "ac": 18, "type": "heavy",  "dex_bonus": "none",  "stealth_disadvantage": True,  "weight": 65, "cost": 1500},
    # 盾牌
    "Shield":       {"zh": "盾牌",     "ac": 2,  "type": "shield", "dex_bonus": "none",  "stealth_disadvantage": False, "weight": 6,  "cost": 10},
}

# ── 起始装备（按职业，每项为可选方案）───────────────────────

STARTING_EQUIPMENT = {
    "Fighter": [
        {"label": "重甲战士", "items": [{"slot":"armor","name":"Chain Mail"},{"slot":"weapon","name":"Longsword"},{"slot":"offhand","name":"Shield"},{"slot":"weapon2","name":"Light Crossbow"},{"slot":"gear","name":"Explorer's Pack"}]},
        {"label": "轻装弓手", "items": [{"slot":"armor","name":"Leather"},{"slot":"weapon","name":"Longbow"},{"slot":"weapon2","name":"Two Handaxes"},{"slot":"gear","name":"Explorer's Pack"}]},
    ],
    "Paladin": [
        {"label": "重甲骑士", "items": [{"slot":"armor","name":"Chain Mail"},{"slot":"weapon","name":"Longsword"},{"slot":"offhand","name":"Shield"},{"slot":"gear","name":"Priest's Pack"}]},
        {"label": "双手武器", "items": [{"slot":"armor","name":"Chain Mail"},{"slot":"weapon","name":"Greatsword"},{"slot":"weapon2","name":"Five Javelins"},{"slot":"gear","name":"Explorer's Pack"}]},
    ],
    "Barbarian": [
        {"label": "双手斧",   "items": [{"slot":"weapon","name":"Greataxe"},{"slot":"weapon2","name":"Two Handaxes"},{"slot":"gear","name":"Explorer's Pack"}]},
        {"label": "双持战士", "items": [{"slot":"weapon","name":"Battleaxe"},{"slot":"weapon2","name":"Handaxe"},{"slot":"gear","name":"Explorer's Pack"}]},
    ],
    "Ranger": [
        {"label": "弓箭猎人", "items": [{"slot":"armor","name":"Scale Mail"},{"slot":"weapon","name":"Longbow"},{"slot":"weapon2","name":"Shortsword"},{"slot":"gear","name":"Explorer's Pack"}]},
        {"label": "双刀游侠", "items": [{"slot":"armor","name":"Leather"},{"slot":"weapon","name":"Shortsword"},{"slot":"weapon2","name":"Shortsword"},{"slot":"gear","name":"Explorer's Pack"}]},
    ],
    "Rogue": [
        {"label": "细剑窃贼", "items": [{"slot":"armor","name":"Leather"},{"slot":"weapon","name":"Rapier"},{"slot":"weapon2","name":"Shortbow"},{"slot":"gear","name":"Burglar's Pack"}]},
        {"label": "双刀暗杀", "items": [{"slot":"armor","name":"Leather"},{"slot":"weapon","name":"Shortsword"},{"slot":"weapon2","name":"Dagger"},{"slot":"gear","name":"Dungeoneer's Pack"}]},
    ],
    "Monk": [
        {"label": "短剑武僧", "items": [{"slot":"weapon","name":"Shortsword"},{"slot":"gear","name":"Dungeoneer's Pack"}]},
        {"label": "木棍武僧", "items": [{"slot":"weapon","name":"Quarterstaff"},{"slot":"gear","name":"Explorer's Pack"}]},
    ],
    "Cleric": [
        {"label": "锤盾牧师", "items": [{"slot":"armor","name":"Scale Mail"},{"slot":"weapon","name":"Mace"},{"slot":"offhand","name":"Shield"},{"slot":"gear","name":"Priest's Pack"},{"slot":"gear2","name":"Holy Symbol"}]},
        {"label": "链甲牧师", "items": [{"slot":"armor","name":"Chain Mail"},{"slot":"weapon","name":"Warhammer"},{"slot":"offhand","name":"Shield"},{"slot":"gear","name":"Explorer's Pack"},{"slot":"gear2","name":"Holy Symbol"}]},
    ],
    "Druid": [
        {"label": "皮甲德鲁伊", "items": [{"slot":"armor","name":"Leather"},{"slot":"offhand","name":"Shield"},{"slot":"weapon","name":"Scimitar"},{"slot":"gear","name":"Explorer's Pack"},{"slot":"gear2","name":"Yew Wand"}]},
        {"label": "木盾德鲁伊", "items": [{"slot":"armor","name":"Hide"},{"slot":"offhand","name":"Shield"},{"slot":"weapon","name":"Quarterstaff"},{"slot":"gear","name":"Priest's Pack"},{"slot":"gear2","name":"Yew Wand"}]},
    ],
    "Bard": [
        {"label": "细剑诗人", "items": [{"slot":"armor","name":"Leather"},{"slot":"weapon","name":"Rapier"},{"slot":"weapon2","name":"Dagger"},{"slot":"gear","name":"Entertainer's Pack"},{"slot":"gear2","name":"Lute"}]},
        {"label": "长剑诗人", "items": [{"slot":"armor","name":"Leather"},{"slot":"weapon","name":"Longsword"},{"slot":"gear","name":"Diplomat's Pack"},{"slot":"gear2","name":"Lute"}]},
    ],
    "Wizard": [
        {"label": "法杖法师", "items": [{"slot":"weapon","name":"Quarterstaff"},{"slot":"gear","name":"Scholar's Pack"},{"slot":"gear2","name":"Component Pouch"}]},
        {"label": "匕首法师", "items": [{"slot":"weapon","name":"Dagger"},{"slot":"gear","name":"Explorer's Pack"},{"slot":"gear2","name":"Arcane Focus"}]},
    ],
    "Sorcerer": [
        {"label": "轻弩术士", "items": [{"slot":"weapon","name":"Light Crossbow"},{"slot":"weapon2","name":"Dagger"},{"slot":"gear","name":"Dungeoneer's Pack"},{"slot":"gear2","name":"Arcane Focus"}]},
        {"label": "标枪术士", "items": [{"slot":"weapon","name":"Javelin"},{"slot":"weapon2","name":"Javelin"},{"slot":"gear","name":"Explorer's Pack"},{"slot":"gear2","name":"Component Pouch"}]},
    ],
    "Warlock": [
        {"label": "轻弩邪术", "items": [{"slot":"armor","name":"Leather"},{"slot":"weapon","name":"Light Crossbow"},{"slot":"weapon2","name":"Dagger"},{"slot":"gear","name":"Scholar's Pack"},{"slot":"gear2","name":"Arcane Focus"}]},
        {"label": "近战邪术", "items": [{"slot":"armor","name":"Leather"},{"slot":"weapon","name":"Rapier"},{"slot":"weapon2","name":"Dagger"},{"slot":"gear","name":"Dungeoneer's Pack"},{"slot":"gear2","name":"Component Pouch"}]},
    ],
    "Artificer": [
        {"label": "镶钉皮甲", "items": [{"slot":"armor","name":"Studded Leather"},{"slot":"weapon","name":"Dagger"},{"slot":"weapon2","name":"Handaxe"},{"slot":"weapon2","name":"Light Crossbow"},{"slot":"gear","name":"Dungeoneer's Pack"},{"slot":"gear","name":"Thieves' Tools"}]},
        {"label": "鳞甲", "items": [{"slot":"armor","name":"Scale Mail"},{"slot":"weapon","name":"Dagger"},{"slot":"weapon2","name":"Handaxe"},{"slot":"weapon2","name":"Light Crossbow"},{"slot":"gear","name":"Dungeoneer's Pack"},{"slot":"gear","name":"Thieves' Tools"}]},
    ],
}

# ── 背景特性（技能/语言/工具/特性）──────────────────────────

BACKGROUND_FEATURES = {
    # 中文键（前端使用）
    "侍从":       {"skills": ["洞悉", "宗教"],   "languages": 2, "tools": [],                                    "feature": "信仰庇护", "feature_desc": "你可以在神殿获得免费治疗和照料，信徒会为你提供食宿"},
    "罪犯":       {"skills": ["欺骗", "隐匿"],   "languages": 0, "tools": ["盗贼工具", "赌具"],                   "feature": "犯罪联络人", "feature_desc": "你在黑社会有可靠联络人，可传递消息和获取情报"},
    "民间英雄":   {"skills": ["驯兽", "求生"],   "languages": 0, "tools": ["工匠工具", "陆用载具"],               "feature": "质朴好客", "feature_desc": "平民会为你提供庇护和食宿，甚至冒险隐藏你"},
    "贵族":       {"skills": ["历史", "说服"],   "languages": 1, "tools": ["赌具"],                               "feature": "特权地位", "feature_desc": "贵族和上流社会欢迎你，平民尽力配合你"},
    "学者":       {"skills": ["奥秘", "历史"],   "languages": 2, "tools": [],                                    "feature": "研究者", "feature_desc": "你知道去哪里寻找信息，即使不知道答案也知道谁会知道"},
    "士兵":       {"skills": ["运动", "威吓"],   "languages": 0, "tools": ["赌具", "陆用载具"],                   "feature": "军衔", "feature_desc": "军事组织承认你的军衔，你可以指挥下级士兵"},
    "娱乐表演者": {"skills": ["杂技", "表演"],   "languages": 0, "tools": ["易容工具", "乐器"],                   "feature": "众望所归", "feature_desc": "你总能在酒馆或类似场所找到表演场地和免费食宿"},
    "隐士":       {"skills": ["医药", "宗教"],   "languages": 1, "tools": ["草药工具"],                           "feature": "发现", "feature_desc": "你在隐居中发现了一个重大秘密或真理"},
    "骗子":       {"skills": ["欺骗", "巧手"],   "languages": 0, "tools": ["易容工具", "伪造工具"],               "feature": "假身份", "feature_desc": "你有备用身份，包括文件和伪装"},
    "异乡人":     {"skills": ["运动", "求生"],   "languages": 1, "tools": ["乐器"],                               "feature": "流浪者", "feature_desc": "你拥有出色的方向感和记忆力，总能找到食物和淡水"},
    "公会工匠":   {"skills": ["洞悉", "说服"],   "languages": 1, "tools": ["工匠工具"],                           "feature": "公会会员", "feature_desc": "公会为你提供食宿、法律援助和社交网络"},
    "流浪儿":     {"skills": ["巧手", "隐匿"],   "languages": 0, "tools": ["易容工具", "盗贼工具"],               "feature": "城市秘径", "feature_desc": "你知道城市中的秘密通道，旅行速度翻倍"},
    # 英文键（兼容旧数据）
    "Acolyte":      {"skills": ["洞悉", "宗教"],   "languages": 2, "tools": [],                                    "feature": "信仰庇护", "feature_desc": "你可以在神殿获得免费治疗和照料，信徒会为你提供食宿"},
    "Criminal":     {"skills": ["欺骗", "隐匿"],   "languages": 0, "tools": ["盗贼工具", "赌具"],                   "feature": "犯罪联络人", "feature_desc": "你在黑社会有可靠联络人，可传递消息和获取情报"},
    "Soldier":      {"skills": ["运动", "威吓"],   "languages": 0, "tools": ["赌具", "陆用载具"],                   "feature": "军衔", "feature_desc": "军事组织承认你的军衔，你可以指挥下级士兵"},
    "Sage":         {"skills": ["奥秘", "历史"],   "languages": 2, "tools": [],                                    "feature": "研究者", "feature_desc": "你知道去哪里寻找信息，即使不知道答案也知道谁会知道"},
    "Folk Hero":    {"skills": ["驯兽", "求生"],   "languages": 0, "tools": ["工匠工具", "陆用载具"],               "feature": "质朴好客", "feature_desc": "平民会为你提供庇护和食宿，甚至冒险隐藏你"},
    "Noble":        {"skills": ["历史", "说服"],   "languages": 1, "tools": ["赌具"],                               "feature": "特权地位", "feature_desc": "贵族和上流社会欢迎你，平民尽力配合你"},
    "Entertainer":  {"skills": ["杂技", "表演"],   "languages": 0, "tools": ["易容工具", "乐器"],                   "feature": "众望所归", "feature_desc": "你总能在酒馆或类似场所找到表演场地和免费食宿"},
    "Hermit":       {"skills": ["医药", "宗教"],   "languages": 1, "tools": ["草药工具"],                           "feature": "发现", "feature_desc": "你在隐居中发现了一个重大秘密或真理"},
}

BACKGROUND_EQUIPMENT = {
    "侍从":       {"gold": 15, "items": [("Holy Symbol", 1), ("Prayer Book", 1), ("Stick of Incense", 5), ("Vestments", 1), ("Common Clothes", 1), ("Pouch", 1)]},
    "罪犯":       {"gold": 15, "items": [("Crowbar", 1), ("Dark Common Clothes", 1), ("Pouch", 1)]},
    "民间英雄":   {"gold": 10, "items": [("Artisan's Tools", 1), ("Shovel", 1), ("Iron Pot", 1), ("Common Clothes", 1), ("Pouch", 1)]},
    "贵族":       {"gold": 25, "items": [("Fine Clothes", 1), ("Signet Ring", 1), ("Scroll of Pedigree", 1), ("Purse", 1)]},
    "学者":       {"gold": 10, "items": [("Ink Bottle", 1), ("Quill", 1), ("Small Knife", 1), ("Letter from a Dead Colleague", 1), ("Common Clothes", 1), ("Pouch", 1)]},
    "士兵":       {"gold": 10, "items": [("Insignia of Rank", 1), ("Trophy from Fallen Enemy", 1), ("Gaming Set", 1), ("Common Clothes", 1), ("Pouch", 1)]},
    "娱乐表演者": {"gold": 15, "items": [("Musical Instrument", 1), ("Admirer's Favor", 1), ("Costume", 1), ("Pouch", 1)]},
    "隐士":       {"gold": 5,  "items": [("Scroll Case", 1), ("Winter Blanket", 1), ("Common Clothes", 1), ("Herbalism Kit", 1), ("Pouch", 1)]},
    "骗子":       {"gold": 15, "items": [("Fine Clothes", 1), ("Disguise Kit", 1), ("Tools of the Con", 1), ("Pouch", 1)]},
    "异乡人":     {"gold": 10, "items": [("Staff", 1), ("Hunting Trap", 1), ("Trophy from Hunted Animal", 1), ("Traveler's Clothes", 1), ("Pouch", 1)]},
    "公会工匠":   {"gold": 15, "items": [("Artisan's Tools", 1), ("Letter of Introduction", 1), ("Traveler's Clothes", 1), ("Pouch", 1)]},
    "流浪儿":     {"gold": 10, "items": [("Small Knife", 1), ("City Map", 1), ("Pet Mouse", 1), ("Token from Parents", 1), ("Common Clothes", 1), ("Pouch", 1)]},
}

BACKGROUND_EQUIPMENT.update({
    "Acolyte": BACKGROUND_EQUIPMENT["侍从"],
    "Criminal": BACKGROUND_EQUIPMENT["罪犯"],
    "Folk Hero": BACKGROUND_EQUIPMENT["民间英雄"],
    "Noble": BACKGROUND_EQUIPMENT["贵族"],
    "Sage": BACKGROUND_EQUIPMENT["学者"],
    "Soldier": BACKGROUND_EQUIPMENT["士兵"],
    "Entertainer": BACKGROUND_EQUIPMENT["娱乐表演者"],
    "Hermit": BACKGROUND_EQUIPMENT["隐士"],
    "Charlatan": BACKGROUND_EQUIPMENT["骗子"],
    "Outlander": BACKGROUND_EQUIPMENT["异乡人"],
    "Guild Artisan": BACKGROUND_EQUIPMENT["公会工匠"],
    "Urchin": BACKGROUND_EQUIPMENT["流浪儿"],
})

# ── 种族语言 ─────────────────────────────────────────────────

RACIAL_LANGUAGES = {
    "Human":      {"fixed": ["Common"],             "bonus": 1},
    "Elf":        {"fixed": ["Common", "Elvish"],    "bonus": 0},
    "Dwarf":      {"fixed": ["Common", "Dwarvish"],  "bonus": 0},
    "Halfling":   {"fixed": ["Common", "Halfling"],  "bonus": 0},
    "Gnome":      {"fixed": ["Common", "Gnomish"],   "bonus": 0},
    "Half-Elf":   {"fixed": ["Common", "Elvish"],    "bonus": 1},
    "Half-Orc":   {"fixed": ["Common", "Orc"],       "bonus": 0},
    "Dragonborn": {"fixed": ["Common", "Draconic"],  "bonus": 0},
    "Tiefling":   {"fixed": ["Common", "Infernal"],  "bonus": 0},
    # 中文别名
    "人类":       {"fixed": ["Common"],             "bonus": 1},
    "精灵":       {"fixed": ["Common", "Elvish"],    "bonus": 0},
    "矮人":       {"fixed": ["Common", "Dwarvish"],  "bonus": 0},
    "半身人":     {"fixed": ["Common", "Halfling"],  "bonus": 0},
    "侏儒":       {"fixed": ["Common", "Gnomish"],   "bonus": 0},
    "半精灵":     {"fixed": ["Common", "Elvish"],    "bonus": 1},
    "半兽人":     {"fixed": ["Common", "Orc"],       "bonus": 0},
    "龙裔":       {"fixed": ["Common", "Draconic"],  "bonus": 0},
    "提夫林":     {"fixed": ["Common", "Infernal"],  "bonus": 0},
}

ALL_LANGUAGES = [
    "Common", "Dwarvish", "Elvish", "Giant", "Gnomish", "Goblin", "Halfling", "Orc",
    "Abyssal", "Celestial", "Draconic", "Deep Speech", "Infernal", "Primordial", "Sylvan", "Undercommon",
]

# ── 法术准备类型 ─────────────────────────────────────────────

SPELL_PREPARATION_TYPE = {
    "Wizard":   "spellbook",   # 法术书：已知=法术书内容，准备=INT_mod+level
    "Cleric":   "prepared",    # 准备型：全职业表可选，准备=WIS_mod+level
    "Druid":    "prepared",    # 准备型：全职业表可选，准备=WIS_mod+level
    "Paladin":  "prepared",    # 准备型：全职业表可选，准备=CHA_mod+level/2
    "Artificer": "prepared",
    "Sorcerer": "known",       # 已知型：有限已知，始终准备
    "Bard":     "known",       # 已知型：有限已知，始终准备
    "Warlock":  "known",       # 已知型：有限已知，始终准备
    "Ranger":   "known",       # 已知型：有限已知，始终准备
}

# ── 子职业额外法术 ───────────────────────────────────────────

# PHB 2014 Cleric domain tables. These are prepared automatically.
CLERIC_DOMAIN_SPELLS = {
    "Life Domain": {
        1: ["Bless","Cure Wounds"],
        3: ["Lesser Restoration","Spiritual Weapon"],
        5: ["Beacon of Hope","Revivify"],
        7: ["Death Ward","Freedom of Movement"],
        9: ["Mass Cure Wounds","Raise Dead"],
    },
    "Light Domain": {
        1: ["Burning Hands","Faerie Fire"],
        3: ["Flaming Sphere","Scorching Ray"],
        5: ["Daylight","Fireball"],
        7: ["Guardian of Faith","Wall of Fire"],
        9: ["Flame Strike","Scrying"],
    },
    "Knowledge Domain": {
        1: ["Command","Identify"],
        3: ["Augury","Suggestion"],
        5: ["Nondetection","Speak with Dead"],
        7: ["Arcane Eye","Confusion"],
        9: ["Legend Lore","Scrying"],
    },
    "Nature Domain": {
        1: ["Animal Friendship","Speak with Animals"],
        3: ["Barkskin","Spike Growth"],
        5: ["Plant Growth","Wind Wall"],
        7: ["Dominate Beast","Grasping Vine"],
        9: ["Insect Plague","Tree Stride"],
    },
    "Tempest Domain": {
        1: ["Fog Cloud","Thunderwave"],
        3: ["Gust of Wind","Shatter"],
        5: ["Call Lightning","Sleet Storm"],
        7: ["Control Water","Ice Storm"],
        9: ["Destructive Wave","Insect Plague"],
    },
    "Trickery Domain": {
        1: ["Charm Person","Disguise Self"],
        3: ["Mirror Image","Pass without Trace"],
        5: ["Blink","Dispel Magic"],
        7: ["Dimension Door","Polymorph"],
        9: ["Dominate Person","Modify Memory"],
    },
    "War Domain": {
        1: ["Divine Favor","Shield of Faith"],
        3: ["Magic Weapon","Spiritual Weapon"],
        5: ["Crusader's Mantle","Spirit Guardians"],
        7: ["Freedom of Movement","Stoneskin"],
        9: ["Flame Strike","Hold Monster"],
    },
}

RANGER_BONUS_KNOWN_SPELLS = {
    "Gloom Stalker": {
        3: ["Disguise Self"],
        5: ["Rope Trick"],
        9: ["Fear"],
        13: ["Greater Invisibility"],
        17: ["Seeming"],
    },
}

SUBCLASS_BONUS_SPELLS = {
    **CLERIC_DOMAIN_SPELLS,
    **RANGER_BONUS_KNOWN_SPELLS,
    "Devotion":        {3: ["Protection from Evil and Good", "Sanctuary"], 5: ["Lesser Restoration", "Zone of Truth"]},
    "Vengeance":       {3: ["Bane", "Hunter's Mark"], 5: ["Hold Person", "Misty Step"]},
    "The Fiend":       {1: ["Burning Hands", "Command"], 3: ["Blindness/Deafness", "Scorching Ray"]},
    "The Archfey":     {1: ["Faerie Fire", "Sleep"], 3: ["Calm Emotions", "Phantasmal Force"]},
    "The Great Old One":{1: ["Dissonant Whispers", "Tasha's Hideous Laughter"], 3: ["Detect Thoughts", "Phantasmal Force"]},
    "Hunter":          {},  # 游侠猎人无额外法术
    "Evocation":       {},  # 塑能法师无额外法术
    "Champion":        {},  # 冠军武士非施法者
    "Thief":           {},  # 窃贼非施法者
    "Berserker":       {},  # 狂战士非施法者
    "Lore":            {},  # 博学诗人无固定额外法术
}

# ── 专长（Feats）─────────────────────────────────────────────

ASI_LEVELS = [4, 8, 12, 16, 19]
ASI_LEVELS_FIGHTER = [4, 6, 8, 12, 14, 16, 19]  # Fighter 额外 6, 14
ASI_LEVELS_ROGUE = [4, 8, 10, 12, 16, 19]        # Rogue 额外 10

FEATS = {
    "Alert":               {"zh": "警觉", "desc": "+5先攻，不会被突袭，隐藏的攻击者不对你有优势", "effects": {"initiative_bonus": 5, "no_surprise": True}},
    "Tough":               {"zh": "坚韧", "desc": "HP每级+2（含追溯）", "effects": {"hp_per_level": 2}},
    "War Caster":          {"zh": "战争施法者", "desc": "专注豁免优势；持武器或盾牌的手可完成姿势成分，不能免除材料。法术替代借机攻击尚未接入。", "effects": {"concentration_advantage": True, "somatic_weapon_shield": True}, "prereq": "Spellcasting"},
    "Great Weapon Master": {"zh": "巨武器大师", "desc": "重武器攻击-5命中+10伤害（可选），暴击/击杀后附赠攻击", "effects": {"gwm": True}},
    "Sharpshooter":        {"zh": "神射手", "desc": "远程-5命中+10伤害（可选），无视半/3/4掩体，射程不劣势", "effects": {"sharpshooter": True}},
    "Sentinel":            {"zh": "哨兵", "desc": "借机攻击命中目标速度归零，敌人攻击盟友时可借机攻击", "effects": {"sentinel": True}},
    "Polearm Master":      {"zh": "长柄武器大师", "desc": "长柄武器附赠1d4攻击，敌人进入触及时触发借机攻击", "effects": {"polearm_master": True}},
    "Shield Master":       {"zh": "盾牌大师", "desc": "附赠推撞，DEX豁免半伤可用反应减为0", "effects": {"shield_master": True}},
    "Lucky":               {"zh": "幸运", "desc": "每长休3次幸运点，可重掷任意d20", "effects": {"lucky_points": 3}},
    "Resilient":           {"zh": "坚毅", "desc": "一项属性+1并获得该属性豁免熟练", "effects": {"extra_save_prof": True}, "prereq": "选择一项属性"},
    "Observant":           {"zh": "观察者", "desc": "+5被动感知和被动调查", "effects": {"passive_perception_bonus": 5, "passive_investigation_bonus": 5}},
    "Mobile":              {"zh": "灵活", "desc": "速度+10ft，冲刺时不受困难地形影响，攻击后不触发借机", "effects": {"speed_bonus": 2, "mobile": True}},
    "Crossbow Expert":     {"zh": "弩专家", "desc": "忽略装填特性，相邻远程不劣势，手弩附赠攻击", "effects": {"crossbow_expert": True}},
    "Magic Initiate":      {"zh": "魔法学徒", "desc": "从任一职业法术表学2戏法+1个1环法术（每长休1次）", "effects": {"magic_initiate": True}},
    "Artificer Initiate":  {"zh": "奇械师入门", "desc": "以智力学习一个奇械师戏法和一个一环法术。后者每长休可免费施放一次，也可用法术位施放。熟练一种工匠工具，并可用它作为智力施法的法器。", "effects": {}},
    "Ritual Caster":       {"zh": "仪式施法者", "desc": "可将仪式标记法术以仪式形式施放", "effects": {"ritual_caster": True}, "prereq": "Intelligence or Wisdom 13"},
}

# ── 种族暗视（Darkvision）────────────────────────────────────

RACIAL_DARKVISION: dict[str, int] = {
    "Elf": 60, "Dwarf": 60, "Gnome": 60, "Half-Elf": 60,
    "Half-Orc": 60, "Tiefling": 60,
    "Dragonborn": 0, "Human": 0, "Halfling": 0,
    # 中文别名
    "精灵": 60, "矮人": 60, "侏儒": 60, "半精灵": 60,
    "半兽人": 60, "提夫林": 60,
    "龙裔": 0, "人类": 0, "半身人": 0,
}

# ── 力竭效果（Exhaustion, 5e PHB p.291）─────────────────────

EXHAUSTION_EFFECTS = {
    1: "ability_check_disadvantage",       # 能力检定劣势
    2: "speed_halved",                     # 速度减半
    3: "attack_save_disadvantage",         # 攻击检定和豁免检定劣势
    4: "hp_max_halved",                    # HP上限减半
    5: "speed_zero",                       # 速度降为0
    6: "death",                            # 死亡
}

# ── 商店杂货/消耗品（5e PHB/SRD 物品）─────────────────────

SHOP_GEAR = {
    "Healing Potion":     {"zh": "治疗药水",     "cost": 50,   "weight": 0.5, "consumable": True, "effect": "heal", "heal_dice": "2d4+2", "description": "恢复2d4+2 HP"},
    "Greater Healing Potion": {"zh": "强效治疗药水", "cost": 150, "weight": 0.5, "consumable": True, "effect": "heal", "heal_dice": "4d4+4", "description": "恢复4d4+4 HP"},
    "Antitoxin":          {"zh": "解毒剂",       "cost": 50,   "weight": 0,   "consumable": True, "effect": "antitoxin", "description": "对毒素豁免优势，持续1小时"},
    "Rope (50ft)":        {"zh": "麻绳(50尺)",   "cost": 1,    "weight": 10,  "consumable": False, "description": "50尺麻绳"},
    "Torch":              {"zh": "火把",         "cost": 0.01, "weight": 1,   "consumable": True,  "description": "照明1小时，5尺明亮光+20尺昏暗"},
    "Rations (1 day)":    {"zh": "干粮(1天)",    "cost": 0.5,  "weight": 2,   "consumable": True,  "description": "一天的干粮"},
    "Bedroll":            {"zh": "睡袋",         "cost": 1,    "weight": 7,   "consumable": False, "description": "睡袋"},
    "Backpack":           {"zh": "背包",         "cost": 2,    "weight": 5,   "consumable": False, "description": "背包（容纳30磅）"},
    "Thieves' Tools":     {"zh": "盗贼工具",     "cost": 25,   "weight": 1,   "consumable": False, "description": "盗贼工具（开锁/拆陷阱）"},
    "Holy Symbol":        {"zh": "圣徽",         "cost": 5,    "weight": 1,   "consumable": False, "description": "圣徽（施法聚焦）"},
    "Yew Wand":           {"zh": "紫杉魔杖",     "cost": 10,   "weight": 1,   "consumable": False, "description": "德鲁伊法器；拿在手中，可替代已支持德鲁伊法术的普通材料。"},
    "Lute":               {"zh": "鲁特琴",       "cost": 35,   "weight": 2,   "consumable": False, "description": "乐器；吟游诗人可将其作为已支持本职业法术的施法法器。"},
    "Arcane Focus":       {"zh": "奥术法器",     "cost": 10,   "weight": 1,   "consumable": False, "description": "奥术法器（施法聚焦）"},
    "Diamond Dust (100 gp)": {"zh": "钻石粉（100金币）", "cost": 100, "weight": 0, "consumable": False, "description": "石皮术的专用材料；每次施放消耗一份。"},
    "Component Pouch":    {"zh": "材料包",       "cost": 25,   "weight": 2,   "consumable": False, "description": "材料包（施法材料）"},
    "Grappling Hook":     {"zh": "抓钩",         "cost": 2,    "weight": 4,   "consumable": False, "description": "抓钩"},
    "Oil (flask)":        {"zh": "灯油",         "cost": 1,    "weight": 1,   "consumable": True,  "description": "灯油（可泼洒引燃，5尺区域2d6火焰伤害）"},
    "Caltrops (bag of 20)": {"zh": "铁蒺藜(20个)", "cost": 1,  "weight": 2,   "consumable": True,  "description": "铁蒺藜（5尺区域，DEX DC15否则速度降为0）"},
    "Healer's Kit":       {"zh": "医疗包",       "cost": 5,    "weight": 3,   "consumable": True,  "uses": 10, "effect": "stabilize", "description": "医疗包（10次使用，稳定濒死角色）"},
    "Arrows (20)":        {"zh": "箭矢(20支)",   "cost": 1,    "weight": 1,   "consumable": True,  "description": "箭矢20支"},
    "Bolts (20)":         {"zh": "弩矢(20支)",   "cost": 1,    "weight": 1.5, "consumable": True,  "description": "弩矢20支"},
    "Potion of Fire Resistance": {"zh": "火焰抗性药水", "cost": 300, "weight": 0.5, "consumable": True, "effect": "fire_resistance", "description": "火焰抗性，持续1小时"},
}

# ── 物品中文名统一查找表（合并 WEAPONS + ARMOR + SHOP_GEAR + 杂项）──

GEAR_PACK_ZH = {
    "Explorer's Pack":   "探险者背包",
    "Priest's Pack":     "牧师背包",
    "Burglar's Pack":    "窃贼背包",
    "Dungeoneer's Pack": "地城探险背包",
    "Entertainer's Pack":"艺人背包",
    "Diplomat's Pack":   "外交官背包",
    "Scholar's Pack":    "学者背包",
    "Two Handaxes":      "两把手斧",
    "Five Javelins":     "五根标枪",
    "Component Pouch":   "材料包",
    "Arcane Focus":      "奥术法器",
    "Mess Kit":          "餐具套装",
    "Tinderbox":         "火绒盒",
    "Waterskin":         "水袋",
    "Blanket":           "毯子",
    "Candle":            "蜡烛",
    "Alms Box":          "施舍盒",
    "Block of Incense":  "熏香块",
    "Censer":            "香炉",
    "Vestments":         "法衣",
    "Ball Bearings (bag of 1000)": "滚珠袋(1000粒)",
    "String (10ft)":     "细绳(10尺)",
    "Bell":              "铃铛",
    "Crowbar":           "撬棍",
    "Hammer":            "锤子",
    "Piton":             "岩钉",
    "Hooded Lantern":    "提灯",
    "Costume":           "戏服",
    "Disguise Kit":      "易容工具",
    "Chest":             "箱子",
    "Map or Scroll Case": "地图/卷轴匣",
    "Fine Clothes":      "精致服装",
    "Ink Bottle":        "墨水瓶",
    "Ink Pen":           "墨水笔",
    "Lamp":              "油灯",
    "Paper":             "纸张",
    "Perfume (vial)":    "香水小瓶",
    "Sealing Wax":       "封蜡",
    "Soap":              "肥皂",
    "Book of Lore":      "知识书籍",
    "Parchment":         "羊皮纸",
    "Little Bag of Sand": "小袋沙子",
    "Small Knife":       "小刀",
    "Prayer Book":       "祈祷书",
    "Stick of Incense":  "熏香",
    "Common Clothes":    "普通衣物",
    "Dark Common Clothes": "深色普通衣物",
    "Pouch":             "钱袋",
    "Purse":             "钱包",
    "Artisan's Tools":   "工匠工具",
    "Shovel":            "铲子",
    "Iron Pot":          "铁锅",
    "Signet Ring":       "图章戒指",
    "Scroll of Pedigree": "血统卷轴",
    "Quill":             "羽毛笔",
    "Letter from a Dead Colleague": "已故同僚来信",
    "Insignia of Rank":  "军衔徽记",
    "Trophy from Fallen Enemy": "战利纪念物",
    "Gaming Set":        "赌具",
    "Musical Instrument": "乐器",
    "Admirer's Favor":   "仰慕者信物",
    "Scroll Case":       "卷轴匣",
    "Winter Blanket":    "冬毯",
    "Herbalism Kit":     "草药工具",
    "Tools of the Con":  "骗术道具",
    "Staff":             "手杖",
    "Hunting Trap":      "捕兽夹",
    "Trophy from Hunted Animal": "猎物纪念物",
    "Traveler's Clothes": "旅行者衣物",
    "Letter of Introduction": "介绍信",
    "City Map":          "城市地图",
    "Pet Mouse":         "宠物鼠",
    "Token from Parents": "父母遗物",
}

# ── 护甲/武器熟练度 ──────────────────────────────────────────

STARTING_GEAR_PACKS = {
    "Explorer's Pack": [
        ("Backpack", 1),
        ("Bedroll", 1),
        ("Mess Kit", 1),
        ("Tinderbox", 1),
        ("Torch", 10),
        ("Rations (1 day)", 10),
        ("Waterskin", 1),
        ("Rope (50ft)", 1),
    ],
    "Priest's Pack": [
        ("Backpack", 1),
        ("Blanket", 1),
        ("Candle", 10),
        ("Tinderbox", 1),
        ("Alms Box", 1),
        ("Block of Incense", 2),
        ("Censer", 1),
        ("Vestments", 1),
        ("Rations (1 day)", 2),
        ("Waterskin", 1),
    ],
    "Burglar's Pack": [
        ("Backpack", 1),
        ("Ball Bearings (bag of 1000)", 1),
        ("String (10ft)", 1),
        ("Bell", 1),
        ("Candle", 5),
        ("Crowbar", 1),
        ("Hammer", 1),
        ("Piton", 10),
        ("Hooded Lantern", 1),
        ("Oil (flask)", 2),
        ("Rations (1 day)", 5),
        ("Tinderbox", 1),
        ("Waterskin", 1),
        ("Rope (50ft)", 1),
    ],
    "Dungeoneer's Pack": [
        ("Backpack", 1),
        ("Crowbar", 1),
        ("Hammer", 1),
        ("Piton", 10),
        ("Torch", 10),
        ("Tinderbox", 1),
        ("Rations (1 day)", 10),
        ("Waterskin", 1),
        ("Rope (50ft)", 1),
    ],
    "Entertainer's Pack": [
        ("Backpack", 1),
        ("Bedroll", 1),
        ("Costume", 2),
        ("Candle", 5),
        ("Rations (1 day)", 5),
        ("Waterskin", 1),
        ("Disguise Kit", 1),
    ],
    "Diplomat's Pack": [
        ("Chest", 1),
        ("Map or Scroll Case", 2),
        ("Fine Clothes", 1),
        ("Ink Bottle", 1),
        ("Ink Pen", 1),
        ("Lamp", 1),
        ("Oil (flask)", 2),
        ("Paper", 5),
        ("Perfume (vial)", 1),
        ("Sealing Wax", 1),
        ("Soap", 1),
    ],
    "Scholar's Pack": [
        ("Backpack", 1),
        ("Book of Lore", 1),
        ("Ink Bottle", 1),
        ("Ink Pen", 1),
        ("Parchment", 10),
        ("Little Bag of Sand", 1),
        ("Small Knife", 1),
    ],
}

CLASS_ARMOR_PROFICIENCY = {
    "Fighter":   ["light", "medium", "heavy", "shield"],
    "Paladin":   ["light", "medium", "heavy", "shield"],
    "Ranger":    ["light", "medium", "shield"],
    "Cleric":    ["light", "medium", "shield"],
    "Barbarian": ["light", "medium", "shield"],
    "Rogue":     ["light"],
    "Monk":      [],
    "Bard":      ["light"],
    "Druid":     ["light", "medium", "shield"],
    "Wizard":    [],
    "Sorcerer":  [],
    "Warlock":   ["light"],
    "Artificer": ["light", "medium", "shield"],
}

CLASS_WEAPON_PROFICIENCY = {
    "Fighter":   ["simple", "martial"],
    "Paladin":   ["simple", "martial"],
    "Ranger":    ["simple", "martial"],
    "Barbarian": ["simple", "martial"],
    "Rogue":     ["simple", "hand_crossbow", "longsword", "rapier", "shortsword"],
    "Monk":      ["simple", "shortsword"],
    "Cleric":    ["simple"],
    "Druid":     ["club", "dagger", "dart", "javelin", "mace", "quarterstaff", "scimitar", "sickle", "sling", "spear"],
    "Bard":      ["simple", "hand_crossbow", "longsword", "rapier", "shortsword"],
    "Wizard":    ["dagger", "dart", "sling", "quarterstaff", "light_crossbow"],
    "Sorcerer":  ["dagger", "dart", "sling", "quarterstaff", "light_crossbow"],
    "Warlock":   ["simple"],
    "Artificer": ["simple"],
}
