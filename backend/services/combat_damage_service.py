from typing import Iterable, Optional


DAMAGE_TYPE_ALIASES = {
    "acid": "acid",
    "酸液": "acid",
    "酸": "acid",
    "bludgeoning": "bludgeoning",
    "钝击": "bludgeoning",
    "blunt": "bludgeoning",
    "cold": "cold",
    "冰冷": "cold",
    "寒冷": "cold",
    "fire": "fire",
    "火焰": "fire",
    "flame": "fire",
    "force": "force",
    "力场": "force",
    "lightning": "lightning",
    "闪电": "lightning",
    "雷电": "lightning",
    "necrotic": "necrotic",
    "坏死": "necrotic",
    "死灵": "necrotic",
    "piercing": "piercing",
    "穿刺": "piercing",
    "poison": "poison",
    "毒素": "poison",
    "毒": "poison",
    "psychic": "psychic",
    "心灵": "psychic",
    "精神": "psychic",
    "radiant": "radiant",
    "辐射": "radiant",
    "光耀": "radiant",
    "光辉": "radiant",
    "slashing": "slashing",
    "挥砍": "slashing",
    "挥斩": "slashing",
    "切割": "slashing",
    "thunder": "thunder",
    "雷鸣": "thunder",
    "音波": "thunder",
}


def normalize_damage_type(damage_type: str | None) -> str:
    """Return a canonical 5e damage type for English or Chinese labels."""
    value = str(damage_type or "").strip()
    if not value:
        return ""
    return DAMAGE_TYPE_ALIASES.get(value.lower(), DAMAGE_TYPE_ALIASES.get(value, value.lower()))


def _normalized_damage_types(values: Iterable | None) -> set[str]:
    return {
        normalized
        for normalized in (normalize_damage_type(value) for value in (values or []))
        if normalized
    }


def apply_damage(current_hp: int, damage: int, max_hp: int) -> int:
    """计算受击后 HP，不低于 0"""
    return max(0, current_hp - damage)


def apply_heal(current_hp: int, heal: int, max_hp: int) -> int:
    """计算治疗后 HP，不超过最大值"""
    return min(max_hp, current_hp + heal)


def check_combat_over(
    enemies: list[dict],
    player_hp: int,
) -> tuple[bool, Optional[str]]:
    from services.combat_banishment_service import permanently_banished
    from services.world_entity_reconciliation import enemy_is_combatant
    alive_enemies = [e for e in enemies if enemy_is_combatant(e) and not permanently_banished(e)]
    if not alive_enemies:
        return True, "victory"
    return False, None


def apply_damage_with_resistance(
    base_damage: int,
    damage_type: str,
    resistances: list,
    immunities: list,
    vulnerabilities: list = None,
    *,
    magical: bool | None = None,
) -> int:
    immune, resistant, vulnerable = damage_adjustments(damage_type, resistances,
        immunities, vulnerabilities, magical=magical)
    if immune:
        return 0
    if resistant:
        base_damage //= 2
    if vulnerable:
        base_damage *= 2
    return base_damage


def damage_adjustments(damage_type, resistances, immunities, vulnerabilities=None, *, magical=None):
    """Return defenses without rounding, so one hit can group like adjustments."""
    if vulnerabilities is None:
        vulnerabilities = []
    normalized_type = normalize_damage_type(damage_type)
    normalized_immunities = _normalized_damage_types(immunities)
    normalized_vulnerabilities = _normalized_damage_types(vulnerabilities)
    normalized_resistances = _normalized_damage_types(resistances)

    def matches(values):
        return normalized_type in values or 'all' in values or (
            magical is False and f'nonmagical_{normalized_type}' in values)
    return matches(normalized_immunities), matches(normalized_resistances), matches(normalized_vulnerabilities)
