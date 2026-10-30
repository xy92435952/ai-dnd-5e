from dataclasses import dataclass
from typing import Any

from services.combat_ammunition_service import choose_attack_weapon
from services.combat_grid_service import has_adjacent_enemy
from services.combat_service import CombatService
from services.feat_effect_service import has_feat_effect

svc = CombatService()


@dataclass(frozen=True)
class FeatPowerAttack:
    active: bool = False
    hit_penalty: int = 0
    bonus_damage: int = 0


@dataclass(frozen=True)
class WeaponDamageDice:
    damage_dice: str
    hit_die: int
    dmg_mod: int


@dataclass(frozen=True)
class CoverInfo:
    bonus: int = 0
    raw_bonus: int = 0
    ignored_by: str | None = None
    cells: tuple[dict[str, Any], ...] = ()

    def to_prediction_detail(self) -> dict[str, Any] | None:
        if self.raw_bonus <= 0 and not self.cells:
            return None
        return {
            "bonus": self.bonus,
            "raw_bonus": self.raw_bonus,
            "ignored_by": self.ignored_by,
            "cells": list(self.cells),
        }


def apply_ranged_close_penalty(
    *,
    atk_dis: bool,
    is_ranged: bool,
    attacker_id: str,
    enemies: list[dict[str, Any]],
    positions: dict[str, Any],
    attacker_derived: dict[str, Any],
) -> tuple[bool, bool]:
    """Apply close-quarters ranged disadvantage unless Crossbow Expert negates it."""
    if not is_ranged:
        return atk_dis, False

    has_crossbow_expert = has_feat_effect(
        attacker_derived,
        "Crossbow Expert",
        "crossbow_expert",
    )
    if has_adjacent_enemy(attacker_id, enemies, positions) and not has_crossbow_expert:
        return True, True

    return atk_dis, False


def calculate_cover_bonus(
    *,
    grid_data: dict[str, Any],
    positions: dict[str, Any],
    attacker_id: str,
    target_id: str,
    attacker_derived: dict[str, Any],
    is_ranged: bool,
) -> int:
    """Calculate cover bonus and apply Sharpshooter cover bypass for ranged attacks."""
    return calculate_cover_info(
        grid_data=grid_data,
        positions=positions,
        attacker_id=attacker_id,
        target_id=target_id,
        attacker_derived=attacker_derived,
        is_ranged=is_ranged,
    ).bonus


def calculate_cover_info(
    *,
    grid_data: dict[str, Any],
    positions: dict[str, Any],
    attacker_id: str,
    target_id: str,
    attacker_derived: dict[str, Any],
    is_ranged: bool,
) -> CoverInfo:
    """Calculate applied cover and keep the path cells that explain it."""
    attacker_position = positions.get(str(attacker_id))
    target_position = positions.get(str(target_id))
    if not attacker_position or not target_position:
        return CoverInfo()

    analysis = svc.get_cover_analysis(grid_data, attacker_position, target_position)
    raw_bonus = int(analysis.get("bonus") or 0)
    cells = tuple(analysis.get("cells") or ())
    has_sharpshooter = has_feat_effect(attacker_derived, "Sharpshooter", "sharpshooter")
    if has_sharpshooter and is_ranged and raw_bonus > 0:
        return CoverInfo(bonus=0, raw_bonus=raw_bonus, ignored_by="Sharpshooter", cells=cells)

    return CoverInfo(bonus=raw_bonus, raw_bonus=raw_bonus, cells=cells)


def choose_feat_power_attack(
    *,
    attacker_derived: dict[str, Any],
    target_derived: dict[str, Any],
    cover_bonus: int,
    is_ranged: bool,
) -> FeatPowerAttack:
    """Auto-select GWM/Sharpshooter power attack using the endpoint's existing heuristic."""
    if not is_ranged and has_feat_effect(attacker_derived, "Great Weapon Master", "gwm"):
        equipped_type = attacker_derived.get("equipped_weapon_type", "")
        if "heavy" in str(equipped_type).lower() or "two-handed" in str(equipped_type).lower():
            effective_ac = target_derived.get("ac", 13) + cover_bonus
            attack_bonus = attacker_derived.get("attack_bonus", 3)
            if attack_bonus - 5 + 10 >= effective_ac:
                return FeatPowerAttack(active=True, hit_penalty=5, bonus_damage=10)

    if is_ranged and has_feat_effect(attacker_derived, "Sharpshooter", "sharpshooter"):
        effective_ac = target_derived.get("ac", 13) + cover_bonus
        attack_bonus = attacker_derived.get("ranged_attack_bonus", 3)
        if attack_bonus - 5 + 10 >= effective_ac:
            return FeatPowerAttack(active=True, hit_penalty=5, bonus_damage=10)

    return FeatPowerAttack()

def ranged_spell_close_penalty(caster, opponents, positions, grid, derived, session=None):
    """Only a nearby, aware, capable hostile creature interferes with a ranged roll."""
    from services.combat_source_maneuver_service import _get
    from services.combat_fear_service import can_see_fear_source
    from services.dnd_rules import normalize_conditions
    from services.weapon_bond_service import plane_of
    if has_feat_effect(derived, 'Crossbow Expert', 'crossbow_expert'):
        return False
    origin = (positions or {}).get(str(_get(caster, 'id')))
    if not origin:
        return False
    for opponent in opponents:
        destination = positions.get(str(_get(opponent, 'id')))
        conditions = set(normalize_conditions(_get(opponent, 'conditions', []) or []))
        if (not destination or _get(opponent, 'hp_current', 0) <= 0
                or conditions & {'incapacitated', 'unconscious', 'paralyzed', 'stunned', 'petrified'}
                or plane_of(opponent, session) != plane_of(caster, session)):
            continue
        if (max(abs(origin['x'] - destination['x']), abs(origin['y'] - destination['y'])) <= 1
                and can_see_fear_source(opponent, caster, destination, origin, grid or {})):
            return True
    return False


def build_attack_deriveds(
    *,
    attacker_derived: dict[str, Any],
    target_derived: dict[str, Any],
    cover_bonus: int,
    is_ranged: bool,
    power: FeatPowerAttack,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return modified attacker/target derived dicts for this attack roll."""
    attack_target_derived = dict(target_derived)
    if cover_bonus > 0:
        attack_target_derived["ac"] = target_derived.get("ac", 10) + cover_bonus

    attack_attacker_derived = dict(attacker_derived)
    if power.active:
        bonus_key = "ranged_attack_bonus" if is_ranged else "attack_bonus"
        attack_attacker_derived[bonus_key] = attacker_derived.get(bonus_key, 3) - power.hit_penalty

    return attack_attacker_derived, attack_target_derived


def build_weapon_damage_dice(
    character,
    *,
    is_ranged: bool,
    is_offhand: bool,
    weapon: dict[str, Any] | None = None,
) -> WeaponDamageDice:
    """Build the damage dice expression used by the two-step attack flow."""
    from services.combat_weapon_profile_service import build_weapon_profile
    selected = weapon if weapon is not None else choose_attack_weapon(character.equipment or {}, is_ranged=is_ranged)
    profile = build_weapon_profile(character.derived or {}, selected, is_ranged=is_ranged,
        is_offhand=is_offhand, actor=character)
    return WeaponDamageDice(damage_dice=profile['dice'], hit_die=profile['hit_die'], dmg_mod=profile['modifier'])
