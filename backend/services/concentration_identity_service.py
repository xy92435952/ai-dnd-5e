"""Server-owned identities distinguish a saved concentration check from a later cast."""
from uuid import uuid4

from sqlalchemy.orm.attributes import flag_modified
from services.spell_effect_identity_service import effect_identity_fields

INSTANCE_KEY = '_concentration_instance'
CHECK_KEY = '_concentration_instance_id'


def _field(entity, key):
    return entity.get(key) if isinstance(entity, dict) else getattr(entity, key, None)


def _identity(entity):
    record = (_field(entity, 'class_resources') or {}).get(INSTANCE_KEY) or {}
    return record if record.get('spell_name') == _field(entity, 'concentration') and record.get('id') else {}


def _write(entity, spell_name, *, legacy, spell=None):
    resources = dict(_field(entity, 'class_resources') or {})
    resources[INSTANCE_KEY] = {'id': uuid4().hex, 'spell_name': spell_name, 'legacy': legacy,
        **(effect_identity_fields(spell_name, spell=spell) if spell_name else {})}
    if isinstance(entity, dict):
        entity['class_resources'] = resources
    else:
        entity.class_resources = resources
        if hasattr(entity, '_sa_instance_state'):
            flag_modified(entity, 'class_resources')
    return resources[INSTANCE_KEY]['id']


def bind_concentration_check(entity, check):
    """Adopt an existing legacy cast once; reading a check never starts a new cast."""
    record = _identity(entity)
    check[CHECK_KEY] = record.get('id') or _write(entity, _field(entity, 'concentration'), legacy=True)


def record_concentration_transition(entity, spell_name, *, spell=None):
    # Retain a tombstone when an actual concentration ends. A bare resource
    # reset or old save without an ID is not evidence of a replacement cast.
    if spell_name or (_field(entity, 'class_resources') or {}).get(INSTANCE_KEY):
        _write(entity, spell_name, legacy=False, spell=spell)


def saved_concentration_replaced(entity, check):
    current = _identity(entity)
    if not current:
        return False
    expected = check.get(CHECK_KEY)
    return current['id'] != expected if expected else not current.get('legacy', False)


def public_class_resources(entity):
    return {k: v for k, v in (_field(entity, 'class_resources') or {}).items() if k != INSTANCE_KEY}
