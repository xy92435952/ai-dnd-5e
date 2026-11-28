"""Dice rolling and DnD check/attack helpers."""

import random
from collections.abc import Callable

from services.dnd_data import SKILL_ABILITY_MAP
from services.dnd_character_rules import (
    get_ability_check_disadvantage_reasons,
    get_saving_throw_auto_fail_reasons,
    get_saving_throw_disadvantage_reasons,
    normalize_condition,
)

ATTACK_SAVE_BONUS_CONDITIONS = frozenset({"bless", "blessed"})
ATTACK_SAVE_PENALTY_CONDITIONS = frozenset({"bane", "baned"})
SAVE_BONUS_CONDITIONS = frozenset({"resistance", "resistant"})
ABILITY_CHECK_BONUS_CONDITIONS = frozenset({"guidance", "guided"})


def _ability_score_modifier(character: dict, ability: str) -> int:
    scores = character.get("ability_scores") or {}
    try:
        return (int(scores.get(ability, 10) or 10) - 10) // 2
    except (TypeError, ValueError):
        return 0


def _condition_tokens(character: dict | object | None) -> set[str]:
    if not character:
        return set()
    if isinstance(character, dict):
        conditions = character.get("conditions") or []
    else:
        conditions = getattr(character, "conditions", None) or []
    return {
        normalize_condition(condition)
        for condition in conditions
        if condition
    }


def _roll_condition_modifier(
    character: dict | object | None,
    *,
    include_attack_save: bool = False,
    include_save: bool = False,
    include_ability_check: bool = False,
    modifier_roller: Callable[[str], dict] | None = None,
) -> tuple[int, list[dict]]:
    conditions = _condition_tokens(character)
    roller = modifier_roller or roll_dice
    total = 0
    modifiers: list[dict] = []

    def add_modifier(source: str, sign: int) -> None:
        nonlocal total
        roll = roller("1d4")
        value = int(roll.get("total", 0) or 0) * sign
        total += value
        modifiers.append({
            "source": source,
            "notation": "1d4",
            "roll": roll,
            "value": value,
        })

    if include_attack_save:
        if conditions & ATTACK_SAVE_BONUS_CONDITIONS:
            add_modifier("Bless", 1)
        if conditions & ATTACK_SAVE_PENALTY_CONDITIONS:
            add_modifier("Bane", -1)

    if include_save and conditions & SAVE_BONUS_CONDITIONS:
        add_modifier("Resistance", 1)

    if include_ability_check and conditions & ABILITY_CHECK_BONUS_CONDITIONS:
        add_modifier("Guidance", 1)

    return total, modifiers


def roll_dice(notation: str) -> dict:
    """
    解析并掷骰子
    支持格式: 1d20, 2d6+3, 1d8-1, d20 (默认1个)
    返回 {rolls, bonus, total, notation}
    """
    import re
    notation = notation.strip().lower().replace(" ", "")
    pattern = r"^(\d*)d(\d+)([+-]\d+)?$"
    match = re.match(pattern, notation)
    if not match:
        try:
            val = int(notation)
            return {"rolls": [val], "bonus": 0, "total": val, "notation": notation}
        except ValueError:
            pass

        term_matches = list(re.finditer(r"([+-]?)(?:(\d*)d(\d+)|(\d+))", notation))
        if term_matches and "".join(term.group(0) for term in term_matches) == notation:
            rolls: list[int] = []
            parts = []
            total = 0
            bonus = 0
            for term in term_matches:
                sign = -1 if term.group(1) == "-" else 1
                if term.group(3):
                    count = int(term.group(2)) if term.group(2) else 1
                    sides = int(term.group(3))
                    term_rolls = [random.randint(1, sides) for _ in range(count)]
                    term_total = sum(term_rolls) * sign
                    rolls.extend(term_rolls)
                    total += term_total
                    parts.append({
                        "notation": f"{'-' if sign < 0 else ''}{count}d{sides}",
                        "rolls": term_rolls,
                        "total": term_total,
                    })
                else:
                    value = int(term.group(4)) * sign
                    bonus += value
                    total += value
                    parts.append({"notation": str(value), "rolls": [], "total": value})
            return {
                "rolls": rolls,
                "bonus": bonus,
                "total": max(0, total),
                "notation": notation,
                "parts": parts,
                "is_crit": False,
                "is_fumble": False,
            }
        return {"rolls": [0], "bonus": 0, "total": 0, "notation": notation}

    count  = int(match.group(1)) if match.group(1) else 1
    sides  = int(match.group(2))
    bonus  = int(match.group(3) or "+0")
    rolls  = [random.randint(1, sides) for _ in range(count)]
    total  = sum(rolls) + bonus

    return {
        "rolls":    rolls,
        "bonus":    bonus,
        "total":    max(0, total),
        "notation": notation,
        "is_crit":   len(rolls) == 1 and sides == 20 and rolls[0] == 20,
        "is_fumble": len(rolls) == 1 and sides == 20 and rolls[0] == 1,
    }


def roll_dice_gwf(notation: str) -> dict:
    """
    Great Weapon Fighting: 伤害骰掷出 1 或 2 时可以重掷（取重掷结果）。
    仅对伤害骰本身生效，不影响 bonus 修正值。
    """
    result = roll_dice(notation)
    import re
    match = re.match(r"^(\d*)d(\d+)([+-]\d+)?$", notation.strip().lower())
    if not match:
        return result
    return reroll_low_weapon_dice(result, int(match.group(2)))


def reroll_low_weapon_dice(result, sides):
    """Reroll each original 1/2 once and retain an auditable dice history."""
    result = {**result}
    original = list(result['rolls'])
    new_rolls = []
    rerolls = []
    for index, r in enumerate(original):
        if r <= 2:
            new_r = random.randint(1, sides)
            new_rolls.append(new_r)
            rerolls.append({'index': index, 'original': r, 'result': new_r})
        else:
            new_rolls.append(r)
    if rerolls:
        result["rolls"] = new_rolls
        result["total"] = max(0, sum(new_rolls) + result["bonus"])
        result["gwf_rerolled"] = True
        result['gwf_original_rolls'] = original
        result['gwf_rerolls'] = rerolls
    return result


def roll_advantage(notation: str = "1d20") -> dict:
    """掷骰取高（优势）"""
    r1, r2 = roll_dice(notation), roll_dice(notation)
    chosen = r1 if r1["total"] >= r2["total"] else r2
    return {**chosen, "advantage": True, "raw_rolls": [r1["total"], r2["total"]], "other_roll": (r2 if chosen is r1 else r1)["total"]}


def roll_disadvantage(notation: str = "1d20") -> dict:
    """掷骰取低（劣势）"""
    r1, r2 = roll_dice(notation), roll_dice(notation)
    chosen = r1 if r1["total"] <= r2["total"] else r2
    return {**chosen, "disadvantage": True, "raw_rolls": [r1["total"], r2["total"]], "other_roll": (r2 if chosen is r1 else r1)["total"]}


def armor_class_against_attack(base_ac: int, conditions: list[str] | None) -> int:
    """Include active conditions in the AC used by actual and previewed attacks."""
    active = {normalize_condition(condition) for condition in (conditions or [])}
    return base_ac + (5 if "shield_spell" in active else 0) - (2 if "slowed" in active else 0)


def roll_attack(
    attacker: dict,
    target: dict,
    is_ranged: bool = False,
    advantage: bool = False,
    disadvantage: bool = False,
    crit_threshold: int = 20,
    d20_roller: Callable[[str], dict] | None = None,
    modifier_roller: Callable[[str], dict] | None = None,
) -> dict:
    """
    标准攻击流程（支持优势/劣势）
    attacker/target 需要含 derived 字段
    """
    derived  = attacker.get("derived", {})
    atk_bonus = derived.get("ranged_attack_bonus" if is_ranged else "attack_bonus", 3)
    target_ac = armor_class_against_attack(target.get("derived", {}).get("ac", 13), target.get("conditions"))

    if advantage and not disadvantage:
        d20_result = roll_advantage("1d20")
    elif disadvantage and not advantage:
        d20_result = roll_disadvantage("1d20")
    else:
        roller = d20_roller or roll_dice
        d20_result = roller("1d20")

    d20          = d20_result["rolls"][0]
    condition_modifier, roll_modifiers = _roll_condition_modifier(
        attacker,
        include_attack_save=True,
        modifier_roller=modifier_roller,
    )
    attack_total = d20 + atk_bonus + condition_modifier
    is_crit      = d20 >= crit_threshold
    is_fumble    = d20 == 1
    hit          = (not is_fumble) and (is_crit or attack_total >= target_ac)

    return {
        **({
            "d20_rolls": d20_result.get("raw_rolls", [d20, d20_result["other_roll"]]),
            "selected_d20": d20,
            "other_roll": d20_result["other_roll"],
            "d20_selection": "advantage" if advantage else "disadvantage",
        } if "other_roll" in d20_result else {}),
        "d20":          d20,
        "attack_bonus": atk_bonus,
        "condition_modifier": condition_modifier,
        "roll_modifiers": roll_modifiers,
        "attack_total": attack_total,
        "target_ac":    target_ac,
        "hit":          hit,
        "is_crit":      is_crit,
        "is_fumble":    is_fumble,
    }


def roll_saving_throw(
    character: dict,
    ability: str,
    dc: int,
    advantage: bool = False,
    disadvantage: bool = False,
    d20_roller: Callable[[str], dict] | None = None,
    modifier_roller: Callable[[str], dict] | None = None,
) -> dict:
    """
    豁免检定
    ability: "str"/"dex"/"con"/"int"/"wis"/"cha"
    """
    auto_fail_reasons = get_saving_throw_auto_fail_reasons(character, ability)
    disadvantage_reasons = get_saving_throw_disadvantage_reasons(character, ability)
    exhaustion_disadvantage = "exhaustion" in disadvantage_reasons
    disadvantage = disadvantage or bool(disadvantage_reasons)
    derived    = character.get("derived", {})
    saves      = derived.get("saving_throws", {})
    total_mod  = saves.get(
        ability,
        derived.get("ability_modifiers", {}).get(
            ability,
            _ability_score_modifier(character, ability),
        ),
    )

    if advantage and not disadvantage:
        d20_result = roll_advantage("1d20")
    elif disadvantage and not advantage:
        d20_result = roll_disadvantage("1d20")
    else:
        roller = d20_roller or roll_dice
        d20_result = roller("1d20")

    d20   = d20_result["rolls"][0]
    condition_modifier, roll_modifiers = _roll_condition_modifier(
        character,
        include_attack_save=True,
        include_save=True,
        modifier_roller=modifier_roller,
    )
    if ability == "dex" and "slowed" in _condition_tokens(character):
        condition_modifier -= 2
    total = d20 + total_mod + condition_modifier
    auto_failed = bool(auto_fail_reasons)

    return {
        "ability":  ability,
        "d20":      d20,
        "other_roll": d20_result.get("other_roll"),
        "modifier": total_mod,
        "condition_modifier": condition_modifier,
        "roll_modifiers": roll_modifiers,
        "total":    total,
        "dc":       dc,
        "success":  False if auto_failed else total >= dc,
        "advantage": bool(advantage and not disadvantage),
        "disadvantage": bool(disadvantage and not advantage),
        "exhaustion_disadvantage": exhaustion_disadvantage,
        "condition_disadvantage_reasons": [
            reason for reason in disadvantage_reasons if reason != "exhaustion"
        ],
        "auto_fail": auto_failed,
        "auto_fail_reasons": auto_fail_reasons,
    }


def roll_skill_check(
    character: dict,
    skill: str,
    dc: int,
    advantage: bool = False,
    disadvantage: bool = False,
    d20_roller: Callable[[str], dict] | None = None,
    modifier_roller: Callable[[str], dict] | None = None,
    ability_override: str | None = None,
) -> dict:
    """
    技能检定（正确检查角色是否熟练该技能）
    """
    from services.skill_names import normalize_skill_name
    canonical_skill = normalize_skill_name(skill)
    derived  = character.get("derived", {})
    prof     = derived.get("proficiency_bonus", 2)
    mods     = derived.get("ability_modifiers", {})
    ability  = SKILL_ABILITY_MAP.get(canonical_skill, canonical_skill if canonical_skill in {"str", "dex", "con", "int", "wis", "cha"} else "wis")
    if ability_override in {"str", "dex", "con", "int", "wis", "cha"}:
        ability = ability_override
    disadvantage_reasons = get_ability_check_disadvantage_reasons(character, ability)
    exhaustion_disadvantage = "exhaustion" in disadvantage_reasons
    disadvantage = disadvantage or bool(disadvantage_reasons)
    mod      = mods.get(ability, _ability_score_modifier(character, ability))

    # 检查实际熟练（必须在角色数据里有 proficient_skills）
    proficient_skills = character.get("proficient_skills", [])
    is_proficient     = canonical_skill in {normalize_skill_name(name) for name in proficient_skills}
    from services.dnd_subclass_effects import refresh_subclass_derived
    effects = refresh_subclass_derived(character, derived).get('subclass_effects', {})
    athlete_bonus = effects.get('remarkable_athlete_bonus', 0) if ability in {'str', 'dex', 'con'} and not is_proficient else 0
    total_mod         = mod + (prof if is_proficient else athlete_bonus)

    if advantage and not disadvantage:
        d20_result = roll_advantage("1d20")
    elif disadvantage and not advantage:
        d20_result = roll_disadvantage("1d20")
    else:
        roller = d20_roller or roll_dice
        d20_result = roller("1d20")

    d20   = d20_result["rolls"][0]
    condition_modifier, roll_modifiers = _roll_condition_modifier(
        character,
        include_ability_check=True,
        modifier_roller=modifier_roller,
    )
    total = d20 + total_mod + condition_modifier

    return {
        "skill":      skill,
        "ability":    ability,
        "d20":        d20,
        "other_roll": d20_result.get("other_roll"),
        "modifier":   total_mod,
        "condition_modifier": condition_modifier,
        "roll_modifiers": roll_modifiers,
        "total":      total,
        "dc":         dc,
        "success":    total >= dc,
        "proficient": is_proficient,
        "remarkable_athlete_bonus": athlete_bonus,
        "advantage": bool(advantage and not disadvantage),
        "disadvantage": bool(disadvantage and not advantage),
        "exhaustion_disadvantage": exhaustion_disadvantage,
        "condition_disadvantage_reasons": [
            reason for reason in disadvantage_reasons if reason != "exhaustion"
        ],
    }


def roll_initiative(characters: list[dict]) -> list[dict]:
    """为所有战斗参与者掷先攻，返回排序后的列表"""
    results = []
    for char in characters:
        dex_mod    = char.get("derived", {}).get("ability_modifiers", {}).get("dex", 0)
        init_mod   = char.get("initiative", char.get("derived", {}).get("initiative", dex_mod))
        from services.armor_proficiency_service import ARMOR_ROLL_REASON, armor_roll_disadvantage
        armor_penalty = armor_roll_disadvantage(char, 'dex')
        d20 = random.randint(1, 20)
        other = random.randint(1, 20) if armor_penalty else None
        rolls = [d20, other] if armor_penalty else [d20]
        if armor_penalty:
            d20 = min(rolls)
        initiative = d20 + init_mod
        results.append({
            **({'d20_rolls': rolls, 'disadvantage': True,
                'disadvantage_sources': [ARMOR_ROLL_REASON]} if armor_penalty else {}),
            "character_id": char.get("id"),
            "name":         char.get("name"),
            "initiative":   initiative,
            "d20":          d20,
            "dex_mod":      dex_mod,
            "is_player":    char.get("is_player", False),
            "is_enemy":     char.get("is_enemy", False),
        })
    # 先攻高者先行，同值时玩家优先
    results.sort(key=lambda x: (x["initiative"], x["is_player"]), reverse=True)
    return results
