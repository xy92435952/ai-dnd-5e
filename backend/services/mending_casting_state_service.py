"""Audited Mending state restrictions, separate from learning and material supply.

The Archdruid exemption is limited to this reviewed Druid spell. It does not
grant spell learning or infer components for unreviewed spells/classes.
"""
from fastapi import HTTPException
from services.spell_component_service import field
from services.dnd_rules import _normalize_class, normalize_conditions


def ignores_mending_components(caster):
    if (_normalize_class(field(caster, 'char_class', '')) != 'Druid'
            or int(field(caster, 'level', 0) or 0) < 20):
        return False
    from services.spell_focus_service import available_focus_names
    # Reuse actual saved class/feat provenance, not merely the spell's class list.
    return bool(available_focus_names(caster, {
        'spell_id': '5e_2014:spell:mending', 'focus_classes': ['Druid']}))


def validate_mending_state(caster):
    resources = field(caster, 'class_resources', {}) or {}
    conditions = set(normalize_conditions(field(caster, 'conditions', []) or []))
    if resources.get('raging') or conditions & {'raging', 'rage'}:
        raise HTTPException(400, '狂暴中不能施法或维持施法专注，请先结束狂暴。')
    if resources.get('wild_shape_active') and not ignores_mending_components(caster):
        raise HTTPException(400, '当前野性变身不能提供修复术的施法成分；18级野兽施法仍不能提供材料，请先恢复原形。')


def interrupt_raging_long_casts(session, caster):
    """Rage ends the original holds immediately, even if Rage later ends again."""
    from services.gameplay_domain import read_gameplay_state
    from services.long_casting_service import ACTIVE, cancel_long_casting
    if not (field(caster, 'class_resources', {}) or {}).get('raging'):
        return
    for row in list(read_gameplay_state(session).adjudication.long_castings.values()):
        if row.caster_id == str(caster.id) and row.phase in ACTIVE:
            cancel_long_casting(session, caster, row.id, reason='raging')
