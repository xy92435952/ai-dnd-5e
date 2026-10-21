"""Shared class-resource capacity helpers."""


def get_action_surge_uses(level: int) -> int:
    if level >= 17:
        return 2
    if level >= 2:
        return 1
    return 0


def get_indomitable_uses(level: int) -> int:
    return 3 if level >= 17 else 2 if level >= 13 else 1 if level >= 9 else 0


def channel_divinity_capacity(cls: str, level: int) -> int:
    if cls == 'Cleric':
        return 3 if level >= 18 else 2 if level >= 6 else 1 if level >= 2 else 0
    return int(cls == 'Paladin' and level >= 3)


def remaining_uses(resources, key, legacy_used_key, capacity):
    """New counters take precedence; migrate a legacy used flag conservatively."""
    if key in resources:
        try:
            return max(0, min(capacity, int(resources[key])))
        except (TypeError, ValueError):
            return 0
    return max(0, capacity - int(bool(resources.get(legacy_used_key))))
