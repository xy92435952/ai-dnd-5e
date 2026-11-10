"""Unseen attack modifiers within the existing two-dimensional sight model."""
from services.combat_fear_service import can_see_fear_source


def spell_visibility_modifiers(caster, target, origin, point, grid):
    """Return unseen-attacker advantage and unseen-target disadvantage.

    This does not decide whether a spell may target a creature. Callers retain
    their own target validation and condition modifiers. Both booleans can be
    true: the attack roller applies the ordinary advantage/disadvantage rule.
    Unknown positions cannot establish either visibility modifier.
    """
    if caster is None or target is None:
        return False, False
    if any(not isinstance(position, dict)
           or any(type(position.get(axis)) is not int for axis in ('x', 'y'))
           for position in (origin, point)):
        return False, False
    return (
        not can_see_fear_source(target, caster, point, origin, grid),
        not can_see_fear_source(caster, target, origin, point, grid),
    )
