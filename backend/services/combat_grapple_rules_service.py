"""Shared grapple metadata and admission rules; missing legacy size means Medium."""
from services.dnd_rules import normalize_condition

_SIZES = {name: index for index, name in enumerate(
    ("tiny", "small", "medium", "large", "huge", "gargantuan"))}
_SIZE_ALIASES = dict(zip(("微型", "小型", "中型", "大型", "巨型", "超巨型"), _SIZES))


def entity_size(entity):
    get = entity.get if isinstance(entity, dict) else lambda key, default=None: getattr(entity, key, default)
    derived = get("derived", {}) or {}
    size = str(derived.get("size") or get("size") or "").strip().lower()
    size = _SIZE_ALIASES.get(size, size)
    if size in _SIZES:
        return _SIZES[size]
    race = str(get("race", "") or "").lower()
    return 1 if any(name in race for name in ("halfling", "gnome", "半身人", "侏儒")) else 2


def grapple_sources(durations):
    """Read aliases and the original singular source without inventing an opponent."""
    sources = []
    for key, metadata in (durations or {}).items():
        if normalize_condition(key) != "grappled":
            continue
        if isinstance(metadata, dict):
            values = metadata.get("source_ids") or metadata.get("sourceIds") or []
            if not isinstance(values, list):
                values = [values]
            values = [metadata.get("source_id") or metadata.get("sourceId") or metadata.get("source"), *values]
        else:
            # Numeric legacy values are durations, not creature identifiers.
            values = [metadata] if isinstance(metadata, str) else []
        for value in values:
            if value and str(value) not in sources:
                sources.append(str(value))
    return sources


def with_grapple_sources(durations, sources):
    updated = {key: value for key, value in (durations or {}).items()
               if normalize_condition(key) != "grappled"}
    if sources:
        updated["grappled"] = {"source_id": sources[0], "source_ids": list(dict.fromkeys(sources))}
    return updated


def grapple_admission_error(actor, target, positions, *, action_type, held_targets=()):
    actor_id = str(actor.id)
    target_id = str(target.get("id") if isinstance(target, dict) else target.id)
    if actor_id == target_id:
        return "不能擒抱或推撞自己"
    start, end = (positions or {}).get(actor_id), (positions or {}).get(target_id)
    if not start or not end:
        return "缺少战场位置，无法确认擒抱或推撞距离"
    # A weapon's Reach property does not extend an empty hand's reach.
    reach = max(5, int((actor.derived or {}).get("grapple_reach_ft", 5)))
    if max(abs(start["x"] - end["x"]), abs(start["y"] - end["y"])) * 5 > reach:
        return f"擒抱或推撞目标必须在触及范围内（{reach}英尺）"
    if entity_size(target) > entity_size(actor) + 1:
        return "擒抱或推撞目标的体型不能超过你一个等级"
    if action_type != "grapple":
        return None
    if target_id in held_targets:
        return "你已经擒抱了这个目标"
    equipment = getattr(actor, "equipment", None) or {}
    weapons = [item for item in equipment.get("weapons", []) or []
               if isinstance(item, dict) and item.get("equipped")]
    shield = equipment.get("shield")
    occupied = len(weapons) + int(isinstance(shield, dict) and shield.get("equipped") is not False)
    # A two-handed weapon needs two hands to attack, but only one to hold.
    if occupied + len(held_targets) >= 2:
        return "擒抱需要至少一只空手；请先收起武器或卸下盾牌"
    return None
