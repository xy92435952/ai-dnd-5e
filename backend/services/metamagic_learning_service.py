"""PHB2014 Sorcerer choices. Learning is not an executor coverage claim.

Missing legacy choices retain the former Quickened/Extended preset. New
choices are explicit; no rest or GET manufactures learned options.
"""
from copy import deepcopy
from fastapi import HTTPException
from services.dnd_rules import _normalize_class

OPTIONS = {
    'quickened': {'label': '瞬发法术', 'support': '已接入施法时间为一个动作的普通施法'},
    'extended': {'label': '延时法术', 'support': '已接入部分持续效果，仍按每个法术检查'},
    'distant': {'label': '远程法术', 'support': '已接入修复术长施法及治愈创伤；其他法术待接入'},
    'subtle': {'label': '精妙法术', 'support': '已接入修复术、成分已核的普通与准备施法，以及反制法术、护盾术、吸收元素、羽落术和地狱斥责反应；仍须材料'},
    'careful': {'label': '谨慎法术', 'support': '可记录学习；施法执行待接入'},
    'empowered': {'label': '强效法术', 'support': '可记录学习；施法执行待接入'},
    'heightened': {'label': '升阶法术', 'support': '可记录学习；施法执行待接入'},
    'twinned': {'label': '孪生法术', 'support': '已支持治愈创伤的战斗、探索和准备施法'},
}
LEGACY = ['quickened', 'extended']


def capacity(char_class, level):
    if _normalize_class(char_class) != 'Sorcerer' or level < 3:
        return 0
    return 2 + int(level >= 10) + int(level >= 17)


def known_options(char_class, level, resources=None):
    limit = capacity(char_class, level)
    if not limit:
        return []
    values = (resources or {}).get('metamagic_known', LEGACY)
    if (not isinstance(values, list) or any(type(value) is not str or value not in OPTIONS for value in values)
            or len(values) != len(set(values)) or len(values) > limit):
        raise HTTPException(409, '已学超魔记录无法验证，请核对存档；不会自动替换原选择。')
    return list(values)


def learn_options(char_class, level, requested=None, *, resources=None, old_level=0):
    """Full final selection on creation/advancement; omitted fields stay compatible.

    Older clients keep their two-option preset and may leave later slots open.
    Explicit new clients choose all slots. No 2024/Tasha replacement is inferred.
    """
    limit = capacity(char_class, level)
    previous = known_options(char_class, old_level, resources)
    if requested is None:
        return previous if old_level >= 3 else LEGACY.copy() if limit else []
    if not limit:
        raise HTTPException(400, '超魔学习需要术士3级。')
    if (len(requested) != limit or len(set(requested)) != len(requested)
            or any(option not in OPTIONS for option in requested)):
        raise HTTPException(400, f'当前等级须选择{limit}项不同的2014超魔。')
    if not set(previous).issubset(requested):
        raise HTTPException(400, '2014超魔已学选项保留，不能通过升级或补选任意替换。')
    return [*previous, *(option for option in requested if option not in previous)]


def learning_view(character):
    limit = capacity(character.char_class, character.level)
    known = known_options(character.char_class, character.level, character.class_resources)
    return {'capacity': limit, 'known': known, 'remaining': max(0, limit-len(known)),
            'legacy_preset': bool(limit and 'metamagic_known' not in (character.class_resources or {})),
            'options': deepcopy(OPTIONS)}


def require_known(character, option):
    if option not in known_options(character.char_class, character.level, getattr(character, 'class_resources', None)):
        raise HTTPException(400, '尚未学习此超魔，请检查角色的已学选项。')
