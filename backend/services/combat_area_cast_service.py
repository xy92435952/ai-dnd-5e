"""Original cast facts for the explicitly admitted Shatter area executor."""
from copy import deepcopy
import re

from fastapi import HTTPException


def is_shatter(spell):
    return (spell or {}).get('name_en') == 'Shatter'


def capture_area_cast(caster, spell, spell_level, derived=None):
    from services.cantrip_source_service import spell_derived
    from services.combat_spell_resolution_service import build_spell_resolution_context
    original = spell_derived(caster, spell, derived)
    snapshot = {'version': 1, 'spell': deepcopy(spell), 'spell_level': spell_level,
        'derived': deepcopy(original), 'spell_context': build_spell_resolution_context(original)}
    return require_area_cast(snapshot)


def require_area_cast(snapshot):
    value = snapshot if isinstance(snapshot, dict) else {}
    spell, derived, context = (value.get(key) for key in ('spell', 'derived', 'spell_context'))
    valid = (value.get('version') == 1 and isinstance(spell, dict) and is_shatter(spell)
        and type(value.get('spell_level')) is int and 2 <= value['spell_level'] <= 9
        and spell.get('level') == 2 and spell.get('save') == 'con'
        and spell.get('damage_type') == 'thunder' and spell.get('half_on_save') is True
        and all(isinstance(spell.get(key), str) and re.fullmatch(r'[1-9]\d*d[1-9]\d*(?:[+-]\d+)?', spell[key])
            for key in ('damage_dice', 'upcast_dice'))
        and isinstance(derived, dict) and isinstance(context, dict)
        and type(context.get('spell_save_dc')) is int and context['spell_save_dc'] > 0
        and context['spell_save_dc'] == derived.get('spell_save_dc'))
    if valid:
        from services.combat_spell_resolution_service import build_spell_resolution_context
        valid = context == build_spell_resolution_context(derived)
    if not valid:
        raise HTTPException(409, '原碎裂术缺少完整的施法快照，不能从当前目录或属性补齐。')
    return deepcopy(value)


def resolve_area_damage(snapshot):
    saved = require_area_cast(snapshot)
    spell = saved['spell']
    from services.dnd_rules import roll_dice
    base = roll_dice(spell['damage_dice'])
    extras = [roll_dice(spell['upcast_dice']) for _ in range(saved['spell_level'] - spell['level'])]
    amount = base['total'] + sum(row['total'] for row in extras)
    return amount, {'base_roll': base, 'extra_rolls': extras, 'total': amount,
        'damage_components': [{'damage': amount, 'damage_type': 'thunder', 'magical': True}]}
