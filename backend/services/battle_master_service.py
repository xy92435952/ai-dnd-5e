"""2014 Battle Master identity, Student of War and initiative recovery."""
ARTISAN_TOOLS = {
    'smith': ("Smith's tools", '铁匠工具'),
    'alchemist': ("Alchemist's supplies", '炼金工具'),
    'brewer': ("Brewer's supplies", '酿酒工具'),
    'calligrapher': ("Calligrapher's supplies", '书法工具'),
    'carpenter': ("Carpenter's tools", '木匠工具'),
    'cartographer': ("Cartographer's tools", '绘图工具'),
    'cobbler': ("Cobbler's tools", '鞋匠工具'),
    'cook': ("Cook's utensils", '厨具'),
    'glassblower': ("Glassblower's tools", '玻璃匠工具'),
    'jeweler': ("Jeweler's tools", '珠宝匠工具'),
    'leatherworker': ("Leatherworker's tools", '皮匠工具'),
    'mason': ("Mason's tools", '石匠工具'),
    'painter': ("Painter's supplies", '画家工具'),
    'potter': ("Potter's tools", '陶匠工具'),
    'tinker': ("Tinker's tools", '修补工具'),
    'weaver': ("Weaver's tools", '织布工具'),
    'woodcarver': ("Woodcarver's tools", '木雕工具'),
}


def _read(actor, key, default=None):
    return actor.get(key, default) if isinstance(actor, dict) else getattr(actor, key, default)


def battle_master_level(actor):
    from services.dnd_character_rules import _normalize_class
    subclass = str(_read(actor, 'subclass', '') or '').strip().lower()
    if _normalize_class(_read(actor, 'char_class', '')) != 'Fighter' or subclass not in {'battle master', '战争大师', '战斗大师'}:
        return 0
    level = int(_read(actor, 'level', 0) or 0)
    return level if level >= 3 else 0


def effective_tool_proficiencies(actor):
    tools = list(_read(actor, 'tool_proficiencies', []) or [])
    if battle_master_level(actor):
        choices = (_read(actor, 'class_resources', {}) or {}).get('feature_choices', {})
        tool = ARTISAN_TOOLS.get(choices.get('student_of_war_tool', 'smith'))
        if tool and not any(normalize_artisan_tool(item) == normalize_artisan_tool(tool[0]) for item in tools):
            tools.append(tool[1])
    from services.artificer_initiate_service import learned
    chosen = learned(actor).get('tool')
    if chosen and not any(normalize_artisan_tool(item) == chosen for item in tools):
        tools.append(ARTISAN_TOOLS[chosen][0])
    return tools


def normalize_artisan_tool(value):
    text = str(value or '').strip().lower().replace('’', "'")
    for key, names in ARTISAN_TOOLS.items():
        if text in {key, *(name.lower() for name in names)}:
            return key
    return text


def recover_relentless_at_initiative(actor):
    """Only a new initiative roll can recover one die; never a turn/snapshot."""
    if battle_master_level(actor) < 15:
        return None
    resources = dict(_read(actor, 'class_resources', {}) or {})
    # A missing legacy counter means the normal unspent pool, not zero.
    if resources.get('superiority_dice_remaining', 6) != 0:
        return None
    resources['superiority_dice_remaining'] = 1
    if isinstance(actor, dict):
        actor['class_resources'] = resources
    else:
        actor.class_resources = resources
        if hasattr(actor, '_sa_instance_state'):
            from sqlalchemy.orm.attributes import flag_modified
            flag_modified(actor, 'class_resources')
    return {'feature': 'relentless', 'superiority_dice_remaining': 1, 'recovered': 1}


def maneuver_capacity(level):
    from services.dnd_data import BATTLE_MASTER_MANEUVERS_KNOWN_BY_LEVEL
    return max((count for threshold, count in BATTLE_MASTER_MANEUVERS_KNOWN_BY_LEVEL.items() if level >= threshold), default=0)


def default_maneuvers(level):
    from services.dnd_data import BATTLE_MASTER_MANEUVERS
    return list(BATTLE_MASTER_MANEUVERS)[:maneuver_capacity(level)]


def known_maneuvers(actor):
    from services.dnd_data import BATTLE_MASTER_MANEUVERS
    level = battle_master_level(actor)
    resources = _read(actor, 'class_resources', {}) or {}
    values = resources.get('maneuvers_known', resources.get('maneuvers', default_maneuvers(level)))
    return list(dict.fromkeys(item for item in values or [] if item in BATTLE_MASTER_MANEUVERS))[:maneuver_capacity(level)]


def initial_maneuvers(cls, subclass, level, requested=None):
    from services.dnd_data import BATTLE_MASTER_MANEUVERS
    capacity = maneuver_capacity(battle_master_level({'char_class': cls, 'subclass': subclass, 'level': level}))
    if not capacity:
        if requested:
            raise ValueError('只有3级及以上战斗大师可以选择战技。')
        return []
    selected = default_maneuvers(level) if requested is None else list(requested)
    if len(selected) != len(set(selected)) or any(item not in BATTLE_MASTER_MANEUVERS for item in selected):
        raise ValueError('请选择不重复的2014版战斗大师战技。')
    if len(selected) != capacity:
        raise ValueError(f'{level}级战斗大师须选择{capacity}项战技。')
    return selected
