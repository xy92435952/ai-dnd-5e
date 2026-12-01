"""Resolve actual saved class, feat and explicit racial learning grants.

Creation/level services own learning legality. This adapter binds an existing
grant to one cast, so losing it cannot silently select a different grant.
"""
from fastapi import HTTPException
from schemas.mending_source import MendingSource

SPELL_ID = '5e_2014:spell:mending'
LABELS = {'Wizard': '法师', 'Cleric': '牧师', 'Druid': '德鲁伊', 'Sorcerer': '术士',
          'Bard': '吟游诗人', 'Warlock': '邪术师', 'Fighter': '战士', 'Rogue': '游荡者',
          'Paladin': '圣武士', 'Ranger': '游侠'}


def source_options(caster):
    from services.cantrip_source_service import source_options as cantrip_sources
    return cantrip_sources(caster, SPELL_ID)


def resolve_source(caster, requested=None):
    try:
        options = source_options(caster)
    except (ValueError, TypeError) as exc:
        raise HTTPException(409, '修复术学习记录无法验证，请检查角色的法术来源。') from exc
    if not options:
        raise HTTPException(400, '尚未学习修复术，请检查已知戏法。')
    choice = next((row for row in options if row['id'] == requested), None) if requested is not None else options[0]
    if choice is None:
        raise HTTPException(409, '所选修复术学习来源已失效，请重新选择；不会借用其他来源。')
    return MendingSource(**{key: value for key, value in choice.items() if key != 'label'})


def validate_source(caster, saved):
    if resolve_source(caster, saved.id) != saved:
        raise HTTPException(409, '原修复术学习来源已改变，请重新开始施法。')


def source_label(source):
    if source is None:
        return None
    from services.artificer_initiate_service import SOURCE_ID as INITIATE_SOURCE_ID
    if source.id == INITIATE_SOURCE_ID:
        return '奇械师入门（智力）'
    if source.id == 'racial:high_elf':
        return '种族学习 · 高等精灵（智力）'
    if source.id.startswith('pact:tome:'):
        return '契约恩赐 · 书契（魅力）'
    if source.id.startswith('magical_secrets:'):
        return '魔法奥秘 · 吟游诗人（魅力）'
    kind, _, cls = source.id.partition(':')
    return f'{"职业学习" if kind == "class" else "魔法学徒"} · {LABELS.get(cls, cls)}'
