"""Original Blight cast and creature facts, independent of payment/continuation.

The caller captures the creature facts once when the effect is formed. Saved
facts and dice belong to that effect; later forms/catalog changes never repair
or replace them. This module does not write HP, resources, or receipts.
"""
from copy import deepcopy
import re

from fastapi import HTTPException


_TYPE_FIELDS = ('creature_type', 'creatureType', 'monster_type', 'monsterType', 'type', 'race')
_SAVED_BEAST_FORMS = frozenset({'Wolf', 'Black Bear', 'Bear', 'Dire Wolf'})


def is_blight(spell):
    return (isinstance(spell, dict) and spell.get('name_en') == 'Blight'
        and spell.get('rules_version', '5e_2014') == '5e_2014')


def capture_blight_cast(caster, spell, spell_level, derived=None):
    from services.cantrip_source_service import spell_derived
    from services.combat_spell_resolution_service import build_spell_resolution_context
    original = spell_derived(caster, spell, derived)
    return require_blight_cast({'version': 1, 'spell': deepcopy(spell),
        'spell_level': spell_level, 'derived': deepcopy(original),
        'spell_context': build_spell_resolution_context(original)})


def require_blight_cast(snapshot):
    from services.combat_spell_resolution_service import build_spell_resolution_context
    value = snapshot if isinstance(snapshot, dict) else {}
    spell, derived, context = (value.get(key) for key in ('spell', 'derived', 'spell_context'))
    valid = (type(value.get('version')) is int and value['version'] == 1 and is_blight(spell)
        and type(value.get('spell_level')) is int and 4 <= value['spell_level'] <= 9
        and type(spell.get('level')) is int and spell['level'] == 4
        and spell.get('type') == 'damage' and not spell.get('aoe')
        and spell.get('save') == 'con' and spell.get('half_on_save') is True
        and spell.get('damage_type') == 'necrotic'
        and spell.get('damage_dice') == '8d8' and spell.get('upcast_dice') == '1d8'
        and type(spell.get('range')) is int and spell['range'] > 0
        and isinstance(derived, dict) and isinstance(context, dict)
        and type(derived.get('spell_save_dc')) is int and derived['spell_save_dc'] > 0
        and context == build_spell_resolution_context(derived))
    if not valid:
        raise HTTPException(409, '原枯萎施法快照不完整，不能从当前目录或属性补齐。')
    return deepcopy(value)


def _field(actor, key, default=None):
    return actor.get(key, default) if isinstance(actor, dict) else getattr(actor, key, default)


def _creature_type(value):
    """Read an explicit stat-block category; never infer from a creature name."""
    text = value.strip().casefold()
    text = re.sub(r'^(?:tiny|small|medium|large|huge|gargantuan)\s+', '', text)
    text = re.sub(r'^(?:超巨型|巨型|大型|中型|小型|微型)\s*', '', text)
    for kind, aliases in {
        'undead': ('undead', '亡灵', '不死', '不死生物'),
        'construct': ('construct', '构装', '构装体'),
        'plant': ('plant', '植物', '植物生物'),
        'beast': ('beast', '野兽', '兽类'),
    }.items():
        if any(text == alias or re.match(re.escape(alias) + r'[\s,(/（]', text) for alias in aliases):
            return kind
    return 'other'


def _type_from_source(source):
    if not isinstance(source, dict) or set(source) != {'field', 'value'}:
        return None
    field, value = source['field'], source['value']
    if field == 'wild_shape_active':
        return 'beast' if isinstance(value, str) and value in _SAVED_BEAST_FORMS else None
    if field == 'unknown':
        return 'other' if value is None else None
    if field not in _TYPE_FIELDS or not isinstance(value, str) or not value.strip():
        return None
    return _creature_type(value)


def capture_blight_target(target, *, target_id):
    from services.wild_shape_service import active_form
    if (target is None or not isinstance(target_id, str) or not target_id
            or str(_field(target, 'id', '')) != target_id):
        raise HTTPException(409, '枯萎的原生物目标身份不完整。')
    source = {'field': 'unknown', 'value': None}
    if active_form(target):
        source = {'field': 'wild_shape_active',
            'value': (_field(target, 'class_resources', {}) or {}).get('wild_shape_active')}
    else:
        for key in _TYPE_FIELDS:
            value = _field(target, key)
            if value:
                source = {'field': key, 'value': value}
                break
    kind = _type_from_source(source)
    branch = 'unaffected' if kind in {'undead', 'construct'} else 'plant' if kind == 'plant' else 'normal'
    return require_blight_target({'version': 1, 'target_id': target_id,
        'type_source': source, 'creature_type': kind, 'branch': branch,
        'save_disadvantage': branch == 'plant'}, target_id=target_id)


def require_blight_target(facts, *, target_id=None):
    value = facts if isinstance(facts, dict) else {}
    kind = _type_from_source(value.get('type_source'))
    branch = 'unaffected' if kind in {'undead', 'construct'} else 'plant' if kind == 'plant' else 'normal'
    valid = (type(value.get('version')) is int and value['version'] == 1
        and isinstance(value.get('target_id'), str) and bool(value['target_id'])
        and (target_id is None or value['target_id'] == target_id)
        and kind is not None and value.get('creature_type') == kind and value.get('branch') == branch
        and type(value.get('save_disadvantage')) is bool
        and value['save_disadvantage'] == (branch == 'plant'))
    if not valid:
        raise HTTPException(409, '原枯萎目标类别事实不完整，不能从当前形态补齐。')
    return deepcopy(value)


def blight_save_options(target_facts):
    facts = require_blight_target(target_facts)
    return {'requires_save': facts['branch'] != 'unaffected',
        'disadvantage': facts['save_disadvantage']}


def resolve_blight_damage(cast_snapshot, target_facts):
    """Return pre-save damage; only the ordinary branch performs a damage roll."""
    saved, facts = require_blight_cast(cast_snapshot), require_blight_target(target_facts)
    if facts['branch'] == 'unaffected':
        return 0, {'total': 0, 'damage_components': [], 'no_effect': True,
            'damage_roll_available': False}
    if facts['branch'] == 'plant':
        amount = (8 + saved['spell_level'] - 4) * 8
        dice = {'maximum_damage': amount, 'fixed_damage': True, 'damage_roll_available': False}
    else:
        from services.dnd_rules import roll_dice
        base = roll_dice(saved['spell']['damage_dice'])
        extra = [roll_dice(saved['spell']['upcast_dice']) for _ in range(saved['spell_level'] - 4)]
        amount = base['total'] + sum(row['total'] for row in extra)
        dice = {'base_roll': base, 'extra_rolls': extra, 'damage_roll_available': True}
    return amount, {**dice, 'total': amount,
        'damage_components': [{'damage': amount, 'damage_type': 'necrotic', 'magical': True}]}
