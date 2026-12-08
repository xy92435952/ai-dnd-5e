"""Character-level DnD rule helpers: class aliases, resources, slots, and passive stats."""

import re

from services.dnd_data import (
    CANTRIPS_KNOWN, CASTER_TYPE, EXHAUSTION_EFFECTS, HIT_DICE,
    RACIAL_ABILITY_BONUSES, SPELL_SLOTS_FULL, SPELL_SLOTS_HALF,
    SPELL_SLOTS_WARLOCK,
)
from services.feat_effect_service import get_feat_list_effect_value


def get_exhaustion_effects(exhaustion_level: int) -> list[str]:
    """返回当前力竭等级的所有累积效果"""
    effects = []
    for lvl in range(1, min(exhaustion_level, 6) + 1):
        effects.append(EXHAUSTION_EFFECTS[lvl])
    return effects


def get_exhaustion_level(character: dict | object | None) -> int:
    """Read a character's current 5e exhaustion level from condition_durations."""
    if not character:
        return 0
    if isinstance(character, dict):
        durations = character.get("condition_durations") or {}
    else:
        durations = getattr(character, "condition_durations", None) or {}
    try:
        return max(0, min(6, int(durations.get("exhaustion_level", 0) or 0)))
    except (TypeError, ValueError):
        return 0


def has_exhaustion_effect(character: dict | object | None, effect: str) -> bool:
    """Return whether a character's exhaustion level includes a named 5e effect."""
    return effect in get_exhaustion_effects(get_exhaustion_level(character))


def get_effective_hp_max(character: dict | object | None, base_hp_max: int | None = None) -> int:
    """Return the character's current HP maximum after exhaustion effects."""
    if isinstance(character, dict):
        derived = character.get("derived") or {}
        current_hp = character.get("hp_current", 1)
    else:
        derived = getattr(character, "derived", None) or {}
        current_hp = getattr(character, "hp_current", 1)

    raw_hp_max = base_hp_max
    if raw_hp_max is None:
        raw_hp_max = get_effective_hp_base(character, derived)
    try:
        hp_max = max(1, int(raw_hp_max or 1))
    except (TypeError, ValueError):
        hp_max = 1

    if has_exhaustion_effect(character, "hp_max_halved"):
        return max(1, hp_max // 2)
    return hp_max


def get_effective_derived(character: dict | object | None) -> dict:
    """Return derived stats with HP max adjusted for current exhaustion effects."""
    if isinstance(character, dict):
        derived = dict(character.get("derived") or {})
    else:
        derived = dict(getattr(character, "derived", None) or {})
    from services.dnd_subclass_effects import refresh_subclass_derived
    derived = refresh_subclass_derived(character, derived)
    from services.armor_proficiency_service import armor_proficiencies
    derived['armor_proficiencies'] = armor_proficiencies(character)
    derived["base_hp_max"] = get_effective_hp_base(character, derived)
    derived["hp_max"] = get_effective_hp_max(character, derived["base_hp_max"])
    from services.wild_shape_service import derived_in_form
    derived = derived_in_form(character, derived)
    from services.mage_armor_service import mage_armor_derived
    derived = mage_armor_derived(character, derived)
    from services.combat_evasive_service import evasive_ac_bonus
    bonus = evasive_ac_bonus(character)
    if bonus:
        derived['ac'] = int(derived.get('ac', 10)) + bonus
        derived['evasive_footwork_ac_bonus'] = bonus
    return derived


def get_effective_hp_base(character: dict | object | None, derived: dict | None = None) -> int:
    """Read the unmodified HP maximum used before exhaustion reductions."""
    data = derived or {}
    if not data:
        if isinstance(character, dict):
            data = character.get("derived") or {}
        else:
            data = getattr(character, "derived", None) or {}
    if isinstance(character, dict):
        current_hp = character.get("hp_current", 1)
        ability_scores = character.get("ability_scores") or {}
    else:
        current_hp = getattr(character, "hp_current", 1)
        ability_scores = getattr(character, "ability_scores", None) or {}
    try:
        fallback = max(1, int(current_hp or 1))
        if "hp_max" not in data and ability_scores:
            fallback = max(fallback, int(ability_scores.get("con", 10) or 10))
        if "hp_max" not in data:
            fallback = max(fallback, 10)
        return max(1, int(data.get("hp_max", fallback) or 1))
    except (TypeError, ValueError):
        return 1


def clamp_current_hp_to_effective_max(character: object) -> int:
    """Clamp a mutable character object's current HP to its effective maximum."""
    hp_max = get_effective_hp_max(character)
    current_hp = getattr(character, "hp_current", 0) or 0
    character.hp_current = max(0, min(int(current_hp), hp_max))
    return hp_max


def default_death_saves(*, stable: bool = False, failures: int = 0, successes: int = 0) -> dict:
    """Return a normalized death-save state."""
    return {
        "successes": max(0, min(3, int(successes or 0))),
        "failures": max(0, min(3, int(failures or 0))),
        "stable": bool(stable),
    }


def is_dead(character: dict | object | None) -> bool:
    """Return whether a character is mechanically dead."""
    if not character:
        return False
    if isinstance(character, dict):
        death_saves = character.get("death_saves") or {}
        hp_current = character.get("hp_current", 0) or 0
    else:
        death_saves = getattr(character, "death_saves", None) or {}
        hp_current = getattr(character, "hp_current", 0) or 0
    return int(hp_current) <= 0 and int(death_saves.get("failures", 0) or 0) >= 3


ORDINARY_HEALING_BLOCKED_TYPES = frozenset({
    "construct",
    "undead",
    "构装",
    "构装体",
    "构装生物",
    "亡灵",
    "不死",
})


def ordinary_healing_block_reason(character: dict | object | None) -> str | None:
    """Return why ordinary healing cannot restore HP to this character, if blocked."""
    if is_dead(character):
        return "dead"
    from services.combat_chill_touch_service import healing_blocked
    if healing_blocked(character):
        return 'chill_touch'
    creature_type = _character_creature_type(character)
    if _is_ordinary_healing_blocked_type(creature_type):
        return creature_type or "creature_type"
    return None


def can_receive_ordinary_healing(character: dict | object | None) -> bool:
    """Return whether normal healing can restore HP to this character."""
    return ordinary_healing_block_reason(character) is None


def _character_creature_type(character: dict | object | None) -> str:
    if not character:
        return ""
    keys = ("creature_type", "creatureType", "monster_type", "monsterType", "type")
    if isinstance(character, dict):
        for key in keys:
            value = character.get(key)
            if value:
                return str(value)
        return str(character.get("race") or "")
    for key in keys:
        value = getattr(character, key, None)
        if value:
            return str(value)
    return str(getattr(character, "race", "") or "")


def _is_ordinary_healing_blocked_type(value: str | None) -> bool:
    normalized = str(value or "").strip().lower()
    compact = re.sub(r"[\s_\-]+", "", normalized)
    return any(blocked in compact for blocked in ORDINARY_HEALING_BLOCKED_TYPES)


def is_dying(character: dict | object | None) -> bool:
    """Return whether a character is at 0 HP and still making death saves."""
    if not character:
        return False
    if isinstance(character, dict):
        hp_current = character.get("hp_current", 0) or 0
        death_saves = character.get("death_saves") or {}
    else:
        hp_current = getattr(character, "hp_current", 0) or 0
        death_saves = getattr(character, "death_saves", None) or {}
    return int(hp_current) <= 0 and not death_saves.get("stable") and not is_dead(character)


def get_life_state(character: dict | object | None) -> str:
    """Return alive, dying, stable, or dead for a character-like object."""
    if not character:
        return "alive"
    if isinstance(character, dict):
        hp_current = int(character.get("hp_current", 0) or 0)
        death_saves = character.get("death_saves") or {}
    else:
        hp_current = int(getattr(character, "hp_current", 0) or 0)
        death_saves = getattr(character, "death_saves", None) or {}
    if hp_current > 0:
        return "alive"
    if int(death_saves.get("failures", 0) or 0) >= 3:
        return "dead"
    if death_saves.get("stable"):
        return "stable"
    return "dying"


CONDITION_ALIASES = {
    "中毒": "poisoned",
    "poisoned": "poisoned",
    "恐惧": "frightened",
    "恐慌": "frightened",
    "frightened": "frightened",
    "倒地": "prone",
    "倒伏": "prone",
    "prone": "prone",
    "失明": "blinded",
    "目盲": "blinded",
    "blinded": "blinded",
    "束缚": "restrained",
    "束缚状态": "restrained",
    "受束缚": "restrained",
    "restrained": "restrained",
    "擒抱": "grappled",
    "被擒抱": "grappled",
    "grappled": "grappled",
    "失能": "incapacitated",
    "incapacitated": "incapacitated",
    "昏迷": "unconscious",
    "昏厥": "unconscious",
    "unconscious": "unconscious",
    "震慑": "stunned",
    "震慑状态": "stunned",
    "stunned": "stunned",
    "麻痹": "paralyzed",
    "麻痹状态": "paralyzed",
    "paralyzed": "paralyzed",
    "石化": "petrified",
    "petrified": "petrified",
    "隐形": "invisible",
    "invisible": "invisible",
    "隐藏": "hidden",
    "hidden": "hidden",
    "闪避": "dodging",
    "躲避": "dodging",
    "dodging": "dodging",
    "妖火": "faerie_fire",
    "faerie_fire": "faerie_fire",
    "faerie fire": "faerie_fire",
    "引导箭": "guiding_bolt",
    "神力打击": "guiding_bolt",
    "guiding_bolt": "guiding_bolt",
    "guiding bolt": "guiding_bolt",
    "祝福": "blessed",
    "bless": "blessed",
    "blessed": "blessed",
    "灾祸": "baned",
    "bane": "baned",
    "baned": "baned",
    "神导术": "guided",
    "引导": "guided",
    "guidance": "guided",
    "guided": "guided",
    "抗力": "resistance",
    "resistance": "resistance",
}


def normalize_condition(condition: str | None) -> str:
    """Return the canonical 5e condition token used by local rule checks."""
    value = str(condition or "").strip()
    if not value:
        return ""
    compact = value.lower().replace("-", "_").replace(" ", "_")
    return CONDITION_ALIASES.get(value, CONDITION_ALIASES.get(compact, compact))


def normalize_conditions(conditions: list[str] | tuple[str, ...] | set[str] | None) -> list[str]:
    """Normalize condition names while preserving input order and removing duplicates."""
    normalized: list[str] = []
    seen = set()
    for condition in conditions or []:
        token = normalize_condition(condition)
        if token and token not in seen:
            seen.add(token)
            normalized.append(token)
    return normalized


INCAPACITATING_CONDITIONS = frozenset({
    "incapacitated",
    "unconscious",
    "stunned",
    "paralyzed",
    "petrified",
})

AUTO_CRIT_ADJACENT_CONDITIONS = frozenset({
    "paralyzed",
    "unconscious",
})

ABILITY_CHECK_DISADVANTAGE_CONDITIONS = frozenset({
    "poisoned",
    "frightened",
})

SAVING_THROW_DISADVANTAGE_BY_ABILITY = {
    "dex": frozenset({"restrained"}),
}

SAVING_THROW_AUTO_FAIL_BY_ABILITY = {
    "str": frozenset({"paralyzed", "stunned", "unconscious", "petrified"}),
    "dex": frozenset({"paralyzed", "stunned", "unconscious", "petrified"}),
}

SPEED_ZERO_CONDITIONS = frozenset({
    "grappled",
    "restrained",
    "incapacitated",
    "unconscious",
    "stunned",
    "paralyzed",
    "petrified",
    "失能",
})


def _condition_list(character: dict | object | None) -> list[str]:
    if not character:
        return []
    if isinstance(character, dict):
        return normalize_conditions(character.get("conditions") or [])
    return normalize_conditions(getattr(character, "conditions", None) or [])


def _set_conditions(character: object, conditions: list[str]) -> None:
    if isinstance(character, dict):
        character["conditions"] = conditions
    else:
        character.conditions = conditions


def _add_condition(character: object, condition: str) -> bool:
    conditions = _condition_list(character)
    condition = normalize_condition(condition)
    if not condition or condition in conditions:
        return False
    conditions.append(condition)
    _set_conditions(character, conditions)
    return True


def _remove_condition(character: object, condition: str) -> bool:
    conditions = _condition_list(character)
    condition = normalize_condition(condition)
    updated = [item for item in conditions if item != condition]
    if len(updated) == len(conditions):
        return False
    _set_conditions(character, updated)
    return True


def _class_resources(character: dict | object | None) -> dict:
    if not character:
        return {}
    if isinstance(character, dict):
        return dict(character.get("class_resources") or {})
    return dict(getattr(character, "class_resources", None) or {})


def _set_class_resources(character: dict | object, resources: dict) -> None:
    if isinstance(character, dict):
        character["class_resources"] = resources
    else:
        character.class_resources = resources


def get_temporary_hp(character: dict | object | None) -> int:
    """Read current temporary HP from class_resources without needing a schema migration."""
    resources = _class_resources(character)
    raw_value = resources.get("temporary_hp", resources.get("temp_hp", 0))
    try:
        return max(0, int(raw_value or 0))
    except (TypeError, ValueError):
        return 0


def _clear_armor_of_agathys_state(character: dict | object, resources: dict) -> None:
    for key in (
        "armor_of_agathys_active",
        "armor_of_agathys_damage",
        "armor_of_agathys_spell_level",
    ):
        resources.pop(key, None)

    _remove_condition(character, "armor_of_agathys")
    if isinstance(character, dict):
        durations = dict(character.get("condition_durations") or {})
        durations.pop("armor_of_agathys", None)
        character["condition_durations"] = durations
    else:
        durations = dict(getattr(character, "condition_durations", None) or {})
        durations.pop("armor_of_agathys", None)
        character.condition_durations = durations


def get_wild_shape_hp(character: dict | object | None) -> int:
    """Read active Wild Shape HP tracked in class_resources."""
    resources = _class_resources(character)
    if not resources.get("wild_shape_active"):
        return 0
    try:
        return max(0, int(resources.get("wild_shape_hp", 0) or 0))
    except (TypeError, ValueError):
        return 0


def set_wild_shape_hp(character: dict | object, amount: int) -> int:
    """Set or clear Wild Shape HP without touching the druid's real HP."""
    resources = _class_resources(character)
    try:
        next_amount = max(0, int(amount or 0))
    except (TypeError, ValueError):
        next_amount = 0

    if next_amount > 0 and resources.get("wild_shape_active"):
        resources["wild_shape_hp"] = next_amount
    else:
        resources.pop("wild_shape_active", None)
        resources.pop("wild_shape_hp", None)
        resources.pop("wild_shape_rounds", None)
    _set_class_resources(character, resources)
    return next_amount


def set_temporary_hp(character: dict | object, amount: int, *, source: str | None = None) -> int:
    """Set temporary HP and clear source-tied effects when that HP pool disappears."""
    resources = _class_resources(character)
    try:
        next_amount = max(0, int(amount or 0))
    except (TypeError, ValueError):
        next_amount = 0

    if next_amount > 0:
        resources["temporary_hp"] = next_amount
        resources.pop("temp_hp", None)
        if source:
            resources["temporary_hp_source"] = source
        elif "temporary_hp_source" not in resources:
            resources["temporary_hp_source"] = "generic"
        if resources.get("temporary_hp_source") != "armor_of_agathys":
            _clear_armor_of_agathys_state(character, resources)
    else:
        resources.pop("temporary_hp", None)
        resources.pop("temp_hp", None)
        resources.pop("temporary_hp_source", None)
        _clear_armor_of_agathys_state(character, resources)

    _set_class_resources(character, resources)
    return next_amount


def grant_temporary_hp(
    character: dict | object,
    amount: int,
    *,
    source: str | None = None,
    replace_if_higher: bool = True,
) -> dict:
    """Grant non-stacking 5e temporary HP and return an application summary."""
    before = get_temporary_hp(character)
    try:
        requested = max(0, int(amount or 0))
    except (TypeError, ValueError):
        requested = 0

    if replace_if_higher and before > requested:
        return {
            "applied": False,
            "temporary_hp_before": before,
            "temporary_hp_after": before,
            "temporary_hp_granted": 0,
            "reason": "existing_temporary_hp_higher",
        }

    after = set_temporary_hp(character, requested, source=source)
    return {
        "applied": after > 0,
        "temporary_hp_before": before,
        "temporary_hp_after": after,
        "temporary_hp_granted": after if after > 0 else 0,
        "reason": None,
    }


def get_incapacitating_reasons(character: dict | object | None) -> list[str]:
    """Return mechanical reasons that prevent a character from taking actions."""
    if not character:
        return []
    conditions = _condition_list(character)

    reasons: list[str] = []
    if isinstance(character, dict) and character.get('surrendered') is True:
        reasons.append('surrendered')
    life_state = get_life_state(character)
    if life_state != "alive":
        reasons.append(life_state)
    for condition in conditions:
        if condition in INCAPACITATING_CONDITIONS and condition not in reasons:
            reasons.append(condition)
    return reasons


def is_incapacitated(character: dict | object | None) -> bool:
    """Return whether a character cannot take actions or reactions."""
    return bool(get_incapacitating_reasons(character))


def should_auto_crit_adjacent_target(conditions: list[str], *, distance: float | None) -> bool:
    """A hit within five feet of a paralyzed or unconscious creature is critical."""
    return (distance is not None and distance <= 1
        and bool(AUTO_CRIT_ADJACENT_CONDITIONS.intersection(normalize_conditions(conditions))))


def get_ability_check_disadvantage_reasons(character: dict | object | None, ability: str | None = None) -> list[str]:
    """Return active conditions that impose disadvantage on ability or skill checks."""
    reasons = [
        condition
        for condition in _condition_list(character)
        if condition in ABILITY_CHECK_DISADVANTAGE_CONDITIONS
    ]
    fear_visible = character.get('_fear_visible') if isinstance(character, dict) else getattr(character, '_fear_visible', None)
    if fear_visible is False:
        reasons = [condition for condition in reasons if condition != 'frightened']
    if has_exhaustion_effect(character, "ability_check_disadvantage"):
        reasons.append("exhaustion")
    from services.armor_proficiency_service import ARMOR_ROLL_REASON, armor_roll_disadvantage
    if armor_roll_disadvantage(character, ability):
        reasons.append(ARMOR_ROLL_REASON)
    return reasons


def get_saving_throw_disadvantage_reasons(character: dict | object | None, ability: str) -> list[str]:
    """Return active conditions that impose disadvantage on a saving throw."""
    conditions = _condition_list(character)
    reasons = [
        condition
        for condition in conditions
        if condition in SAVING_THROW_DISADVANTAGE_BY_ABILITY.get(ability, frozenset())
    ]
    if has_exhaustion_effect(character, "attack_save_disadvantage"):
        reasons.append("exhaustion")
    from services.armor_proficiency_service import ARMOR_ROLL_REASON, armor_roll_disadvantage
    if armor_roll_disadvantage(character, ability):
        reasons.append(ARMOR_ROLL_REASON)
    return reasons


def get_saving_throw_auto_fail_reasons(character: dict | object | None, ability: str) -> list[str]:
    """Return active conditions that make a saving throw automatically fail."""
    return [
        condition
        for condition in _condition_list(character)
        if condition in SAVING_THROW_AUTO_FAIL_BY_ABILITY.get(ability, frozenset())
    ]


def has_speed_zero_condition(character: dict | object | None) -> bool:
    """Return whether current conditions reduce a creature's speed to 0."""
    conditions = _condition_list(character)
    if 'incapacitated' in conditions:
        from services.combat_control_rules_service import control_prevents_standing
        durations = (character.get('condition_durations') if isinstance(character, dict)
            else getattr(character, 'condition_durations', None))
        if control_prevents_standing(conditions, durations):
            conditions = [condition for condition in conditions if condition != 'incapacitated']
    return (any(condition in SPEED_ZERO_CONDITIONS for condition in conditions)
        or has_exhaustion_effect(character, "speed_zero"))


def _set_death_saves(character: object, death_saves: dict) -> None:
    character.death_saves = death_saves


def apply_character_damage(character: object, damage: int, *, is_critical: bool = False, non_lethal: bool = False) -> dict:
    """Apply damage, including 5e death-save failures for damage at 0 HP."""
    before_hp = int(getattr(character, "hp_current", 0) or 0)
    dealt = max(0, int(damage or 0))
    from services.combat_core_spell_service import wake_magical_sleep
    wake_magical_sleep(character, dealt)
    temporary_hp_before = get_temporary_hp(character)
    damage_to_temporary_hp = min(temporary_hp_before, dealt)
    temporary_hp_after = temporary_hp_before - damage_to_temporary_hp
    if damage_to_temporary_hp:
        source = _class_resources(character).get("temporary_hp_source")
        set_temporary_hp(character, temporary_hp_after, source=source)
    remaining_after_temporary = max(0, dealt - damage_to_temporary_hp)
    wild_shape_hp_before = get_wild_shape_hp(character)
    damage_to_wild_shape_hp = min(wild_shape_hp_before, remaining_after_temporary)
    wild_shape_hp_after = wild_shape_hp_before - damage_to_wild_shape_hp
    if damage_to_wild_shape_hp:
        set_wild_shape_hp(character, wild_shape_hp_after)
    damage_to_hp = max(0, remaining_after_temporary - damage_to_wild_shape_hp)

    after_hp = max(0, before_hp - damage_to_hp)
    character.hp_current = after_hp
    dropped_to_zero = before_hp > 0 and after_hp == 0 and damage_to_hp > 0
    death_save_failures_added = 0
    instant_death = False

    if damage_to_hp <= 0:
        return {
            "hp_before": before_hp,
            "hp_after": after_hp,
            "damage": dealt,
            "damage_to_wild_shape_hp": damage_to_wild_shape_hp,
            "wild_shape_hp_before": wild_shape_hp_before,
            "wild_shape_hp_after": wild_shape_hp_after,
            "damage_to_temporary_hp": damage_to_temporary_hp,
            "damage_to_hp": damage_to_hp,
            "temporary_hp_before": temporary_hp_before,
            "temporary_hp_after": temporary_hp_after,
            "dropped_to_zero": False,
            "death_save_failures_added": 0,
            "instant_death": False,
            "dead": is_dead(character),
            "death_saves": getattr(character, "death_saves", None),
            "conditions": _condition_list(character),
        }

    if dropped_to_zero and non_lethal:
        _set_death_saves(character, {**default_death_saves(), 'stable': True})
        _add_condition(character, 'prone')
    elif dropped_to_zero:
        remaining_damage = damage_to_hp - before_hp
        if remaining_damage >= get_effective_hp_max(character):
            instant_death = True
            character.death_saves = default_death_saves(failures=3)
        elif getattr(character, "death_saves", None) is None:
            character.death_saves = default_death_saves()
    elif before_hp <= 0 and damage_to_hp > 0:
        hp_max = get_effective_hp_max(character)
        saves = dict(getattr(character, "death_saves", None) or default_death_saves())
        if damage_to_hp >= hp_max:
            instant_death = True
            saves = default_death_saves(failures=3)
        else:
            death_save_failures_added = 2 if is_critical else 1
            saves["stable"] = False
            saves["failures"] = min(3, int(saves.get("failures", 0) or 0) + death_save_failures_added)
        _set_death_saves(character, saves)
    if after_hp == 0:
        _add_condition(character, "unconscious")
    from services.pact_tome_lifecycle_service import mark_tome_death
    mark_tome_death(character)
    return {
        "hp_before": before_hp,
        "hp_after": after_hp,
        "damage": dealt,
        "damage_to_wild_shape_hp": damage_to_wild_shape_hp,
        "wild_shape_hp_before": wild_shape_hp_before,
        "wild_shape_hp_after": wild_shape_hp_after,
        "damage_to_temporary_hp": damage_to_temporary_hp,
        "damage_to_hp": damage_to_hp,
        "temporary_hp_before": temporary_hp_before,
        "temporary_hp_after": temporary_hp_after,
        "dropped_to_zero": dropped_to_zero,
        "death_save_failures_added": death_save_failures_added,
        "instant_death": instant_death,
        "dead": is_dead(character),
        "death_saves": getattr(character, "death_saves", None),
        "conditions": _condition_list(character),
    }


def apply_character_healing(character: object, healing: int) -> dict:
    """Apply healing and clear death saves when HP rises above 0."""
    before_hp = int(getattr(character, "hp_current", 0) or 0)
    amount = max(0, int(healing or 0))
    if is_dead(character):
        return {
            "hp_before": before_hp,
            "hp_after": before_hp,
            "healing": amount,
            "revived": False,
            "revival_blocked": True,
            "death_saves": getattr(character, "death_saves", None),
            "conditions": _condition_list(character),
        }
    from services.combat_chill_touch_service import healing_blocked
    if healing_blocked(character):
        return {'hp_before': before_hp, 'hp_after': before_hp, 'healing': 0,
            'revived': False, 'revival_blocked': True, 'healing_blocked': 'chill_touch',
            'death_saves': getattr(character, 'death_saves', None),
            'conditions': _condition_list(character)}
    from services.wild_shape_service import active_form
    form = active_form(character)
    if form and get_wild_shape_hp(character) > 0:
        before_form = get_wild_shape_hp(character)
        set_wild_shape_hp(character, min(form['hp'], before_form + amount))
        return {'hp_before':before_hp,'hp_after':before_hp,'healing':amount,'revived':False,'revival_blocked':False,
                'wild_shape_hp_before':before_form,'wild_shape_hp_after':get_wild_shape_hp(character),
                'death_saves':getattr(character,'death_saves',None),'conditions':_condition_list(character)}
    hp_max = get_effective_hp_max(character)
    after_hp = min(hp_max, before_hp + amount)
    character.hp_current = after_hp
    revived = before_hp <= 0 and after_hp > 0
    if revived:
        character.death_saves = None
        _remove_condition(character, "unconscious")
    return {
        "hp_before": before_hp,
        "hp_after": after_hp,
        "healing": amount,
        "revived": revived,
        "revival_blocked": False,
        "death_saves": getattr(character, "death_saves", None),
        "conditions": _condition_list(character),
    }


def apply_character_resurrection(character: object, *, hp: int | None = 1) -> dict:
    """Revive a dead character with the requested HP amount."""
    from services.pact_tome_lifecycle_service import mark_tome_death
    mark_tome_death(character)
    before_hp = int(getattr(character, "hp_current", 0) or 0)
    hp_max = get_effective_hp_max(character)
    if hp is None:
        after_hp = hp_max
    else:
        after_hp = max(1, min(hp_max, int(hp or 1)))
    character.hp_current = after_hp
    character.death_saves = None
    _remove_condition(character, "unconscious")
    return {
        "hp_before": before_hp,
        "hp_after": after_hp,
        "resurrected": True,
        "death_saves": getattr(character, "death_saves", None),
        "conditions": _condition_list(character),
    }


def stabilize_character(character: object) -> dict:
    """Stabilize a 0-HP character without restoring HP."""
    death_saves = default_death_saves(stable=True)
    character.death_saves = death_saves
    if int(getattr(character, "hp_current", 0) or 0) <= 0:
        _add_condition(character, "unconscious")
    return death_saves


def calc_passive_perception(derived: dict, proficient_skills: list, feats: list = None) -> int:
    """计算被动感知值 = 10 + WIS修正 + 熟练加值（如果熟练感知）+ 专长加值"""
    wis_mod = derived.get("ability_modifiers", {}).get("wis", 0)
    prof = derived.get("proficiency_bonus", 2)
    is_proficient = "感知" in proficient_skills or "Perception" in proficient_skills
    base = 10 + wis_mod + (prof if is_proficient else 0)
    base += int(get_feat_list_effect_value(feats, "Observant", "passive_perception_bonus", 0) or 0)
    return base

def ability_modifier(score: int) -> int:
    return (score - 10) // 2


def proficiency_bonus(level: int) -> int:
    return 2 + (level - 1) // 4


def apply_racial_bonuses(ability_scores: dict, race: str) -> dict:
    """将种族能力值加值应用到基础属性上，返回新字典"""
    bonuses = RACIAL_ABILITY_BONUSES.get(race, {})
    result = dict(ability_scores)
    for ability, bonus in bonuses.items():
        result[ability] = result.get(ability, 10) + bonus
    return result


def get_spell_slots(char_class: str, level: int) -> dict:
    """根据职业和等级返回正确的法术位字典"""
    cls_key = _normalize_class(char_class)
    caster_type = CASTER_TYPE.get(cls_key)

    if caster_type == "full":
        raw = SPELL_SLOTS_FULL.get(min(level, 20), {})
        return {k: v for k, v in raw.items() if v > 0}
    elif caster_type == "half":
        # Artificer uses the same table from level 2 and starts with two slots at level 1.
        slot_table_level = 2 if cls_key == "Artificer" and level == 1 else min(level, 20)
        raw = SPELL_SLOTS_HALF.get(slot_table_level, {})
        return {k: v for k, v in raw.items() if v > 0}
    elif caster_type == "pact":
        pact = SPELL_SLOTS_WARLOCK.get(min(level, 20), {})
        slot_lvl = pact.get("slot_level", "1st")
        return {slot_lvl: pact.get("slots", 0)}
    return {}


def get_cantrips_count(char_class: str, level: int) -> int:
    """返回该职业在该等级应知道的戏法数量"""
    cls_key = _normalize_class(char_class)
    table = CANTRIPS_KNOWN.get(cls_key, {})
    if not table:
        return 0
    count = 0
    for threshold, val in sorted(table.items()):
        if level >= threshold:
            count = val
    return count

def calc_hit_dice_pool(char_class: str, level: int) -> dict:
    """Calculate hit dice pool for short rest"""
    cls_key = _normalize_class(char_class)
    hit_die = HIT_DICE.get(cls_key, 8)
    return {"total": level, "remaining": level, "die": f"d{hit_die}"}


def get_class_resource_defaults(char_class: str, level: int, subclass: str = None) -> dict:
    """Return default class resource values for a class and level"""
    cls_key = _normalize_class(char_class)
    resources = {}
    from services.class_resource_rules import get_action_surge_uses, get_indomitable_uses, channel_divinity_capacity
    if cls_key == "Fighter":
        resources["second_wind_used"] = False
        if level >= 9:
            resources['indomitable_remaining'] = get_indomitable_uses(level)
        if level >= 2:
            resources["action_surge_used"] = False
            resources["action_surge_remaining"] = get_action_surge_uses(level)
        # Samurai: Fighting Spirit uses (WIS mod, minimum 1; default 1 without ability scores)
        if subclass and ("samurai" in subclass.lower() or "武士" in subclass.lower()):
            resources["fighting_spirit_remaining"] = max(1, 1)  # default 1, recalculated with actual WIS
        # Battle Master: Superiority Dice (replenish on short rest)
        if subclass and ("battle master" in subclass.lower() or "战争大师" in subclass.lower()):
            resources["superiority_dice_remaining"] = 4 if level < 7 else (5 if level < 15 else 6)
    elif cls_key == "Barbarian":
        if level >= 1:
            rage_uses = 2
            if level >= 20:
                rage_uses = 999
            elif level >= 17:
                rage_uses = 6
            elif level >= 12:
                rage_uses = 5
            elif level >= 6:
                rage_uses = 4
            elif level >= 3:
                rage_uses = 3
            resources["rage_remaining"] = rage_uses
            resources["raging"] = False
    elif cls_key == "Rogue":
        resources["cunning_action_available"] = True
    elif cls_key == "Paladin":
        resources["channel_divinity_used"] = False
        resources["channel_divinity_remaining"] = channel_divinity_capacity(cls_key, level)
        resources["lay_on_hands_remaining"] = level * 5
    elif cls_key == "Monk":
        resources["ki_remaining"] = level if level >= 2 else 0
    elif cls_key == "Bard":
        cha_mod_est = 3  # estimate, actual calculated at creation
        resources["bardic_inspiration_remaining"] = max(1, cha_mod_est)
    # Cleric resources
    elif cls_key == "Cleric":
        resources["channel_divinity_used"] = False
        resources["channel_divinity_remaining"] = channel_divinity_capacity(cls_key, level)
        if subclass and ("war" in subclass.lower() or "战争" in subclass.lower()):
            resources["war_priest_remaining"] = max(1, 1)  # WIS mod, default 1
    # Druid resources
    elif cls_key == "Druid":
        resources["wild_shape_remaining"] = 999 if level >= 20 else 2 if level >= 2 else 0
        resources["natural_recovery_used"] = False
    # Sorcerer resources
    elif cls_key == "Sorcerer":
        if level >= 2:
            resources["sorcery_points"] = level
        if subclass and ("wild" in subclass.lower() or "野蛮" in subclass.lower()):
            resources["tides_of_chaos_used"] = False
    # Wizard resources
    elif cls_key == "Wizard":
        resources["arcane_recovery_used"] = False
        if subclass and ("divination" in subclass.lower() or "预言" in subclass.lower()):
            resources["portent_remaining"] = 2  # 3 at Lv14+
            if level >= 14:
                resources["portent_remaining"] = 3
    return resources


def _normalize_class(char_class: str) -> str:
    """将中文/别名职业名转换为英文标准名"""
    mapping = {
        "战士": "Fighter", "圣武士": "Paladin", "野蛮人": "Barbarian",
        "游侠": "Ranger", "游荡者": "Rogue", "武僧": "Monk",
        "牧师": "Cleric", "德鲁伊": "Druid", "吟游诗人": "Bard",
        "法师": "Wizard", "术士": "Sorcerer", "邪术师": "Warlock",
        "魔契师": "Warlock", "奇械师": "Artificer",
    }
    return mapping.get(char_class, char_class)
