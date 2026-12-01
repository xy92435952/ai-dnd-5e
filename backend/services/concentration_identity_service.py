"""Server-owned identities distinguish a saved concentration check from a later cast."""
from uuid import uuid4

from sqlalchemy.orm.attributes import flag_modified
from services.spell_effect_identity_service import effect_identity_fields

INSTANCE_KEY = '_concentration_instance'
CHECK_KEY = '_concentration_instance_id'


def _field(entity, key):
    return entity.get(key) if isinstance(entity, dict) else getattr(entity, key, None)


def _identity(entity):
    resources = _field(entity, 'class_resources')
    record = resources.get(INSTANCE_KEY) if isinstance(resources, dict) else None
    return record if (isinstance(record, dict) and record.get('id')
        and record.get('spell_name') == _field(entity, 'concentration')) else {}


def _write(entity, spell_name, *, legacy, spell=None, ended_spell=None, expires_at_tick=None):
    resources = dict(_field(entity, 'class_resources') or {})
    resources[INSTANCE_KEY] = {'id': uuid4().hex, 'spell_name': spell_name, 'legacy': legacy,
        **(effect_identity_fields(spell_name, spell=spell) if spell_name else {}),
        **({'ended_spell': ended_spell} if ended_spell else {}),
        **({'expires_at_tick': expires_at_tick} if expires_at_tick is not None else {})}
    if isinstance(entity, dict):
        entity['class_resources'] = resources
    else:
        entity.class_resources = resources
        if hasattr(entity, '_sa_instance_state'):
            flag_modified(entity, 'class_resources')
    return resources[INSTANCE_KEY]['id']


def end_concentration_identity(entity):
    """Close the current cast once; the caller still owns linked-effect cleanup.

    A saved pin remains available to that cleanup even after the display label
    disappeared from the catalog. It lives only inside the private tombstone.
    """
    name = _field(entity, 'concentration')
    if not name:
        return None
    from services.spell_effect_identity_service import concentration_metadata
    metadata = concentration_metadata(entity, name)
    ended = {'spell_name': name, **effect_identity_fields(name, pin=metadata.get('spell_identity'))}
    if isinstance(entity, dict):
        entity['concentration'] = None
    else:
        entity.concentration = None
    _write(entity, None, legacy=False, ended_spell=ended)
    return name


def bind_concentration_check(entity, check):
    """Adopt an existing legacy cast once; reading a check never starts a new cast."""
    record = _identity(entity)
    check[CHECK_KEY] = record.get('id') or _write(entity, _field(entity, 'concentration'), legacy=True)


def record_concentration_transition(entity, spell_name, *, spell=None, expires_at_tick=None):
    # Retain a tombstone when an actual concentration ends. A bare resource
    # reset or old save without an ID is not evidence of a replacement cast.
    if spell_name or (_field(entity, 'class_resources') or {}).get(INSTANCE_KEY):
        _write(entity, spell_name, legacy=False, spell=spell, expires_at_tick=expires_at_tick)


def active_concentration_instance_id(entity):
    return _identity(entity).get('id') if _field(entity, 'concentration') else None


def concentration_expiration_tick(entity):
    deadline = _identity(entity).get('expires_at_tick')
    return deadline if type(deadline) is int and deadline >= 0 else None


def saved_concentration_replaced(entity, check):
    current = _identity(entity)
    if not current:
        return False
    expected = check.get(CHECK_KEY)
    return current['id'] != expected if expected else not current.get('legacy', False)


def public_class_resources(entity):
    from services.spell_reference_service import PREPARED_SPELLS_CONFIRMED
    resources = {k: v for k, v in (_field(entity, 'class_resources') or {}).items()
            if k not in {INSTANCE_KEY, 'condition_sources', '_condition_time_bookmarks', PREPARED_SPELLS_CONFIRMED}}
    if 'absorb_elements' in resources:
        from services.combat_public_projection_service import public_combat_payload
        resources['absorb_elements'] = public_combat_payload(resources['absorb_elements'])
    return resources
