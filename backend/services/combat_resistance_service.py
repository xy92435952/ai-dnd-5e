from typing import Any

from services.combat_damage_service import apply_damage_with_resistance, normalize_damage_type, damage_adjustments
from services.combat_damage_origin_service import group_damage_origins, magical_origin
from services.dnd_character_rules import _normalize_class


PHYSICAL_DAMAGE_TYPES = {"bludgeoning", "piercing", "slashing"}
ALL_DAMAGE_RESISTANCE = "all"
ALL_DAMAGE_RESISTANCE_CONDITIONS = {"petrified", "石化"}


def is_fire_damage(damage_type: str | None) -> bool:
    return normalize_damage_type(damage_type) == "fire"


def _character_damage_types(character: Any, key: str) -> list[str]:
    derived = getattr(character, "derived", None) or {}
    values = derived.get(key, [])
    return list(values or [])


def normalize_condition_key(condition: Any) -> str:
    return str(condition or "").strip().lower().replace(" ", "_").replace("-", "_")


def condition_damage_resistances(conditions: list[Any] | tuple[Any, ...] | set[Any] | None) -> set[str]:
    """Return damage resistance keys granted by active combat conditions."""
    keys = {
        normalize_condition_key(condition)
        for condition in (conditions or [])
        if condition
    }
    resistances: set[str] = set()
    for condition in keys:
        if condition == 'stoneskin':
            resistances.update('nonmagical_' + kind for kind in PHYSICAL_DAMAGE_TYPES)
            continue
        if condition in ALL_DAMAGE_RESISTANCE_CONDITIONS:
            resistances.add(ALL_DAMAGE_RESISTANCE)
            continue
        if not condition.endswith("_resistance"):
            continue
        damage_type = condition.removesuffix("_resistance")
        normalized = normalize_damage_type(damage_type)
        if normalized:
            resistances.add(normalized)
    return resistances


def _condition_resistances(character: Any) -> set[str]:
    return condition_damage_resistances(getattr(character, "conditions", None) or [])


def enemy_damage_resistances(enemy: dict[str, Any] | None, extra_conditions: list[Any] | None = None) -> list[str]:
    if not enemy:
        return []
    resistances = {
        normalize_damage_type(value)
        for value in (enemy.get("resistances", []) or [])
    }
    resistances |= condition_damage_resistances(enemy.get("conditions", []) or [])
    resistances |= condition_damage_resistances(extra_conditions or [])
    return [value for value in resistances if value]


def apply_enemy_damage_resistance(
    enemy: dict[str, Any] | None,
    damage: int,
    damage_type: str | None,
    *,
    extra_conditions: list[Any] | None = None,
    magical: bool | None = None,
) -> tuple[int, bool]:
    """Apply enemy-side resistance, immunity, vulnerability, and condition resistance."""
    final_damage = max(0, int(damage or 0))
    if not damage_type or not enemy:
        return final_damage, False

    applied = apply_damage_with_resistance(
        final_damage,
        damage_type,
        enemy_damage_resistances(enemy, extra_conditions),
        enemy.get("immunities", []),
        enemy.get("vulnerabilities", []),
        magical=magical,
    )
    return applied, applied != final_damage


def apply_character_damage_resistance(
    target_character,
    damage: int,
    damage_type: str | None,
    *,
    magical: bool | None = None,
) -> tuple[int, bool]:
    """Apply character-side damage resistance, immunity, and vulnerability rules."""
    final_damage = max(0, int(damage or 0))
    normalized_type = normalize_damage_type(damage_type)
    if not normalized_type or not target_character:
        return final_damage, False

    resistances, immunities, vulnerabilities = _character_defenses(target_character, normalized_type)
    applied_damage = apply_damage_with_resistance(final_damage, normalized_type,
        list(resistances), list(immunities), list(vulnerabilities), magical=magical)
    return applied_damage, applied_damage != final_damage


def _character_defenses(target_character, normalized_type):
    immunities = {
        normalize_damage_type(value)
        for value in _character_damage_types(target_character, "immunities")
    }
    vulnerabilities = {
        normalize_damage_type(value)
        for value in _character_damage_types(target_character, "vulnerabilities")
    }
    resistances = {
        normalize_damage_type(value)
        for value in _character_damage_types(target_character, "resistances")
    }
    resistances |= _condition_resistances(target_character)
    from services.poison_save_advantage_service import racial_poison_resilience
    if racial_poison_resilience(target_character):
        resistances.add('poison')

    class_key = _normalize_class(getattr(target_character, "char_class", "") or "")
    class_resources = dict(getattr(target_character, "class_resources", None) or {})
    if class_key == "Barbarian" and class_resources.get("raging", False):
        subclass_effects = (getattr(target_character, "derived", None) or {}).get("subclass_effects", {})
        if subclass_effects.get("bear_totem"):
            if normalized_type != "psychic":
                resistances.add(normalized_type)
        elif normalized_type in PHYSICAL_DAMAGE_TYPES:
            resistances.add(normalized_type)

    return resistances, immunities, vulnerabilities


def group_damage_components(components, *, default_type=None):
    """Combine a single hit's raw components before any division/rounding."""
    grouped = {}
    for component in components:
        kind = normalize_damage_type(component.get('damage_type') or default_type)
        grouped[kind] = grouped.get(kind, 0) + max(0, int(component.get('damage', 0)))
    return grouped


def apply_typed_damage_resistance(target, components):
    """Defend one complete hit without mutating HP or the raw components."""
    return resolve_typed_damage_resistance(target, components)['damage']


def unknown_origin_fields(resolution):
    """Persist the explanation with the damage, without adding empty legacy fields."""
    components = resolution.get('components') or []
    return ({'damage_resolution_components': components}
        if any(part.get('unverified_origin_damage') for part in components) else {})


def resolve_typed_damage_resistance(target, components, *, additional_resistance=None):
    """Keep raw and defended totals for every type, including cancelling adjustments."""
    # Different origins share a division when their actual defenses match.
    # Splitting every magical/nonmagical part would round universal resistance twice.
    groups = {}
    unverified = {}
    for part in group_damage_origins(components):
        kind = part['damage_type']
        resistances, immunities, vulnerabilities = (
            (enemy_damage_resistances(target), target.get('immunities', []), target.get('vulnerabilities', []))
            if isinstance(target, dict) else _character_defenses(target, kind))
        if additional_resistance and kind == additional_resistance:
            resistances = {*resistances, additional_resistance}
        defenses = resistances, immunities, vulnerabilities
        adjustments = damage_adjustments(kind, *defenses, magical=magical_origin(part)) if kind else (False, False, False)
        if (kind and part['damage'] > 0 and magical_origin(part) is None and not adjustments[0]
                and adjustments[:2] != damage_adjustments(kind, *defenses, magical=False)[:2]):
            unverified[kind] = unverified.get(kind, 0) + part['damage']
        by_defense = groups.setdefault(kind, {})
        by_defense[adjustments] = by_defense.get(adjustments, 0) + part['damage']
    resolved = []
    for kind, by_defense in groups.items():
        amount, final = sum(by_defense.values()), 0
        for (immune, resistant, vulnerable), raw in by_defense.items():
            final += 0 if immune else (raw // 2 if resistant else raw) * (2 if vulnerable else 1)
        changed = final != amount
        resolved.append({'damage_type': kind, 'damage_before_resistance': amount,
            'damage_after_resistance': final, 'resistance_applied': changed,
            **({'unverified_origin_damage': unverified[kind]} if kind in unverified else {})})
    return {'raw_damage': sum(item['damage_before_resistance'] for item in resolved),
        'damage': sum(item['damage_after_resistance'] for item in resolved), 'components': resolved,
        'resistance_applied': any(item['resistance_applied'] for item in resolved),
        'resistance_sources': [item['damage_type'] for item in resolved if item['resistance_applied']]}


def resolve_incoming_damage(character, pending, *, damage_prevented=0, reaction_type=None, hit_blocked=False):
    """Use the same damage basis for live settlement and deterministic UI previews."""
    return resolve_incoming_damage_details(character, pending, damage_prevented=damage_prevented,
        reaction_type=reaction_type, hit_blocked=hit_blocked)['damage']


def resolve_incoming_damage_details(character, pending, *, damage_prevented=0, reaction_type=None, hit_blocked=False):
    """Retain each type's reaction reduction separately from resistance."""
    if hit_blocked:
        return {'damage': 0, 'raw_damage': 0, 'components': [], 'resistance_applied': False, 'resistance_sources': []}
    event = pending["events"][0]
    if pending.get("damage_basis") != "raw_v1":
        damage = max(0, int(event["damage"]) - max(0, int(damage_prevented)))
        return {'damage': damage, 'raw_damage': damage, 'components': [],
            'resistance_applied': False, 'resistance_sources': []}
    parts = group_damage_origins(event.get("damage_components") or [event],
        default_type=event.get("damage_type"))
    grouped = group_damage_components(parts)
    remaining = max(0, int(damage_prevented)) if reaction_type != "absorb_elements" else 0
    rebuke = pending.get('active_rebuke_event') or pending.get('ray_rebuke_event')
    if rebuke and reaction_type == 'cutting_words_damage':
        from services.combat_evasion_service import resolve_save_damage
        reduced_roll = max(0, rebuke['damage_roll']['total'] - remaining)
        after_save = resolve_save_damage(reduced_roll, save_result=rebuke['save'], save_ability='dex',
            half_on_save=True, target=character)['damage']
        remaining = max(0, int(event['damage']) - after_save)
    reduced = []
    cumulative = {}
    for part in parts:
        kind, amount = part['damage_type'], part['damage']
        if reaction_type == "uncanny_dodge":
            # Allocate the existing per-type halved total in stable source order.
            previous = cumulative.get(kind, 0)
            cumulative[kind] = previous + amount
            amount = (previous + amount) // 2 - previous // 2
        else:
            reduction = min(amount, remaining)
            amount -= reduction
            remaining -= reduction
        reduced.append({**part, 'damage': amount})
    result = resolve_typed_damage_resistance(character, reduced)
    for component in result['components']:
        component['damage_before_reaction'] = grouped[component['damage_type']]
        component['reaction_reduction'] = component['damage_before_reaction'] - component['damage_before_resistance']
    return result
