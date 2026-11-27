import re
from typing import Any

from services.dnd_dice import armor_class_against_attack


ACTION_PREDICTION_MAP = {
    "atk": {"dice": "1d8", "avg": 4.5, "type": "切割", "ability": "str"},
    "smite": {"dice": "1d8+2d8", "avg": 13.5, "type": "光耀", "ability": "str"},
    "sneak": {"dice": "1d6", "avg": 3.5, "type": "切割", "ability": "dex"},
    "firebolt": {"dice": "1d10", "avg": 5.5, "type": "火焰", "ability": None},
    "sacred_flame": {"dice": "1d8", "avg": 4.5, "type": "光耀", "ability": None},
    "shove": {"dice": "—", "avg": 0.0, "type": "力量对抗", "ability": None},
}


def weapon_damage_average(expression, flat_bonus=0, *, great_weapon_fighting=False, critical=False):
    """Mean of the same weapon dice, including one reroll and the zero floor."""
    match = re.fullmatch(r'(\d+)d(\d+)([+-]\d+)?', expression)
    if not match:
        return max(0, int(expression) + flat_bonus)
    count, sides = int(match[1]) * (2 if critical else 1), int(match[2])
    modifier = int(match[3] or 0) + flat_bonus
    mean = (sides + 1) / 2 + ((sides - 2) / sides if great_weapon_fighting else 0)
    if modifier >= -count:
        return count * mean + modifier
    # Only the lower tail needs enumeration when a negative modifier can clamp
    # the sum. Track sums below -modifier; all higher sums keep their raw mean.
    distribution = {0: 1.0}
    for _ in range(count):
        updated = {}
        for total, probability in distribution.items():
            for value in range(1, min(sides, -modifier - total - 1) + 1):
                weight = (2 / sides**2 + (1 / sides if value > 2 else 0)) if great_weapon_fighting else 1 / sides
                updated[total + value] = updated.get(total + value, 0) + probability * weight
        distribution = updated
    return count * mean + modifier + sum(-(total + modifier) * p for total, p in distribution.items())


def get_damage_range(damage_dice: str, flat_bonus: int = 0) -> tuple[int, int]:
    notation = str(damage_dice or "").strip().lower().replace(" ", "")
    if not notation or notation == "—":
        return 0, max(0, flat_bonus)

    term_matches = list(re.finditer(r"([+-]?)(?:(\d*)d(\d+)|(\d+))", notation))
    if not term_matches or "".join(term.group(0) for term in term_matches) != notation:
        try:
            value = int(notation)
        except ValueError:
            return max(0, flat_bonus), max(0, flat_bonus)
        total = value + flat_bonus
        return max(0, total), max(0, total)

    minimum = flat_bonus
    maximum = flat_bonus
    for term in term_matches:
        sign = -1 if term.group(1) == "-" else 1
        if term.group(3):
            count = int(term.group(2)) if term.group(2) else 1
            sides = int(term.group(3))
            if sign > 0:
                minimum += count
                maximum += count * sides
            else:
                minimum -= count * sides
                maximum -= count
        else:
            value = int(term.group(4)) * sign
            minimum += value
            maximum += value

    return max(0, minimum), max(0, maximum)


def calculate_hit_and_crit_rate(
    *,
    target_ac: int,
    attack_bonus: int,
    attack_advantage: bool,
    attack_disadvantage: bool,
    defense_advantage: bool,
    defense_disadvantage: bool,
) -> tuple[float, float, bool, bool]:
    threshold = target_ac - attack_bonus
    if threshold <= 2:
        base_hit = 0.95
    elif threshold >= 20:
        base_hit = 0.05
    else:
        base_hit = max(0.05, min(0.95, (21 - threshold) / 20.0))

    final_advantage = (attack_advantage or defense_advantage) and not (
        attack_disadvantage or defense_disadvantage
    )
    final_disadvantage = (attack_disadvantage or defense_disadvantage) and not (
        attack_advantage or defense_advantage
    )

    if final_advantage:
        hit_rate = 1 - (1 - base_hit) ** 2
        crit_rate = 1 - (19 / 20) ** 2
    elif final_disadvantage:
        hit_rate = base_hit ** 2
        crit_rate = (1 / 20) ** 2
    else:
        hit_rate = base_hit
        crit_rate = 1 / 20

    return hit_rate, crit_rate, final_advantage, final_disadvantage


def build_combat_prediction(
    *,
    attacker_derived: dict[str, Any],
    attacker_conditions: list[str],
    target: dict[str, Any],
    action_key: str,
    is_ranged: bool,
    attack_modifiers: tuple[bool, bool],
    defense_modifiers: tuple[bool, bool],
    target_conditions: list[str] | None = None,
    attack_modifier_sources: tuple[list[str], list[str]] | None = None,
    defense_modifier_sources: tuple[list[str], list[str]] | None = None,
    cover_bonus: int = 0,
    cover_detail: dict[str, Any] | None = None,
    weapon_profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cover_bonus = max(0, int(cover_bonus or 0))
    effective_target_ac = armor_class_against_attack(int(target["ac"] or 10), target_conditions) + cover_bonus
    if is_ranged:
        attack_bonus = attacker_derived.get(
            "ranged_attack_bonus",
            attacker_derived.get("attack_bonus", 0),
        )
    else:
        attack_bonus = attacker_derived.get("attack_bonus", 0)

    attack_advantage, attack_disadvantage = attack_modifiers
    defense_advantage, defense_disadvantage = defense_modifiers
    attack_advantage_sources, attack_disadvantage_sources = _resolve_modifier_sources(
        attack_modifier_sources,
        attack_modifiers,
        "attacker state",
        "attacker state",
    )
    defense_advantage_sources, defense_disadvantage_sources = _resolve_modifier_sources(
        defense_modifier_sources,
        defense_modifiers,
        "target state",
        "target state",
    )
    advantage_sources = [*attack_advantage_sources, *defense_advantage_sources]
    disadvantage_sources = [*attack_disadvantage_sources, *defense_disadvantage_sources]
    hit_rate, crit_rate, final_advantage, final_disadvantage = calculate_hit_and_crit_rate(
        target_ac=effective_target_ac,
        attack_bonus=attack_bonus,
        attack_advantage=attack_advantage,
        attack_disadvantage=attack_disadvantage,
        defense_advantage=defense_advantage,
        defense_disadvantage=defense_disadvantage,
    )

    info = ACTION_PREDICTION_MAP.get(action_key, ACTION_PREDICTION_MAP["atk"])
    ability_bonus = 0
    if info["ability"]:
        ability_bonus = attacker_derived.get("ability_modifiers", {}).get(info["ability"], 0)

    damage_average = info["avg"] + ability_bonus
    damage_min, damage_max = get_damage_range(info["dice"], ability_bonus)
    expected_damage = round(hit_rate * damage_average + crit_rate * info["avg"], 1)
    if weapon_profile is not None:
        # Same selected-weapon expression as attack preparation, without spending
        # ammunition or rolling dice. Later hit effects are deliberately excluded.
        dueling_bonus = weapon_profile.get('dueling_bonus', 0)
        damage_min, damage_max = get_damage_range(weapon_profile["dice"], dueling_bonus)
        damage_average = weapon_damage_average(weapon_profile['dice'], dueling_bonus,
            great_weapon_fighting=weapon_profile.get('great_weapon_fighting', False))
        critical_average = weapon_damage_average(weapon_profile['dice'], dueling_bonus,
            great_weapon_fighting=weapon_profile.get('great_weapon_fighting', False), critical=True)
        expected_damage = round((hit_rate - crit_rate) * damage_average + crit_rate * critical_average, 1)
        damage_types = {"slashing": "切割", "piercing": "穿刺", "bludgeoning": "钝击"}
        expression = weapon_profile['dice']
        if dueling_bonus:
            base_dice = re.match(r'\d+d\d+', expression).group()
            expression = f"{base_dice}{weapon_profile['modifier'] + dueling_bonus:+}"
        info = {**info, "dice": expression,
                "type": damage_types.get(weapon_profile["type"], weapon_profile["type"])}

    modifiers = []
    if final_advantage:
        modifiers.append("优势")
    if final_disadvantage:
        modifiers.append("劣势")
    if is_ranged:
        modifiers.append("远程")
    if cover_bonus >= 5:
        modifiers.append("四分之三掩护")
    elif cover_bonus >= 2:
        modifiers.append("半掩护")
    if attack_advantage and not attack_disadvantage:
        modifiers.append("攻击者状态+")
    if defense_advantage and not defense_disadvantage:
        modifiers.append("目标状态+")

    return {
        **({"weapon_name": weapon_profile["name"],
            "dueling_bonus": weapon_profile.get('dueling_bonus', 0),
            "weapon_grip": weapon_profile.get('grip'),
            "great_weapon_fighting": weapon_profile.get('great_weapon_fighting', False),
            "preview_note": "基础武器预览；额外伤害、目标抗性和反应以实际结算为准"} if weapon_profile else {}),
        "target": {
            "name": target["name"],
            "hp": target["hp"],
            "hp_max": target["hp_max"],
            "ac": target["ac"],
        },
        "hit_rate": round(hit_rate, 2),
        "crit_rate": round(crit_rate, 3),
        "expected_damage": expected_damage,
        "damage_min": damage_min,
        "damage_max": damage_max,
        "damage_dice": info["dice"],
        "damage_type": info["type"],
        "attack_bonus": attack_bonus,
        "target_ac": int(target["ac"] or 10),
        "effective_target_ac": effective_target_ac,
        "cover_bonus": cover_bonus,
        "cover_detail": cover_detail,
        "advantage": final_advantage,
        "disadvantage": final_disadvantage,
        "advantage_sources": advantage_sources,
        "disadvantage_sources": disadvantage_sources,
        "modifiers": modifiers,
    }


def _resolve_modifier_sources(
    sources: tuple[list[str], list[str]] | None,
    flags: tuple[bool, bool],
    advantage_fallback: str,
    disadvantage_fallback: str,
) -> tuple[list[str], list[str]]:
    advantage_sources = list(sources[0] if sources else [])
    disadvantage_sources = list(sources[1] if sources else [])
    if flags[0] and not advantage_sources:
        advantage_sources.append(advantage_fallback)
    if flags[1] and not disadvantage_sources:
        disadvantage_sources.append(disadvantage_fallback)
    return advantage_sources, disadvantage_sources
