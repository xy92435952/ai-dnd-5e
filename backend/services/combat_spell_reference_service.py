"""Resolve saved execution identities without rewriting command or hold names.

Fresh declarations pin their reviewed identity. Legacy commands may only use
frozen global aliases or their own spell snapshot, never a mutable character's
current binding. This is a rename bridge, not an implementation/version upgrade.
"""
from fastapi import HTTPException

from services.spell_identity_service import identity_for_catalog_spell, identity_for_id
from services.spell_reference_service import SpellReferenceIndex, reference_identity

EXECUTION_IDENTITY = 'spell_identity'


def execution_identity_fields(name, spell=None):
    identity = (identity_for_catalog_spell(name, spell) if spell is not None
                else identity_for_id(SpellReferenceIndex().identity_id(name)))
    if not identity:
        return {}
    return {EXECUTION_IDENTITY: {'version': 1, 'spell_id': identity['spell_id']}}


def saved_spell_name(saved, *, snapshot=None):
    """Return the current executable name; leave every saved field untouched."""
    name = str(saved.get('spell_name') or '')
    pin = saved.get(EXECUTION_IDENTITY)
    original = reference_identity(name)
    frozen = identity_for_catalog_spell(name, snapshot) if snapshot else None
    if snapshot and snapshot.get('rules_version', '5e_2014') != '5e_2014' and (pin or original):
        raise HTTPException(409, '待处理法术的规则版本与已保存身份冲突，请核实存档。')
    if pin is not None:
        if (not isinstance(pin, dict) or pin.get('version') != 1
                or not identity_for_id(pin.get('spell_id'))):
            raise HTTPException(409, '待处理法术的身份记录无法读取，请核实存档。')
        identity = pin['spell_id']
    else:
        identity = (frozen or original or {}).get('spell_id')
    if any(item and identity and item['spell_id'] != identity for item in (original, frozen)):
        raise HTTPException(409, '待处理法术名称与原身份不一致，请核实存档。')
    try:
        index = SpellReferenceIndex()
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if identity:
        current = index.names_by_id.get(identity)
        if name in index.catalog and index.identity_id(name) != identity:
            raise HTTPException(409, '目录复用了待处理法术的旧名，请核实身份迁移。')
        if not current and pin:
            raise HTTPException(409, '原法术定义暂不可用，待处理记录已保留，请核实目录。')
        # An unpinned legacy name may belong to a service-specific definition;
        # retain it for that caller's normal missing-definition validation.
        return current or name
    return name
