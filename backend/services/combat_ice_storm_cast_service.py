"""Original Ice Storm cast and shared typed dice, without runtime admission.

The caller owns area membership, saves, payment and the once-only shared roll.
This service does not allocate Cutting Words between damage types or settle HP.
"""
from copy import deepcopy

from fastapi import HTTPException


DAMAGE_SCHEMA = 'ice_storm_mixed_v1'
_TYPES = ['bludgeoning', 'cold']


def is_ice_storm(spell):
    return isinstance(spell, dict) and spell.get('name_en') == 'Ice Storm'


def capture_ice_storm_cast(caster, spell, spell_level, derived=None):
    from services.cantrip_source_service import spell_derived
    from services.combat_spell_resolution_service import build_spell_resolution_context
    original = spell_derived(caster, spell, derived)
    return require_ice_storm_cast({'version': 1, 'damage_schema': DAMAGE_SCHEMA,
        'spell': deepcopy(spell), 'spell_level': spell_level, 'derived': deepcopy(original),
        'spell_context': build_spell_resolution_context(original)})


def require_ice_storm_cast(snapshot):
    from services.combat_spell_resolution_service import build_spell_resolution_context
    from services.combat_spell_damage_component_service import resolve_spell_damage_type_sequence
    saved = snapshot if isinstance(snapshot, dict) else {}
    spell, derived, context = (saved.get(key) for key in ('spell', 'derived', 'spell_context'))
    valid = (type(saved.get('version')) is int and saved['version'] == 1
        and saved.get('damage_schema') == DAMAGE_SCHEMA and is_ice_storm(spell)
        and spell.get('rules_version', '5e_2014') == '5e_2014'
        and type(saved.get('spell_level')) is int and 4 <= saved['spell_level'] <= 9
        and type(spell.get('level')) is int and spell['level'] == 4
        and spell.get('type') == 'damage' and spell.get('aoe') is True
        and type(spell.get('range')) is int and spell['range'] == 60
        and spell.get('save') == 'dex' and spell.get('half_on_save') is True
        and spell.get('damage_dice') == '2d8+4d6' and spell.get('upcast_dice') == '1d8'
        and not spell.get('damage_type')
        and resolve_spell_damage_type_sequence(None, spell) == _TYPES
        and isinstance(derived, dict) and isinstance(context, dict)
        and type(derived.get('spell_save_dc')) is int and derived['spell_save_dc'] > 0
        and type(context.get('spell_save_dc')) is int
        and context == build_spell_resolution_context(derived))
    if not valid:
        raise HTTPException(409, '原冰风暴施法快照不完整，不能从当前目录或属性补齐。')
    return deepcopy(saved)


def _valid_roll(roll, notation, count, sides):
    if not isinstance(roll, dict) or roll.get('notation') != notation:
        return False
    values = roll.get('rolls')
    return (isinstance(values, list) and len(values) == count
        and all(type(value) is int and 1 <= value <= sides for value in values)
        and type(roll.get('total')) is int and roll['total'] == sum(values)
        and type(roll.get('bonus', 0)) is int and roll.get('bonus', 0) == 0)


def _valid_original_rolls(base, extras, level):
    if not isinstance(base, dict) or not isinstance(extras, list) or len(extras) != level - 4:
        return False
    parts = base.get('parts')
    if (not isinstance(parts, list) or len(parts) != 2
            or not _valid_roll(parts[0], '2d8', 2, 8)
            or not _valid_roll(parts[1], '4d6', 4, 6)):
        return False
    return (base.get('notation') == '2d8+4d6'
        and base.get('rolls') == parts[0]['rolls'] + parts[1]['rolls']
        and type(base.get('bonus')) is int and base['bonus'] == 0
        and type(base.get('total')) is int and base['total'] == sum(part['total'] for part in parts)
        and all(_valid_roll(roll, '1d8', 1, 8) for roll in extras))


def _typed_components(spell, base, extras):
    from services.combat_spell_damage_component_service import resolve_spell_damage_components
    # The exact original sum means the legacy reconciliation helper never has
    # a deficit to allocate. In particular, this is not a CW type-order policy.
    return resolve_spell_damage_components(None, spell,
        dice_detail={'base_roll': base, 'extra_rolls': extras},
        total_damage=base['total'] + sum(roll['total'] for roll in extras))


def resolve_ice_storm_damage(snapshot, *, saved_damage=None):
    """Return one original shared roll, or validate/reuse it without new dice."""
    saved = require_ice_storm_cast(snapshot)
    if saved_damage is not None:
        shared = saved_damage if isinstance(saved_damage, dict) else {}
        detail = shared.get('dice') if isinstance(shared.get('dice'), dict) else {}
        base, extras = detail.get('base_roll'), detail.get('extra_rolls')
        valid = _valid_original_rolls(base, extras, saved['spell_level'])
        if valid:
            raw = base['total'] + sum(roll['total'] for roll in extras)
            valid = (type(shared.get('raw')) is int and shared['raw'] == raw
                and type(detail.get('total')) is int and detail['total'] == raw
                and detail.get('damage_roll_available') is True
                and detail.get('damage_components') == _typed_components(saved['spell'], base, extras))
        if not valid:
            raise HTTPException(409, '原冰风暴共享伤害骰或类型分量不完整，不能重新掷骰或补齐。')
        return raw, deepcopy(detail)
    from services.dnd_rules import roll_dice
    base = roll_dice(saved['spell']['damage_dice'])
    extras = [roll_dice(saved['spell']['upcast_dice']) for _ in range(saved['spell_level'] - 4)]
    raw = base['total'] + sum(roll['total'] for roll in extras)
    detail = {'base_roll': base, 'extra_rolls': extras, 'total': raw,
        'damage_roll_available': True, 'damage_components': _typed_components(saved['spell'], base, extras)}
    return resolve_ice_storm_damage(saved, saved_damage={'raw': raw, 'dice': detail})
