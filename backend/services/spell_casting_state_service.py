"""Restrictions shared by fresh spells, including component-free casts."""
from fastapi import HTTPException

from services.armor_proficiency_service import armor_casting_block_reason, validate_armor_casting
from services.spell_component_service import field


def is_raging(caster):
    from services.dnd_rules import normalize_conditions
    conditions = set(normalize_conditions(field(caster, 'conditions', []) or []))
    return bool((field(caster, 'class_resources', {}) or {}).get('raging') or conditions & {'raging', 'rage'})


def spell_casting_block_reason(caster):
    if reason := armor_casting_block_reason(caster):
        return reason
    if is_raging(caster):
        return '狂暴中不能施法或维持施法专注，请先结束狂暴。'
    return None


def validate_spell_casting_state(caster):
    # Preserve the existing malformed-equipment recovery contract (409).
    validate_armor_casting(caster)
    if is_raging(caster):
        raise HTTPException(400, '狂暴中不能施法或维持施法专注，请先结束狂暴。')
