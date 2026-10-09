from __future__ import annotations

from typing import Any

from services.combat_attack_roll_service import CombatAttackRollError
from services.dnd_rules import WEAPONS

TWO_WEAPON_REQUIRED_MESSAGE = (
    "Two-weapon fighting requires two equipped light melee weapons and no equipped shield"
)


def get_two_weapon_fighting_error(actor: Any | None) -> str | None:
    equipment = getattr(actor, "equipment", None) or {}
    if _has_equipped_shield(equipment):
        return TWO_WEAPON_REQUIRED_MESSAGE

    weapons = [
        weapon
        for weapon in _equipped_weapons(equipment)
        if _is_light_melee_weapon(weapon)
    ]
    if len(weapons) < 2:
        return TWO_WEAPON_REQUIRED_MESSAGE
    return None


def validate_two_weapon_fighting_equipment(actor: Any | None) -> None:
    error = get_two_weapon_fighting_error(actor)
    if error:
        raise CombatAttackRollError(400, error)


def other_light_weapons(actor, used_weapon):
    """Capture the other hand before a thrown main-hand weapon leaves inventory."""
    if not used_weapon or not _is_light_melee_weapon(used_weapon):
        return []
    equipment = getattr(actor, "equipment", None) or {}
    if _has_equipped_shield(equipment):
        return []
    weapons = _equipped_weapons(equipment)
    if used_weapon not in weapons:
        return []
    weapons.remove(used_weapon)
    return [dict(weapon) for weapon in weapons if _is_light_melee_weapon(weapon)]


def select_offhand_weapon(actor, turn_state, weapon_name=None):
    equipment = getattr(actor, "equipment", None) or {}
    if _has_equipped_shield(equipment):
        raise CombatAttackRollError(400, TWO_WEAPON_REQUIRED_MESSAGE)
    held = _equipped_weapons(equipment)
    candidates = turn_state.get("offhand_weapons")
    if candidates is None:
        # Older in-progress saves did not record the main-hand weapon. Retain
        # their attack, treating the first equipped weapon as their main hand.
        validate_two_weapon_fighting_equipment(actor)
        candidates = other_light_weapons(actor, held[0])
    for candidate in candidates:
        if candidate in held and (not weapon_name or candidate.get("name") == weapon_name):
            return dict(candidate)
    raise CombatAttackRollError(400, "副手攻击需要本回合先用轻型近战武器攻击，再使用另一只手的轻型近战武器")


def _equipped_weapons(equipment: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        weapon
        for weapon in equipment.get("weapons", []) or []
        if isinstance(weapon, dict) and weapon.get("equipped")
    ]


def _has_equipped_shield(equipment: dict[str, Any]) -> bool:
    shield = equipment.get("shield")
    return isinstance(shield, dict) and shield.get("equipped") is not False


def _is_light_melee_weapon(weapon: dict[str, Any]) -> bool:
    return _has_property(weapon, "light") and _is_melee_weapon(weapon)


def _is_melee_weapon(weapon: dict[str, Any]) -> bool:
    weapon_type = str(_weapon_field(weapon, "type", "")).lower()
    return "melee" in weapon_type


def _has_property(weapon: dict[str, Any], property_name: str) -> bool:
    return property_name in _weapon_properties(weapon)


def _weapon_properties(weapon: dict[str, Any]) -> list[str]:
    properties = _weapon_field(weapon, "properties", [])
    if isinstance(properties, str):
        return [properties.lower()]
    return [str(prop).lower() for prop in properties or []]


def _weapon_field(weapon: dict[str, Any], key: str, default: Any) -> Any:
    if key in weapon:
        return weapon.get(key)
    return WEAPONS.get(weapon.get("name", ""), {}).get(key, default)
