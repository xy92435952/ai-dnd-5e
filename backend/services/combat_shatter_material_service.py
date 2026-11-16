"""Shatter's body qualifier is an explicit trusted fact, never a creature name."""


def shatter_inorganic_body(entity) -> bool:
    value = entity.get('inorganic_body') if isinstance(entity, dict) else getattr(entity, 'inorganic_body', None)
    return value is True
