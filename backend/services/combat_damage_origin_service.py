"""Trusted damage provenance, captured with the hit rather than inferred on resume.

Only literal booleans classify an authored source. Missing legacy metadata stays
unknown; names, damage types, attack bonuses and narrative prose are not proof.
"""


def magical_origin(source):
    value = (source or {}).get('magical')
    return value if type(value) is bool else None


def damage_origin_fields(source):
    """Add known provenance without changing legacy unknown event payloads."""
    value = magical_origin(source)
    return {'magical': value} if value is not None else {}


def unarmed_damage_origin(actor=None):
    """2014 Ki-Empowered Strikes, only for resistance/immunity resolution.

    Capture from the actor when the strike is made. This needs no ki payment
    and is independent of Martial Arts' equipment restrictions. It does not
    turn a held weapon or a beast form's natural weapon into a magic weapon.
    """
    from services.dnd_rules import _normalize_class

    return (_normalize_class(getattr(actor, 'char_class', '') or '') == 'Monk'
        and int(getattr(actor, 'level', 0) or 0) >= 6)


def weapon_damage_origin(weapon):
    from services.dnd_data import WEAPONS

    if not weapon:
        return False  # Ordinary unarmed profile; class enhancements are separate.
    if 'magical' in weapon:
        return magical_origin(weapon)
    name = weapon.get('name')
    if name in WEAPONS or any(row.get('zh') == name for row in WEAPONS.values()):
        return False
    return None


def enemy_attack_origin(action):
    # Null leaves the action unspecified. Use the selected physical item when available.
    if action.get('magical') is not None:
        return magical_origin(action)
    if action.get('_physical_weapon'):
        return weapon_damage_origin(action['_physical_weapon'])
    if action.get('_unarmed_fallback'):
        return False
    return None


def capture_enemy_attack_origin(enemy, action):
    """Resolve authored attack facts once, before an attack can be paused.

    attack_kind is an explicit rules field, not a guess from an action's name
    or melee/ranged type. A per-action magical value remains authoritative;
    malformed values stay unknown. Missing/null values can use known facts.
    """
    captured = dict(action)
    if action.get('magical') is not None:
        return captured
    kind = action.get('attack_kind')
    if kind == 'spell' or (kind == 'weapon' and enemy.get('weapon_attacks_magical') is True):
        captured['magical'] = True
    return captured


def group_damage_origins(components, *, default_type=None):
    """Keep same-type magical and ordinary parts separate until defense is known."""
    from services.combat_damage_service import normalize_damage_type

    groups = {}
    for component in components:
        kind = normalize_damage_type(component.get('damage_type') or default_type)
        origins = groups.setdefault(kind, {})
        origin = magical_origin(component)
        origins[origin] = origins.get(origin, 0) + max(0, int(component.get('damage', 0)))
    return [{'damage_type': kind, 'magical': magical, 'damage': amount}
        for kind, origins in groups.items() for magical, amount in origins.items()]
