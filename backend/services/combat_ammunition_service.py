from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from services.combat_attack_roll_service import CombatAttackRollError
from services.dnd_rules import WEAPONS


@dataclass(frozen=True)
class WeaponResourceUse:
    weapon: dict[str, Any] | None = None
    weapon_name: str | None = None
    resource_type: str | None = None
    consumed: bool = False
    ammo_remaining: int | None = None
    quantity_remaining: int | None = None
    weapon_removed: bool = False
    recoverable: bool = False
    recoverable_weapon: dict[str, Any] | None = None
    plane: str | None = None

    def to_dict(self) -> dict[str, Any]:
        if not self.consumed:
            return {}

        payload: dict[str, Any] = {
            "weapon": self.weapon_name,
            "resource_type": self.resource_type,
            "consumed": True,
        }
        if self.ammo_remaining is not None:
            payload["ammo_remaining"] = self.ammo_remaining
        if self.quantity_remaining is not None:
            payload["quantity_remaining"] = self.quantity_remaining
        if self.weapon_removed:
            payload["weapon_removed"] = True
        if self.recoverable:
            payload["recoverable"] = True
            payload["recovery_timing"] = "after_combat_search"
            if self.recoverable_weapon:
                payload["recoverable_weapon"] = deepcopy(self.recoverable_weapon)
            if self.plane is not None:
                payload['plane'] = self.plane
        return payload


def consume_attack_weapon_resource(
    character,
    *,
    is_ranged: bool,
    weapon_name: str | None = None,
) -> WeaponResourceUse:
    """Consume ammo/thrown inventory for a committed ranged weapon attack."""
    from services.wild_shape_service import natural_weapon
    natural = natural_weapon(character)
    if natural:
        if is_ranged:
            raise CombatAttackRollError(400, '此野兽形态只能使用近战天生武器。')
        return WeaponResourceUse(weapon=natural, weapon_name=natural['name'])
    equipment = deepcopy(getattr(character, "equipment", None) or {})
    weapons = list(equipment.get("weapons", []))

    selected = _select_attack_weapon_index(
        weapons,
        is_ranged=is_ranged,
        weapon_name=weapon_name,
    )
    if selected is None:
        if weapon_name:
            raise CombatAttackRollError(400, f"Selected weapon is not available: {weapon_name}")
        if is_ranged:
            raise CombatAttackRollError(400, "No ranged or thrown weapon available")
        return WeaponResourceUse()
    if weapon_name and selected[1].get("name") != weapon_name:
        raise CombatAttackRollError(400, f"Selected weapon is not available: {weapon_name}")

    weapon_index, weapon = selected
    weapon_name = weapon.get("name")

    if not is_ranged:
        return WeaponResourceUse(weapon=dict(weapon), weapon_name=weapon_name)

    if _has_ammunition_property(weapon):
        if "ammo" not in weapon:
            return WeaponResourceUse(
                weapon=dict(weapon),
                weapon_name=weapon_name,
                resource_type="ammunition",
            )

        ammo = _as_int(weapon.get("ammo"), 0)
        if ammo <= 0:
            raise CombatAttackRollError(400, f"No ammunition remaining for {weapon_name}")

        updated_weapon = {**weapon, "ammo": ammo - 1}
        weapons[weapon_index] = updated_weapon
        equipment["weapons"] = weapons
        character.equipment = equipment
        return WeaponResourceUse(
            weapon=updated_weapon,
            weapon_name=weapon_name,
            resource_type="ammunition",
            consumed=True,
            ammo_remaining=ammo - 1,
        )

    if _has_thrown_property(weapon):
        quantity = _as_int(weapon.get("quantity"), 1)
        weapon_removed = quantity <= 1
        if quantity > 1:
            updated_weapon = {**weapon, "quantity": quantity - 1}
            weapons[weapon_index] = updated_weapon
        else:
            weapons.pop(weapon_index)
            bonds = (getattr(character, 'class_resources', None) or {}).get('weapon_bonds', [])
            if not weapon.get('instance_id') or not any(b.get('weapon_id') == weapon['instance_id'] for b in bonds):
                _equip_replacement_thrown_weapon(weapons, weapon_name)

        equipment["weapons"] = weapons
        character.equipment = equipment
        recoverable_weapon = {**weapon, "quantity": 1, "equipped": False}
        return WeaponResourceUse(
            weapon=dict(weapon),
            weapon_name=weapon_name,
            resource_type="thrown_weapon",
            consumed=True,
            quantity_remaining=max(0, quantity - 1),
            weapon_removed=weapon_removed,
            recoverable=True,
            recoverable_weapon=recoverable_weapon,
            plane=(getattr(character, 'class_resources', None) or {}).get('current_plane', 'material') if weapon.get('instance_id') else None,
        )

    return WeaponResourceUse(
        weapon=dict(weapon),
        weapon_name=weapon_name,
        resource_type="ranged_weapon",
    )


def choose_attack_weapon(
    equipment: dict | None,
    *,
    is_ranged: bool,
    weapon_name: str | None = None,
) -> dict[str, Any] | None:
    weapons = list((equipment or {}).get("weapons", []))
    selected = _select_attack_weapon_index(
        weapons,
        is_ranged=is_ranged,
        weapon_name=weapon_name,
    )
    if selected is None:
        return None
    return dict(selected[1])


def is_ammunition_weapon(weapon: dict[str, Any]) -> bool:
    return _has_ammunition_property(weapon)


def melee_weapon_reach(weapon: dict | None) -> int:
    if not weapon:
        return 5
    name = weapon.get('name')
    catalog = WEAPONS.get(name) or next((item for item in WEAPONS.values() if item.get('zh') == name), {})
    properties = weapon.get('properties', catalog.get('properties', [])) or []
    if isinstance(properties, str):
        properties = [properties]
    return 10 if any(str(prop).lower() in {'reach', '触及'} for prop in properties) else 5


def is_thrown_weapon(weapon: dict[str, Any]) -> bool:
    return _has_thrown_property(weapon)


def character_melee_reach(character) -> int:
    """Default character weapon reach; temporary one-attack maneuvers never enter here."""
    from services.wild_shape_service import natural_weapon
    natural = natural_weapon(character)
    equipment = character.get('equipment') if isinstance(character, dict) else getattr(character, 'equipment', None)
    return melee_weapon_reach(natural or choose_attack_weapon(equipment or {}, is_ranged=False))


def _select_attack_weapon_index(
    weapons: list[Any],
    *,
    is_ranged: bool,
    weapon_name: str | None = None,
) -> tuple[int, dict[str, Any]] | None:
    indexed = [(idx, weapon) for idx, weapon in enumerate(weapons) if isinstance(weapon, dict)]
    if not indexed:
        return None

    if not is_ranged:
        melee_candidates = [
            candidate for candidate in indexed
            if not _is_pure_ranged_weapon(candidate[1])
        ]
        selected = _find_named_available_weapon(melee_candidates, weapon_name)
        if selected:
            return selected
        equipped = [candidate for candidate in melee_candidates if candidate[1].get("equipped")]
        return (equipped or melee_candidates or indexed)[0]

    ranged_candidates = [
        candidate for candidate in indexed
        if _is_ranged_weapon(candidate[1]) or _has_thrown_property(candidate[1])
    ]
    if not ranged_candidates:
        return None

    selected = _find_named_available_weapon(ranged_candidates, weapon_name)
    if selected:
        return selected

    equipped_available = [
        candidate for candidate in ranged_candidates
        if candidate[1].get("equipped") and _has_available_resource(candidate[1])
    ]
    available = [
        candidate for candidate in ranged_candidates
        if _has_available_resource(candidate[1])
    ]
    equipped = [candidate for candidate in ranged_candidates if candidate[1].get("equipped")]
    return (equipped_available or available or equipped or ranged_candidates)[0]


def _find_named_available_weapon(
    candidates: list[tuple[int, dict[str, Any]]],
    weapon_name: str | None,
) -> tuple[int, dict[str, Any]] | None:
    if not weapon_name:
        return None

    named = [
        candidate for candidate in candidates
        if candidate[1].get("name") == weapon_name
    ]
    available = [
        candidate for candidate in named
        if _has_available_resource(candidate[1])
    ]
    equipped = [candidate for candidate in available if candidate[1].get('equipped')]
    return (equipped or available or named or [None])[0]


def _has_available_resource(weapon: dict[str, Any]) -> bool:
    if _has_ammunition_property(weapon) and "ammo" in weapon:
        return _as_int(weapon.get("ammo"), 0) > 0
    if _has_thrown_property(weapon):
        return _as_int(weapon.get("quantity"), 1) > 0
    return True


def _equip_replacement_thrown_weapon(weapons: list[Any], weapon_name: str | None) -> None:
    if not weapon_name:
        return
    for weapon in weapons:
        if isinstance(weapon, dict) and weapon.get("name") == weapon_name:
            weapon["equipped"] = True
            return


def _is_ranged_weapon(weapon: dict[str, Any]) -> bool:
    weapon_type = str(_weapon_field(weapon, "type", "")).lower()
    return (
        _has_ammunition_property(weapon)
        or weapon_type in {"simple_ranged", "martial_ranged"}
        or "ranged" in weapon_type
    )


def _is_pure_ranged_weapon(weapon: dict[str, Any]) -> bool:
    return _is_ranged_weapon(weapon) and not _has_thrown_property(weapon)


def _has_ammunition_property(weapon: dict[str, Any]) -> bool:
    return any(prop == "ammunition" for prop in _weapon_properties(weapon))


def _has_thrown_property(weapon: dict[str, Any]) -> bool:
    return any(prop.startswith("thrown") for prop in _weapon_properties(weapon))


def _weapon_properties(weapon: dict[str, Any]) -> list[str]:
    properties = _weapon_field(weapon, "properties", [])
    if isinstance(properties, str):
        return [properties.lower()]
    return [str(prop).lower() for prop in properties or []]


def _weapon_field(weapon: dict[str, Any], key: str, default: Any) -> Any:
    if key in weapon:
        return weapon.get(key)
    return WEAPONS.get(weapon.get("name", ""), {}).get(key, default)


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default
