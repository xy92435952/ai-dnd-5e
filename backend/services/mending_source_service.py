"""Resolve actual saved class/feat learning; never infer racial or pact grants.

Creation/level services own learning legality. This adapter binds an existing
grant to one cast, so losing it cannot silently select a different grant.
"""
from fastapi import HTTPException
from schemas.mending_source import MendingSource
from services.character_feat_service import magic_initiate_learning
from services.dnd_data import SPELLCASTING_ABILITY
from services.dnd_rules import _normalize_class
from services.spell_component_service import field
from services.spell_reference_service import character_spell_index

SPELL_ID = '5e_2014:spell:mending'
LABELS = {'Wizard': '法师', 'Cleric': '牧师', 'Druid': '德鲁伊', 'Sorcerer': '术士',
          'Bard': '吟游诗人', 'Warlock': '邪术师', 'Fighter': '战士', 'Rogue': '游荡者',
          'Paladin': '圣武士', 'Ranger': '游侠'}


def source_options(caster):
    index = character_spell_index(caster)
    knows = lambda names: any(index.identity_id(name) == SPELL_ID for name in names or [])
    cls = _normalize_class(field(caster, 'char_class', '') or '')
    spell_class = 'Wizard' if cls in ('Fighter', 'Rogue') else cls
    result = []
    if spell_class in SPELLCASTING_ABILITY and knows(field(caster, 'cantrips', [])):
        result.append({'id': f'class:{cls}', 'spellcasting_class': spell_class,
            'ability': SPELLCASTING_ABILITY[spell_class], 'label': f'职业学习 · {LABELS.get(cls, cls)}'})
    for entry in magic_initiate_learning(field(caster, 'feats', [])):
        origin = entry['spellcasting_class']
        if origin in SPELLCASTING_ABILITY and knows(entry['cantrips']):
            option = {'id': f'magic_initiate:{origin}', 'spellcasting_class': origin,
                'ability': SPELLCASTING_ABILITY[origin], 'label': f'魔法学徒 · {LABELS.get(origin, origin)}'}
            if option not in result:
                result.append(option)
    return result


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
    kind, _, cls = source.id.partition(':')
    return f'{"职业学习" if kind == "class" else "魔法学徒"} · {LABELS.get(cls, cls)}'
