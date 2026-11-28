"""Current-life-pool allocation shared by Sleep and Color Spray."""
from services.dnd_rules import get_wild_shape_hp


def _field(target, name, default=None):
    return target.get(name, default) if isinstance(target, dict) else getattr(target, name, default)


def allocate_hp_pool(targets, total, exclusion):
    """Yield targets in HP order with the reason and pool after each decision."""
    eligible = [(get_wild_shape_hp(target) or int(_field(target, 'hp_current', 0) or 0),
        str(_field(target, 'id')), target) for target in targets if target is not None]
    remaining = total
    for hp, _, target in sorted(eligible, key=lambda row: row[:2]):
        reason = exclusion(target, hp)
        if reason is None:
            if hp > remaining:
                reason = 'insufficient_pool'
            else:
                remaining -= hp
        yield target, reason, remaining
