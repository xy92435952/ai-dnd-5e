"""Read saved effect identity without requiring an executable definition.

Ending a paid effect must still work when its definition is unavailable. Pins
and frozen aliases identify the original spell, never a character's new choices.
Opaque maneuver/cast IDs must not be passed through this spell-only service.
"""
from fastapi import HTTPException

from services.spell_identity_service import identity_for_catalog_spell, identity_for_id
from services.spell_reference_service import reference_identity


def _name(metadata):
    return str(metadata.get('spell_name') or '').strip()


def effect_identity(metadata):
    from services.spell_service import SPELL_REGISTRY
    name = _name(metadata)
    frozen = reference_identity(name)
    definition = SPELL_REGISTRY.get(name)
    current = identity_for_catalog_spell(name, definition) if definition else None
    pin = metadata.get('spell_identity')
    if pin is not None:
        if not isinstance(pin, dict) or pin.get('version') != 1 or not identity_for_id(pin.get('spell_id')):
            raise HTTPException(409, '持续法术的身份记录无法读取，请核实存档。')
        identity = identity_for_id(pin['spell_id'])
    else:
        identity = frozen or current
    if identity and (metadata.get('rules_version', '5e_2014') != '5e_2014'
            or definition and definition.get('rules_version', '5e_2014') != '5e_2014'):
        raise HTTPException(409, '持续法术的规则版本与原身份不一致，请核实存档。')
    if identity and any(candidate and candidate['spell_id'] != identity['spell_id'] for candidate in (frozen, current)):
        raise HTTPException(409, '持续法术名称与原身份不一致，请核实存档。')
    return identity


def effect_identity_fields(name, *, spell=None, pin=None):
    snapshot = identity_for_catalog_spell(name, spell) if spell else None
    if pin is None and snapshot:
        pin = {'version': 1, 'spell_id': snapshot['spell_id']}
    metadata = {'spell_name': name, **({'spell_identity': pin} if pin is not None else {})}
    if spell:
        metadata['rules_version'] = spell.get('rules_version', '5e_2014')
    identity = effect_identity(metadata)
    return {'spell_identity': {'version': 1, 'spell_id': identity['spell_id']}} if identity else {}


def effect_spell_name(metadata):
    identity = effect_identity(metadata)
    if identity:
        return identity['canonical_name']
    # Preserve the existing display convention for spells outside the audited
    # identity manifest. This does not assign them an ID or a reviewed source.
    from services.spell_service import SPELL_REGISTRY
    name = _name(metadata)
    for local, definition in SPELL_REGISTRY.items():
        if name.casefold() in {local.casefold(), str(definition.get('name_en', '')).casefold()}:
            return definition.get('name_en', local)
    return name


def effect_spell_key(metadata):
    identity = effect_identity(metadata)
    return ('id', identity['spell_id']) if identity else ('name', effect_spell_name(metadata).casefold())


def same_effect_spell(left, right):
    first, second = effect_identity(left), effect_identity(right)
    if first and second:
        return first['spell_id'] == second['spell_id']
    # An opaque old label may only match itself when no durable identity exists.
    return bool(_name(left) and _name(left).casefold() == _name(right).casefold())


def concentration_metadata(entity, spell_name=None):
    read = entity.get if isinstance(entity, dict) else lambda key: getattr(entity, key, None)
    name = read('concentration') if spell_name is None else spell_name
    record = (read('class_resources') or {}).get('_concentration_instance') or {}
    # Explicit cleanup of the most recently ended cast retains its frozen pin.
    # A new cast replaces the tombstone; unrelated labels never borrow the pin.
    ended = record.get('ended_spell') or {}
    if (spell_name is not None and read('concentration') is None
            and record.get('spell_name') is None and ended.get('spell_name') == name):
        return {'spell_name': name, **({'spell_identity': ended['spell_identity']}
            if 'spell_identity' in ended else {})}
    return {'spell_name': name, **({'spell_identity': record['spell_identity']}
        if record.get('spell_name') == name and 'spell_identity' in record else {})}
