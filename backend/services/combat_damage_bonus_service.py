from dataclasses import dataclass
from typing import Any, Callable


from services.dnd_rules import roll_dice


@dataclass(frozen=True)
class PendingDamageRoll:
    damage_dice_expr: str
    damage_roll_result: dict[str, Any]
    damage_rolls: list[int]
    damage: int
    crit_extra: int


@dataclass(frozen=True)
class ExtraDamageRoll:
    total: int
    base_total: int
    crit_extra: int


@dataclass(frozen=True)
class DamageExtraResult:
    damage: int
    extra_damage_notes: list[str]
    sneak_attack_applied: bool = False
    sneak_attack_damage: int = 0
    sneak_attack_dice: str = ""
    damage_before_resistance: int | None = None
    damage_after_resistance: int | None = None
    resistance_applied: bool = False
    resistance_sources: tuple[str, ...] = ()
    damage_components: tuple[dict[str, Any], ...] = ()


SUSTAINED_DAMAGE_EFFECTS = (
    {
        "note": "Hex",
        "concentration_names": {"Hex", "诡异诅咒", "妖术"},
        "target_conditions": {"hexed"},
        "dice": "1d6",
        "damage_type": "necrotic",
    },
    {
        "note": "Hunter's Mark",
        "concentration_names": {"Hunter's Mark", "猎手印记"},
        "target_conditions": {"hunters_marked"},
        "dice": "1d6",
        "damage_type": None,
    },
    {
        "note": "Divine Favor",
        "concentration_names": {"Divine Favor", "天界印记"},
        "target_conditions": set(),
        "dice": "1d4",
        "damage_type": "radiant",
    },
)


def _normalize_effect_token(value: str | None) -> str:
    return str(value or "").strip().lower().replace(" ", "_").replace("-", "_").replace("'", "")


def _concentration_matches(active: str | None, names: set[str]) -> bool:
    active_key = _normalize_effect_token(active)
    return bool(active_key) and active_key in {_normalize_effect_token(name) for name in names}


def roll_extra_damage_dice(
    dice_expr: str,
    *,
    is_crit: bool = False,
    roll_dice_func: Callable[[str], dict[str, Any]] | None = None,
) -> ExtraDamageRoll:
    """Roll attack rider dice, adding one more dice roll on a critical hit."""
    dice = roll_dice_func or roll_dice
    base_roll = dice(dice_expr)
    base_total = int(base_roll.get("total", 0) or 0)
    crit_extra = 0
    if is_crit:
        crit_roll = dice(dice_expr)
        crit_extra = int(crit_roll.get("total", 0) or 0)
    return ExtraDamageRoll(
        total=base_total + crit_extra,
        base_total=base_total,
        crit_extra=crit_extra,
    )


def _apply_extra_damage_resistance(
    *,
    raw_damage: int,
    damage_type: str | None,
    target_id: str,
    target_is_enemy: bool,
    enemies: list[dict[str, Any]],
    apply_damage_with_resistance: Callable[[int, str, list, list, list], int],
) -> int:
    if not target_is_enemy or not damage_type:
        return raw_damage

    enemy_data = next((enemy for enemy in enemies if enemy["id"] == target_id), {})
    return apply_damage_with_resistance(
        raw_damage,
        damage_type,
        enemy_data.get("resistances", []),
        enemy_data.get("immunities", []),
        enemy_data.get("vulnerabilities", []),
    )


def apply_sustained_damage_effects(
    *,
    damage: int,
    extra_damage_notes: list[str],
    attacker_concentration: str | None,
    target_conditions: list[str] | None,
    target_id: str,
    target_is_enemy: bool,
    enemies: list[dict[str, Any]],
    weapon_damage_type: str,
    apply_damage_with_resistance: Callable[[int, str, list, list, list], int],
    roll_dice_func: Callable[[str], dict[str, Any]] | None = None,
    is_crit: bool = False,
    weapon_magical: bool | None = None,
    attacker_id: str | None = None,
    sustained_context: dict[str, Any] | None = None,
) -> DamageExtraResult:
    """Apply concentration-based on-hit damage such as Hex and Divine Favor."""
    from services.combat_sustained_source_service import context_allows_mark, read_sustained_damage_context
    saved_context = read_sustained_damage_context(sustained_context, attacker_id=attacker_id, target_id=target_id)
    if sustained_context is not None:
        attacker_concentration = saved_context['attacker_concentration'] if saved_context is not None else None
    notes = list(extra_damage_notes)
    components = [{"damage": damage, "damage_type": weapon_damage_type, "magical": weapon_magical}]
    target_condition_keys = {
        _normalize_effect_token(condition)
        for condition in (target_conditions or [])
    }

    for effect in SUSTAINED_DAMAGE_EFFECTS:
        if not _concentration_matches(attacker_concentration, effect["concentration_names"]):
            continue
        required_conditions = {
            _normalize_effect_token(condition)
            for condition in effect["target_conditions"]
        }
        if required_conditions and not (required_conditions & target_condition_keys):
            continue
        if required_conditions and not context_allows_mark(
            saved_context, attacker_id=attacker_id, target_id=target_id, spell_name=effect['note']
        ):
            continue

        roll = roll_extra_damage_dice(
            effect["dice"],
            is_crit=is_crit,
            roll_dice_func=roll_dice_func,
        )
        raw_extra = roll.total
        damage_type = effect["damage_type"] or weapon_damage_type
        applied_extra = _apply_extra_damage_resistance(
            raw_damage=raw_extra,
            damage_type=damage_type,
            target_id=target_id,
            target_is_enemy=target_is_enemy,
            enemies=enemies,
            apply_damage_with_resistance=apply_damage_with_resistance,
        )
        damage += applied_extra
        components.append({"damage": applied_extra, "damage_type": damage_type, "magical": True})
        if applied_extra == raw_extra:
            notes.append(f"{effect['note']}+{applied_extra}")
        else:
            notes.append(f"{effect['note']}+{applied_extra}({raw_extra})")

    return DamageExtraResult(damage=damage, extra_damage_notes=notes, damage_components=tuple(components))


def apply_absorb_elements_damage_rider(
    *,
    attacker: Any | None,
    damage: int,
    extra_damage_notes: list[str],
    is_ranged: bool,
    target_id: str,
    target_is_enemy: bool,
    enemies: list[dict[str, Any]],
    apply_damage_with_resistance: Callable[[int, str, list, list, list], int],
    roll_dice_func: Callable[[str], dict[str, Any]] | None = None,
    is_crit: bool = False,
    consume: bool = True,
    combat=None,
) -> DamageExtraResult:
    """Apply the first melee hit rider only during the caster's next turn."""
    if not attacker or is_ranged:
        return DamageExtraResult(damage=damage, extra_damage_notes=list(extra_damage_notes))

    from services.combat_absorb_elements_service import eligible_absorb_rider, consume_absorb_rider
    absorb = eligible_absorb_rider(attacker, combat)
    if not isinstance(absorb, dict):
        return DamageExtraResult(damage=damage, extra_damage_notes=list(extra_damage_notes))

    damage_type = str(absorb.get("damage_type") or "")
    dice_expr = str(absorb.get("damage_dice") or "1d6")
    roll = roll_extra_damage_dice(
        dice_expr,
        is_crit=is_crit,
        roll_dice_func=roll_dice_func,
    )
    raw_extra = roll.total
    applied_extra = _apply_extra_damage_resistance(
        raw_damage=raw_extra,
        damage_type=damage_type,
        target_id=target_id,
        target_is_enemy=target_is_enemy,
        enemies=enemies,
        apply_damage_with_resistance=apply_damage_with_resistance,
    )

    notes = list(extra_damage_notes)
    if applied_extra == raw_extra:
        notes.append(f"Absorb Elements+{applied_extra} {damage_type}")
    else:
        notes.append(f"Absorb Elements+{applied_extra}({raw_extra}) {damage_type}")

    if consume:
        consume_absorb_rider(attacker, absorb)

    return DamageExtraResult(
        damage=damage + applied_extra,
        extra_damage_notes=notes,
        # Only this rider: callers can append it to an already typed base hit.
        damage_components=({'damage': applied_extra, 'damage_type': damage_type, 'magical': True},),
    )


def roll_pending_damage(
    *,
    hit_die: int,
    dmg_mod: int,
    is_crit: bool,
    damage_values: list[int] | None = None,
    damage_dice: str | None = None,
    great_weapon_fighting: bool = False,
) -> PendingDamageRoll:
    """Roll the saved weapon dice, then all its dice again on a critical hit.

    damage_values is a trusted internal test seam, never an HTTP input.
    """
    import re
    if re.fullmatch(r'\d+', str(damage_dice or '').strip()):
        # Ordinary unarmed strikes have flat damage, including on a critical.
        value = int(damage_dice)
        return PendingDamageRoll(damage_dice_expr=str(value),
            damage_roll_result={'rolls': [], 'bonus': value, 'total': value, 'notation': str(value)},
            damage_rolls=[], damage=value, crit_extra=0)
    dice_match = re.match(r"^(\d*)d(\d+)", (damage_dice or "").strip().lower())
    count = max(1, int(dice_match.group(1) or 1)) if dice_match else 1
    sides = int(dice_match.group(2)) if dice_match else hit_die
    base_dice = f"{count}d{sides}"
    damage_dice_expr = f"{base_dice}{dmg_mod:+}"
    damage_roll_result = roll_dice(damage_dice_expr)
    damage = damage_roll_result["total"]
    damage_rolls = damage_roll_result.get("rolls", [])

    if damage_values:
        damage_rolls = damage_values
        damage_roll_result["rolls"] = damage_values
        damage_roll_result["total"] = sum(damage_values) + dmg_mod
        damage = damage_roll_result["total"]

    if great_weapon_fighting:
        from services.dnd_dice import reroll_low_weapon_dice
        damage_roll_result = reroll_low_weapon_dice(damage_roll_result, sides)
        damage_rolls = damage_roll_result['rolls']
        damage = damage_roll_result['total']

    crit_extra = 0
    if is_crit:
        extra = roll_dice(base_dice)
        if great_weapon_fighting:
            extra = reroll_low_weapon_dice(extra, sides)
            damage_roll_result['critical_gwf_rerolls'] = extra.get('gwf_rerolls', [])
            damage_roll_result['critical_gwf_original_rolls'] = extra.get('gwf_original_rolls', extra['rolls'])
        crit_extra = extra["total"]
        damage_roll_result["critical_rolls"] = extra.get("rolls", [])
        damage = max(0, sum(damage_rolls) + dmg_mod + crit_extra)

    return PendingDamageRoll(
        damage_dice_expr=damage_dice_expr,
        damage_roll_result=damage_roll_result,
        damage_rolls=damage_rolls,
        damage=damage,
        crit_extra=crit_extra,
    )


def apply_basic_damage_bonuses(
    *,
    base_damage: int,
    pending: dict[str, Any],
    attacker_derived: dict[str, Any],
    level: int,
    is_ranged: bool,
    get_rage_bonus: Callable[[int], int],
):
    """Apply feat, dueling, and rage bonuses shared by two-step damage resolution."""
    damage = base_damage
    extra_damage_notes = []

    feat_power_bonus_dmg = pending.get("feat_power_bonus_dmg", 0)
    if pending.get("feat_power_attack") and feat_power_bonus_dmg > 0:
        damage += feat_power_bonus_dmg
        feat_name = "巨武器大师" if not is_ranged else "神射手"
        extra_damage_notes.append(f"{feat_name}+{feat_power_bonus_dmg}")

    # Snapshot eligibility at the attack, before thrown inventory changes.
    # A style flag alone cannot establish the grip of an old pending attack.
    dueling_bonus = (pending.get('weapon_profile') or {}).get('dueling_bonus', 0)
    if dueling_bonus:
        damage += dueling_bonus
        extra_damage_notes.append(f"决斗+{dueling_bonus}")

    rage_bonus = 0
    if pending.get("is_raging") and not is_ranged and (pending.get('weapon_profile') or {}).get('ability', 'str') == 'str':
        rage_bonus = get_rage_bonus(level)
        damage += rage_bonus
        extra_damage_notes.append(f"狂暴+{rage_bonus}")

    return max(0, damage), extra_damage_notes, dueling_bonus, rage_bonus, feat_power_bonus_dmg


def apply_divine_fury(
    *,
    damage: int,
    extra_damage_notes: list[str],
    pending: dict[str, Any],
    subclass_effects: dict[str, Any],
    level: int,
    turn_state: dict[str, Any],
    is_crit: bool = False,
) -> DamageExtraResult:
    notes = list(extra_damage_notes)
    if pending.get("is_raging") and subclass_effects.get("divine_fury"):
        if turn_state.get("attacks_made", 1) <= 1:
            fury_roll = roll_dice(f"1d6+{level // 2}")
            if is_crit:
                crit_roll = roll_dice("1d6")
                fury_roll = {"total": fury_roll["total"] + crit_roll["total"]}
            damage += fury_roll["total"]
            notes.append(f"神圣狂怒+{fury_roll['total']}")

    return DamageExtraResult(damage=damage, extra_damage_notes=notes)


def apply_sneak_attack(
    *,
    damage: int,
    extra_damage_notes: list[str],
    attacker_class: str,
    level: int,
    pending: dict[str, Any],
    subclass_effects: dict[str, Any],
    turn_state: dict[str, Any],
    target_id: str,
    attacker_id: str,
    ally_list: list[dict[str, Any]],
    enemies: list[dict[str, Any]],
    positions: dict[str, Any],
    is_crit: bool = False,
    has_ally_adjacent_to: Callable[[str, str, list[dict[str, Any]], dict[str, Any]], bool],
    check_sneak_attack: Callable[..., bool],
    calc_sneak_attack_dice: Callable[[int], int],
) -> DamageExtraResult:
    notes = list(extra_damage_notes)
    if attacker_class != "Rogue":
        return DamageExtraResult(damage=damage, extra_damage_notes=notes)

    # The caller combines the saved attack-time eligibility with the persisted
    # battlefield-turn usage. Attack action counters cannot express this rule.
    if pending.get('sneak_attack_available', False):
        dice_count = calc_sneak_attack_dice(level)
        sneak_roll = roll_extra_damage_dice(f"{dice_count}d6", is_crit=is_crit)
        sneak_damage = sneak_roll.total
        sneak_dice = f"{dice_count}d6"
        damage += sneak_damage
        notes.append(f"偷袭{dice_count}d6={sneak_damage}")
        return DamageExtraResult(
            damage=damage,
            extra_damage_notes=notes,
            sneak_attack_applied=True,
            sneak_attack_damage=sneak_damage,
            sneak_attack_dice=sneak_dice,
        )

    return DamageExtraResult(damage=damage, extra_damage_notes=notes)


def apply_target_resistance(
    *,
    damage: int,
    damage_type: str,
    target_id: str,
    target_is_enemy: bool,
    enemies: list[dict[str, Any]],
    apply_damage_with_resistance: Callable[[int, str, list, list, list], int],
) -> int:
    if not target_is_enemy:
        return damage

    enemy_data = next((enemy for enemy in enemies if enemy["id"] == target_id), {})
    return apply_damage_with_resistance(
        damage,
        damage_type,
        enemy_data.get("resistances", []),
        enemy_data.get("immunities", []),
        enemy_data.get("vulnerabilities", []),
    )


def resolve_damage_extras(
    *,
    damage: int,
    extra_damage_notes: list[str],
    pending: dict[str, Any],
    attacker_class: str,
    level: int,
    subclass_effects: dict[str, Any],
    turn_state: dict[str, Any],
    target_id: str,
    attacker_id: str,
    target_is_enemy: bool,
    ally_list: list[dict[str, Any]],
    enemies: list[dict[str, Any]],
    positions: dict[str, Any],
    damage_type: str,
    is_ranged: bool = False,
    attacker: Any | None = None,
    combat=None,
    attacker_concentration: str | None = None,
    target_conditions: list[str] | None = None,
    has_ally_adjacent_to: Callable[[str, str, list[dict[str, Any]], dict[str, Any]], bool],
    check_sneak_attack: Callable[..., bool],
    calc_sneak_attack_dice: Callable[[int], int],
    apply_damage_with_resistance: Callable[[int, str, list, list, list], int],
) -> DamageExtraResult:
    is_crit = bool(pending.get("is_crit"))
    divine = apply_divine_fury(
        damage=damage,
        extra_damage_notes=extra_damage_notes,
        pending=pending,
        subclass_effects=subclass_effects,
        level=level,
        turn_state=turn_state,
        is_crit=is_crit,
    )

    sneak = apply_sneak_attack(
        damage=divine.damage,
        extra_damage_notes=divine.extra_damage_notes,
        attacker_class=attacker_class,
        level=level,
        pending=pending,
        subclass_effects=subclass_effects,
        turn_state=turn_state,
        target_id=target_id,
        attacker_id=attacker_id,
        ally_list=ally_list,
        enemies=enemies,
        positions=positions,
        is_crit=is_crit,
        has_ally_adjacent_to=has_ally_adjacent_to,
        check_sneak_attack=check_sneak_attack,
        calc_sneak_attack_dice=calc_sneak_attack_dice,
    )

    final_damage = apply_target_resistance(
        damage=sneak.damage,
        damage_type=damage_type,
        target_id=target_id,
        target_is_enemy=target_is_enemy,
        enemies=enemies,
        apply_damage_with_resistance=apply_damage_with_resistance,
    )
    resistance_applied = final_damage != sneak.damage
    resistance_sources = (
        _target_resistance_sources(
            damage_type=damage_type,
            target_id=target_id,
            target_is_enemy=target_is_enemy,
            enemies=enemies,
        )
        if resistance_applied
        else ()
    )
    sustained = apply_sustained_damage_effects(
        damage=final_damage,
        extra_damage_notes=sneak.extra_damage_notes,
        attacker_concentration=attacker_concentration,
        attacker_id=attacker_id,
        sustained_context=pending.get('_sustained_damage_context'),
        target_conditions=target_conditions,
        target_id=target_id,
        target_is_enemy=target_is_enemy,
        enemies=enemies,
        weapon_damage_type=damage_type,
        weapon_magical=(pending.get('weapon_profile') or {}).get('magical'),
        apply_damage_with_resistance=apply_damage_with_resistance,
        is_crit=is_crit,
    )
    absorb = apply_absorb_elements_damage_rider(
        combat=combat,
        attacker=attacker,
        damage=sustained.damage,
        extra_damage_notes=sustained.extra_damage_notes,
        is_ranged=is_ranged,
        target_id=target_id,
        target_is_enemy=target_is_enemy,
        enemies=enemies,
        apply_damage_with_resistance=apply_damage_with_resistance,
        is_crit=is_crit,
    )

    return DamageExtraResult(
        damage=absorb.damage,
        extra_damage_notes=absorb.extra_damage_notes,
        sneak_attack_applied=sneak.sneak_attack_applied,
        sneak_attack_damage=sneak.sneak_attack_damage,
        sneak_attack_dice=sneak.sneak_attack_dice,
        damage_before_resistance=sneak.damage,
        damage_after_resistance=final_damage,
        resistance_applied=resistance_applied,
        resistance_sources=resistance_sources,
        damage_components=sustained.damage_components + absorb.damage_components,
    )


def _target_resistance_sources(
    *,
    damage_type: str,
    target_id: str,
    target_is_enemy: bool,
    enemies: list[dict[str, Any]],
) -> tuple[str, ...]:
    if not target_is_enemy or not damage_type:
        return ()
    enemy_data = next((enemy for enemy in enemies if enemy.get("id") == target_id), {})
    normalized_type = str(damage_type).strip().lower()
    for key in ("resistances", "immunities", "vulnerabilities"):
        values = {
            str(value).strip().lower()
            for value in (enemy_data.get(key) or [])
        }
        if normalized_type in values:
            return (damage_type,)
    return (damage_type,)
