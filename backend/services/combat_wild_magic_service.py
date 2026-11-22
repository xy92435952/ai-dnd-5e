from dataclasses import dataclass
from typing import Any, Callable

from services.dnd_rules import apply_character_healing


@dataclass
class WildMagicResolution:
    surge: dict[str, Any] | None = None
    check: dict[str, Any] | None = None
    narration_append: str | None = None
    log_content: str | None = None
    log_dice_result: dict[str, Any] | None = None
    updated_class_resources: dict[str, Any] | None = None


def resolve_combat_wild_magic_for_cast(
    *, caster, spell, spell_level, combat, derived, roll_dice, roll_wild_magic_surge,
    resource_source=None,
):
    """Check an eligible class cast once per combat turn, even with two actions."""
    from services.cantrip_source_service import CAST_KEY
    from services.combat_death_save_service import turn_token
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    from services.dnd_rules import _normalize_class
    from services.magic_initiate_spell_service import MAGIC_INITIATE_RESOURCE_SOURCE

    if spell_level < 1 or not (derived or {}).get('subclass_effects', {}).get('wild_magic'):
        return WildMagicResolution()
    if resource_source == MAGIC_INITIATE_RESOURCE_SOURCE:
        return WildMagicResolution()

    source = (spell.get(CAST_KEY) or {}).get('source') or {}
    if source:
        if source.get('spellcasting_class') != 'Sorcerer' or not source.get('id', '').startswith('class:'):
            return WildMagicResolution()
    elif _normalize_class(caster.char_class) != 'Sorcerer':
        return WildMagicResolution()
    elif spell.get('classes') and 'Sorcerer' not in spell['classes']:
        return WildMagicResolution()

    resources = caster.class_resources or {}
    token = None
    turn_state = None
    if getattr(combat, 'turn_order', None) and not resources.get('tides_of_chaos_used'):
        token = turn_token(combat)
        turn_state = get_turn_state(combat, caster.id)
        if turn_state.get('wild_magic_check_turn') == token:
            return WildMagicResolution()
    result = resolve_wild_magic_for_spell(caster_name=caster.name, is_cantrip=False,
        derived=derived, class_resources=resources, roll_dice=roll_dice,
        roll_wild_magic_surge=roll_wild_magic_surge)
    if turn_state is not None and result.check is not None:
        turn_state['wild_magic_check_turn'] = token
        save_turn_state(combat, caster.id, turn_state)
    return result


def resolve_wild_magic_for_spell(
    *,
    caster_name: str,
    is_cantrip: bool,
    derived: dict[str, Any] | None,
    class_resources: dict[str, Any] | None,
    roll_dice: Callable[[str], dict[str, Any]],
    roll_wild_magic_surge: Callable[[], dict[str, Any]],
) -> WildMagicResolution:
    if is_cantrip:
        return WildMagicResolution()

    subclass_effects = (derived or {}).get("subclass_effects", {})
    if not subclass_effects.get("wild_magic"):
        return WildMagicResolution()

    resources = dict(class_resources or {})
    if resources.get("tides_of_chaos_used", False):
        surge = roll_wild_magic_surge()
        resources["tides_of_chaos_used"] = False
        narration = f"🌀 混沌反噬！混沌之潮的代价降临——{surge['effect']}"
        return WildMagicResolution(
            surge=surge,
            check={
                "d20": "自动",
                "triggered": True,
                "forced": True,
                "surge_roll": surge.get("index", 0) + 1,
            },
            narration_append=narration,
            log_content=narration,
            updated_class_resources=resources,
        )

    surge_check = roll_dice("1d20")
    d20_val = surge_check["rolls"][0]
    if d20_val != 1:
        return WildMagicResolution(
            check={"d20": d20_val, "triggered": False, "forced": False},
            log_content=f"🎲 野蛮魔法检测: d20={d20_val}（未触发涌动，需要1）",
        )

    surge = roll_wild_magic_surge()
    narration = f"🌀 野蛮魔法涌动！d20={d20_val}——{caster_name} 体内的混沌能量失控！{surge['effect']}"
    return WildMagicResolution(
        surge=surge,
        check={
            "d20": d20_val,
            "triggered": True,
            "forced": False,
            "surge_roll": surge.get("index", 0) + 1,
        },
        narration_append=narration,
        log_content=narration,
        log_dice_result={"type": "wild_magic_surge", "d20": d20_val, **surge},
    )


def apply_wild_magic_mechanical_effect(
    *,
    caster,
    surge: dict[str, Any] | None,
    roll_dice: Callable[[str], dict[str, Any]],
) -> None:
    if not surge:
        return

    mechanical = surge.get("mechanical", {})
    if mechanical.get("type") == "heal":
        heal_roll = roll_dice(mechanical["dice"])
        apply_character_healing(caster, heal_roll["total"])
    elif mechanical.get("type") == "condition":
        conditions = list(caster.conditions or [])
        conditions.append(mechanical["condition"])
        caster.conditions = conditions
