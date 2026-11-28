"""Original cast facts for the explicitly admitted area spells."""
from copy import deepcopy
import re

from fastapi import HTTPException


def is_shatter(spell):
    return isinstance(spell, dict) and spell.get('name_en') == 'Shatter'


def is_burning_hands(spell):
    return isinstance(spell, dict) and spell.get('name_en') == 'Burning Hands'


def is_thunderwave(spell):
    return isinstance(spell, dict) and spell.get('name_en') == 'Thunderwave'


def is_lightning_bolt(spell):
    return isinstance(spell, dict) and spell.get('name_en') == 'Lightning Bolt'


def is_fireball(spell):
    return isinstance(spell, dict) and spell.get('name_en') == 'Fireball'


def is_supported_area_spell(spell):
    from services.combat_confusion_cast_service import is_confusion
    from services.combat_color_spray_service import is_color_spray
    from services.combat_slow_cast_service import is_slow
    if is_confusion(spell) or is_slow(spell) or is_color_spray(spell):
        return True
    if is_fireball(spell):
        from services.combat_fireball_target_service import FIREBALL_SPREAD_RULE, FIREBALL_SPREAD_LIMITS
        return FIREBALL_SPREAD_RULE in FIREBALL_SPREAD_LIMITS
    from services.combat_ice_storm_cast_service import is_ice_storm
    from services.combat_ice_storm_rules import ice_storm_area_enabled
    return (is_shatter(spell) or is_burning_hands(spell) or is_thunderwave(spell) or is_lightning_bolt(spell)
        or is_ice_storm(spell) and ice_storm_area_enabled())


def supports_ready_area_spell(spell):
    from services.combat_core_spell_service import is_sleep
    return is_supported_area_spell(spell) or is_sleep(spell)


def capture_area_cast(caster, spell, spell_level, derived=None):
    from services.combat_ice_storm_cast_service import is_ice_storm, capture_ice_storm_cast
    if is_ice_storm(spell):
        return capture_ice_storm_cast(caster, spell, spell_level, derived)
    from services.cantrip_source_service import spell_derived
    from services.combat_spell_resolution_service import build_spell_resolution_context
    original = spell_derived(caster, spell, derived)
    snapshot = {'version': 1, 'spell': deepcopy(spell), 'spell_level': spell_level,
        'derived': deepcopy(original), 'spell_context': build_spell_resolution_context(original)}
    return require_area_cast(snapshot)


def require_area_cast(snapshot):
    value = snapshot if isinstance(snapshot, dict) else {}
    spell, derived, context = (value.get(key) for key in ('spell', 'derived', 'spell_context'))
    from services.combat_ice_storm_cast_service import is_ice_storm, require_ice_storm_cast
    if is_ice_storm(spell) or 'damage_schema' in value:
        return require_ice_storm_cast(snapshot)
    from services.combat_core_spell_service import is_sleep
    if is_sleep(spell):
        from services.combat_spell_resolution_service import build_spell_resolution_context
        if (value.get('version') != 1 or type(value.get('spell_level')) is not int
                or not 1 <= value['spell_level'] <= 9 or spell.get('level') != 1
                or spell.get('aoe') is not True or spell.get('hp_pool_dice') != '5d8'
                or spell.get('concentration') is not False or spell.get('duration_rounds') != 10
                or not isinstance(derived, dict) or context != build_spell_resolution_context(derived)):
            raise HTTPException(409, '原准备睡眠术缺少完整的原施法快照，请刷新。')
        return deepcopy(value)
    from services.combat_color_spray_service import is_color_spray
    if is_color_spray(spell):
        from services.combat_spell_resolution_service import build_spell_resolution_context
        if (value.get('version') != 1 or type(value.get('spell_level')) is not int
                or not 1 <= value['spell_level'] <= 9 or spell.get('level') != 1
                or spell.get('aoe') is not True or spell.get('hp_pool_dice') != '6d10'
                or spell.get('concentration') is not False or spell.get('duration_rounds') != 1
                or spell.get('condition') != 'blinded' or spell.get('save') is not None
                or spell.get('type') != 'control' or spell.get('template') != 'cone' or spell.get('range') != 0
                or not isinstance(derived, dict) or context != build_spell_resolution_context(derived)):
            raise HTTPException(409, '原七彩喷射缺少完整的原施法快照。')
        return deepcopy(value)
    from services.combat_confusion_cast_service import CONFUSION_DURATION_ROUNDS, CONFUSION_LEVEL, is_confusion
    from services.combat_slow_cast_service import is_slow, SLOW_LEVEL, SLOW_DURATION_ROUNDS
    if is_confusion(spell) or is_slow(spell):
        from services.combat_spell_resolution_service import build_spell_resolution_context
        base, duration, condition = ((SLOW_LEVEL, SLOW_DURATION_ROUNDS, 'slowed') if is_slow(spell)
            else (CONFUSION_LEVEL, CONFUSION_DURATION_ROUNDS, 'confused'))
        if (value.get('version') != 1 or type(value.get('spell_level')) is not int
                or not base <= value['spell_level'] <= 9 or spell.get('level') != base
                or spell.get('duration_rounds') != duration
                or spell.get('type') != 'control' or spell.get('save') != 'wis'
                or spell.get('condition') != condition or spell.get('concentration') is not True
                or spell.get('aoe') is not True or not isinstance(derived, dict)
                or not isinstance(context, dict) or type(context.get('spell_save_dc')) is not int
                or context['spell_save_dc'] <= 0 or context['spell_save_dc'] != derived.get('spell_save_dc')
                or context != build_spell_resolution_context(derived)):
            raise HTTPException(409, f"{spell.get('name', '区域控制法术')}缺少完整的原施法快照，请刷新。")
        return deepcopy(value)
    base_level, save, damage_type = ((3, 'dex', 'fire') if is_fireball(spell)
        else (1, 'dex', 'fire') if is_burning_hands(spell)
        else (1, 'con', 'thunder') if is_thunderwave(spell)
        else (3, 'dex', 'lightning') if is_lightning_bolt(spell) else (2, 'con', 'thunder'))
    valid = (value.get('version') == 1 and isinstance(spell, dict)
        and (is_supported_area_spell(spell) or is_lightning_bolt(spell) or is_fireball(spell))
        and type(value.get('spell_level')) is int and base_level <= value['spell_level'] <= 9
        and spell.get('level') == base_level and spell.get('save') == save
        and spell.get('damage_type') == damage_type and spell.get('half_on_save') is True
        and all(isinstance(spell.get(key), str) and re.fullmatch(r'[1-9]\d*d[1-9]\d*(?:[+-]\d+)?', spell[key])
            for key in ('damage_dice', 'upcast_dice'))
        and isinstance(derived, dict) and isinstance(context, dict)
        and type(context.get('spell_save_dc')) is int and context['spell_save_dc'] > 0
        and context['spell_save_dc'] == derived.get('spell_save_dc'))
    if valid and is_lightning_bolt(spell):
        valid = spell.get('damage_dice') == '8d6' and spell.get('upcast_dice') == '1d6'
    if valid:
        from services.combat_spell_resolution_service import build_spell_resolution_context
        valid = context == build_spell_resolution_context(derived)
    if not valid:
        raise HTTPException(409, '原区域法术缺少完整的施法快照，不能从当前目录或属性补齐。')
    return deepcopy(value)


def resolve_area_damage(snapshot):
    saved = require_area_cast(snapshot)
    spell = saved['spell']
    from services.combat_ice_storm_cast_service import is_ice_storm, resolve_ice_storm_damage
    if is_ice_storm(spell):
        return resolve_ice_storm_damage(saved)
    from services.dnd_rules import roll_dice
    base = roll_dice(spell['damage_dice'])
    extras = [roll_dice(spell['upcast_dice']) for _ in range(saved['spell_level'] - spell['level'])]
    amount = base['total'] + sum(row['total'] for row in extras)
    return amount, {'base_roll': base, 'extra_rolls': extras, 'total': amount,
        'damage_components': [{'damage': amount, 'damage_type': spell['damage_type'], 'magical': True}]}
