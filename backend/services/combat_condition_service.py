from typing import Optional

from services.dnd_rules import has_exhaustion_effect, normalize_conditions
from services.feat_effect_service import has_feat_effect

ATTACK_ADVANTAGE_SOURCES = {
    "invisible": "attacker invisible",
    "hidden": "attacker hidden",
}

ATTACK_DISADVANTAGE_SOURCES = {
    "poisoned": "attacker poisoned",
    "frightened": "attacker frightened",
    "prone": "attacker prone",
    "blinded": "attacker blinded",
    "restrained": "attacker restrained",
}

DEFENSE_ADVANTAGE_SOURCES = {
    "paralyzed": "target paralyzed",
    "petrified": "target petrified",
    "stunned": "target stunned",
    "unconscious": "target unconscious",
    "prone": "target prone",
    "blinded": "target blinded",
    "restrained": "target restrained",
    "faerie_fire": "target faerie fire",
    "guiding_bolt": "target guiding bolt",
}

DEFENSE_DISADVANTAGE_SOURCES = {
    "invisible": "target invisible",
    "dodging": "target dodging",
}


def get_attack_modifiers(conditions: list[str], character: dict | object | None = None, *, target_id=None, fear_visible=None) -> tuple[bool, bool]:
    advantage_sources, disadvantage_sources = get_attack_modifier_sources(conditions, character, target_id=target_id, fear_visible=fear_visible)
    return bool(advantage_sources), bool(disadvantage_sources)


def get_defense_modifiers(conditions: list[str]) -> tuple[bool, bool]:
    advantage_sources, disadvantage_sources = get_defense_modifier_sources(conditions)
    return bool(advantage_sources), bool(disadvantage_sources)


def get_attack_modifier_sources(
    conditions: list[str],
    character: dict | object | None = None,
    *, target_id=None, fear_visible=None,
) -> tuple[list[str], list[str]]:
    conditions = normalize_conditions(conditions)
    advantage_sources = _condition_sources(conditions, ATTACK_ADVANTAGE_SOURCES)
    disadvantage_sources = _condition_sources(conditions, ATTACK_DISADVANTAGE_SOURCES)
    if fear_visible is False:
        disadvantage_sources = [reason for reason in disadvantage_sources if reason != 'attacker frightened']
    if has_exhaustion_effect(character, "attack_save_disadvantage"):
        disadvantage_sources.append("attacker exhaustion")
    from services.combat_source_maneuver_service import goading_disadvantage
    if goading_disadvantage(character, target_id):
        disadvantage_sources.append('goading attack: another target')
    from services.combat_chill_touch_service import undead_attack_disadvantage
    if undead_attack_disadvantage(character, target_id):
        disadvantage_sources.append('chill touch: original caster')
    return advantage_sources, disadvantage_sources


def get_defense_modifier_sources(conditions: list[str]) -> tuple[list[str], list[str]]:
    conditions = normalize_conditions(conditions)
    return (
        _condition_sources(conditions, DEFENSE_ADVANTAGE_SOURCES),
        _condition_sources(conditions, DEFENSE_DISADVANTAGE_SOURCES),
    )


def _condition_sources(conditions: list[str], source_map: dict[str, str]) -> list[str]:
    sources: list[str] = []
    for condition in conditions:
        source = source_map.get(condition)
        if source and source not in sources:
            sources.append(source)
    return sources


def check_concentration(character_dict: dict, damage: int) -> Optional[dict]:
    if not character_dict.get("concentration") or damage <= 0:
        return None

    from services.dnd_rules import roll_saving_throw
    dc = max(10, damage // 2)

    derived = character_dict.get("derived", {})
    has_war_caster = has_feat_effect(
        derived,
        "War Caster",
        "concentration_advantage",
    ) or derived.get("subclass_effects", {}).get("concentration_advantage", False)
    roll_result = roll_saving_throw(character_dict, "con", dc, advantage=has_war_caster)

    return {
        "required": True,
        "dc": dc,
        "spell_name": character_dict["concentration"],
        "broke": not roll_result["success"],
        "roll_result": roll_result,
        "war_caster": has_war_caster,
    }
