"""Original Toll the Dead cast, actual HP pool, and damage dice.

Capture the cast before payment (at declaration for Ready) and the target once
when its first save is formed. Restoring either record never reads live stats.
Payment, save decisions, damage application, and public projection are callers'
responsibility; the HP record is private and is not copied into damage detail.
"""
from copy import deepcopy

from fastapi import HTTPException


_SAVED_FORMS = frozenset({'Wolf', 'Black Bear', 'Bear', 'Dire Wolf'})


def _field(actor, key, default=None):
    return actor.get(key, default) if isinstance(actor, dict) else getattr(actor, key, default)


def _integer(value, minimum=0):
    return type(value) is int and value >= minimum


def is_toll(spell):
    return (isinstance(spell, dict) and spell.get('name_en') == 'Toll the Dead'
        and spell.get('rules_version', '5e_2014') == '5e_2014')


def capture_toll_cast(caster, spell, spell_level=0, derived=None):
    from services.cantrip_source_service import spell_derived
    from services.cantrip_scaling_service import spell_damage_level
    from services.combat_spell_resolution_service import build_spell_resolution_context
    level = (caster.get('spellcaster_level', caster.get('level')) if isinstance(caster, dict)
        else getattr(caster, 'level', None))
    if not _integer(level, 1) or not is_toll(spell):
        raise HTTPException(409, '亡者丧钟的原施法者等级或法术身份不完整。')
    original = spell_derived(caster, spell, derived)
    return require_toll_cast({'version': 1, 'caster_id': _field(caster, 'id'),
        'spell_level': spell_level, 'character_level': spell_damage_level(caster),
        'spell': deepcopy(spell), 'derived': deepcopy(original),
        'spell_context': build_spell_resolution_context(original)})


def require_toll_cast(snapshot):
    from services.combat_spell_resolution_service import build_spell_resolution_context
    value = snapshot if isinstance(snapshot, dict) else {}
    spell, derived, context = (value.get(key) for key in ('spell', 'derived', 'spell_context'))
    valid = (type(value.get('version')) is int and value['version'] == 1
        and isinstance(value.get('caster_id'), str) and bool(value['caster_id'])
        and _integer(value.get('character_level'), 1)
        and type(value.get('spell_level')) is int and value['spell_level'] == 0
        and is_toll(spell) and type(spell.get('level')) is int and spell['level'] == 0
        and spell.get('type') == 'damage' and not spell.get('aoe') and not spell.get('attack')
        and spell.get('save') == 'wis' and spell.get('half_on_save', False) is False
        and spell.get('damage_type') == 'necrotic' and spell.get('damage_dice') == '1d8'
        and type(spell.get('range')) is int and spell['range'] == 12
        and isinstance(derived, dict) and isinstance(context, dict)
        and _integer(derived.get('spell_save_dc'), 1)
        and isinstance(derived.get('ability_modifiers', {}), dict))
    if valid:
        valid = (context == build_spell_resolution_context(derived)
            and type(context.get('spell_save_dc')) is int
            and type(context.get('spell_mod')) is int)
    if not valid:
        raise HTTPException(409, '亡者丧钟的原施法快照不完整，不能从当前目录或属性补齐。')
    return deepcopy(value)


def capture_toll_target(target, *, target_id):
    from services.dnd_character_rules import get_effective_hp_max, has_exhaustion_effect
    from services.wild_shape_service import active_form
    if (target is None or not isinstance(target_id, str) or not target_id
            or _field(target, 'id') != target_id):
        raise HTTPException(409, '亡者丧钟的原生物目标身份不完整。')
    resources = _field(target, 'class_resources', {}) or {}
    derived = _field(target, 'derived', {}) or {}
    if not isinstance(resources, dict) or not isinstance(derived, dict):
        raise HTTPException(409, '亡者丧钟的目标生命池资料不完整。')
    form_name = resources.get('wild_shape_active')
    if form_name:
        if not isinstance(form_name, str) or form_name not in _SAVED_FORMS:
            raise HTTPException(409, '亡者丧钟的目标野形生命池未知。')
        form = active_form(target)
        base = form.get('hp') if isinstance(form, dict) else None
        current = resources.get('wild_shape_hp')
        source = {'kind': 'wild_shape', 'form': form_name}
    else:
        # These are the stored maximums, not get_effective_hp_base's fallback
        # inferred from current HP, Constitution, or a default value.
        maximum_field = 'derived.hp_max' if 'hp_max' in derived else 'hp_max'
        base = derived.get('hp_max') if 'hp_max' in derived else _field(target, 'hp_max')
        current = _field(target, 'hp_current')
        source = {'kind': 'ordinary', 'maximum_field': maximum_field}
    if not _integer(base, 1) or not _integer(current):
        raise HTTPException(409, '亡者丧钟的目标当前或最大生命值缺失，不能推测。')
    maximum = get_effective_hp_max(target, base)
    return require_toll_target({'version': 1, 'target_id': target_id,
        'hp_source': source, 'hp_current': current, 'base_hp_max': base, 'hp_max': maximum,
        'hp_max_halved': has_exhaustion_effect(target, 'hp_max_halved'),
        'missing_hp': current < maximum}, target_id=target_id)


def require_toll_target(facts, *, target_id=None):
    value = facts if isinstance(facts, dict) else {}
    source = value.get('hp_source')
    source_valid = isinstance(source, dict) and (
        (set(source) == {'kind', 'maximum_field'} and source.get('kind') == 'ordinary'
            and source.get('maximum_field') in ('derived.hp_max', 'hp_max'))
        or (set(source) == {'kind', 'form'} and source.get('kind') == 'wild_shape'
            and isinstance(source.get('form'), str) and source['form'] in _SAVED_FORMS))
    valid = (type(value.get('version')) is int and value['version'] == 1
        and isinstance(value.get('target_id'), str) and bool(value['target_id'])
        and (target_id is None or value['target_id'] == target_id) and source_valid
        and _integer(value.get('hp_current')) and _integer(value.get('base_hp_max'), 1)
        and _integer(value.get('hp_max'), 1) and type(value.get('hp_max_halved')) is bool
        and type(value.get('missing_hp')) is bool)
    if valid:
        expected_max = max(1, value['base_hp_max'] // 2) if value['hp_max_halved'] else value['base_hp_max']
        valid = (value['hp_max'] == expected_max
            and value['missing_hp'] == (value['hp_current'] < value['hp_max']))
    if not valid:
        raise HTTPException(409, '亡者丧钟的原目标生命池事实不完整，不能用当前生命值补齐。')
    return deepcopy(value)


def _require_damage(saved, *, notation, count, faces, level):
    value = saved if isinstance(saved, dict) else {}
    raw, dice = value.get('raw'), value.get('dice')
    base = dice.get('base_roll') if isinstance(dice, dict) else None
    rolls = base.get('rolls') if isinstance(base, dict) else None
    components = dice.get('damage_components') if isinstance(dice, dict) else None
    valid = (_integer(raw) and isinstance(dice, dict) and isinstance(base, dict)
        and base.get('notation') == notation and isinstance(rolls, list) and len(rolls) == count
        and all(_integer(roll, 1) and roll <= faces for roll in rolls)
        and type(base.get('bonus')) is int and base['bonus'] == 0
        and type(base.get('total')) is int and base['total'] == sum(rolls) == raw
        and type(dice.get('total')) is int and dice['total'] == raw
        and dice.get('extra_rolls') == [] and dice.get('damage_roll_available') is True
        and type(dice.get('character_level')) is int and dice['character_level'] == level
        and isinstance(components, list) and len(components) == 1
        and isinstance(components[0], dict) and type(components[0].get('damage')) is int
        and components[0] == {'damage': raw, 'damage_type': 'necrotic', 'magical': True}
        and components[0].get('magical') is True)
    if not valid:
        raise HTTPException(409, '亡者丧钟的原伤害骰记录不完整，不能重新掷骰。')
    # Return only the supported public dice fields, never arbitrary nested HP
    # facts that might have been attached to a private saved checkpoint.
    return raw, {'base_roll': deepcopy(base), 'extra_rolls': [], 'total': raw,
        'character_level': level, 'damage_roll_available': True,
        'damage_components': deepcopy(components)}


def resolve_toll_damage(cast_snapshot, target_facts, *, saved_damage=None):
    """Pre-save typed damage, or a checked copy of the originally saved roll."""
    saved = require_toll_cast(cast_snapshot)
    facts = require_toll_target(target_facts)
    level = saved['character_level']
    count = 1 + sum(level >= threshold for threshold in (5, 11, 17))
    faces = 12 if facts['missing_hp'] else 8
    notation = f'{count}d{faces}'
    if saved_damage is None:
        from services.dnd_rules import roll_dice
        base = roll_dice(notation)
        raw = base['total']
        saved_damage = {'raw': raw, 'dice': {'base_roll': base, 'extra_rolls': [],
            'total': raw, 'character_level': level, 'damage_roll_available': True,
            'damage_components': [{'damage': raw, 'damage_type': 'necrotic', 'magical': True}]}}
    return _require_damage(saved_damage, notation=notation, count=count, faces=faces, level=level)
