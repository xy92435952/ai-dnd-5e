"""Short-rest resource recovery shared by execution and read-only DM previews."""
from copy import deepcopy
from types import SimpleNamespace

from services.bardic_inspiration_service import BARDIC_RESOURCE_KEY
from services.dnd_rules import _normalize_class, get_effective_derived
from services.class_resource_rules import get_action_surge_uses, channel_divinity_capacity

SPELL_SLOT_LEVEL_KEYS = ["1st", "2nd", "3rd", "4th", "5th", "6th", "7th", "8th", "9th"]


def preview_short_rest_recovery(character) -> dict:
    """Compute conditional resource results on detached data; no dice or writes.

    This is not eligibility or a completed-rest receipt. The rest endpoint still
    owns consent, elapsed time, interruption and Hit Dice decisions.
    """
    shadow = SimpleNamespace(
        char_class=character.char_class,
        level=character.level,
        subclass=getattr(character, 'subclass', None),
        derived=deepcopy(character.derived or {}),
        spell_slots=deepcopy(character.spell_slots or {}),
    )
    resources = deepcopy(getattr(character, "class_resources", None) or {})
    if shadow.derived.get("caster_type") == "pact":
        shadow.spell_slots = dict(shadow.derived.get("spell_slots_max") or {})
    restore_short_rest_class_resources(shadow, resources)
    return {
        "requires_completed_rest": True,
        "class_resources_after": resources,
        "spell_slots_after": shadow.spell_slots,
        "automatic_hp_recovery": False,
    }


def restore_short_rest_class_resources(character, class_resources: dict) -> tuple[bool, dict]:
    cls_key = _normalize_class(character.char_class)
    changed = _expire_granted_bardic_inspiration(class_resources)
    if cls_key == "Fighter":
        class_resources["second_wind_used"] = False
        if character.level >= 2:
            class_resources["action_surge_used"] = False
            class_resources["action_surge_remaining"] = get_action_surge_uses(character.level)
        sub_effects = get_effective_derived(character).get("subclass_effects", {})
        if sub_effects.get("battle_master"):
            class_resources["superiority_dice_remaining"] = sub_effects.get("superiority_dice_max", 4)
        if sub_effects.get("samurai"):
            class_resources["fighting_spirit_remaining"] = sub_effects.get("fighting_spirit_uses", 1)
        return True, {}

    if cls_key == "Monk" and character.level >= 2:
        class_resources["ki_remaining"] = (character.derived or {}).get("subclass_effects", {}).get("ki_max", character.level)
        return True, {}

    if cls_key == "Bard" and character.level >= 5:
        cha_mod = (character.derived or {}).get("ability_modifiers", {}).get("cha", 3)
        class_resources["bardic_inspiration_remaining"] = max(1, cha_mod)
        return True, {}

    if cls_key in {"Cleric", "Paladin"}:
        class_resources["channel_divinity_used"] = False
        class_resources["channel_divinity_remaining"] = channel_divinity_capacity(cls_key, character.level)
        return True, {}

    if cls_key == "Druid":
        class_resources["wild_shape_remaining"] = 999 if character.level >= 20 else 2 if character.level >= 2 else 0
        class_resources.pop("wild_shape_rounds", None)
        class_resources.pop("wild_shape_active", None)
        class_resources.pop("wild_shape_hp", None)
        class_resources.pop("symbiotic_entity_active", None)
        slots_restored = _restore_druid_natural_recovery(character, class_resources)
        return True, slots_restored

    if cls_key == "Wizard":
        slots_restored = _restore_wizard_arcane_recovery(character, class_resources)
        return changed or bool(slots_restored), slots_restored

    if cls_key == "Warlock":
        return changed, {}

    return changed, {}


def _expire_granted_bardic_inspiration(class_resources: dict) -> bool:
    if BARDIC_RESOURCE_KEY not in class_resources:
        return False
    class_resources.pop(BARDIC_RESOURCE_KEY, None)
    return True


def _restore_druid_natural_recovery(character, class_resources) -> dict:
    if class_resources.get('natural_recovery_used'):
        return {}
    sub_effects = get_effective_derived(character).get("subclass_effects", {})
    if not (sub_effects.get("circle_of_land") and sub_effects.get("natural_recovery")):
        return {}

    max_slot_level = (character.level + 1) // 2
    recovery_budget = (character.level + 1) // 2
    recovered = _restore_expended_spell_slots(
        character,
        recovery_budget=recovery_budget,
        max_slot_level=min(max_slot_level, 5),
    )
    if recovered:
        class_resources['natural_recovery_used'] = True
    return recovered


def _restore_wizard_arcane_recovery(character, class_resources: dict) -> dict:
    if character.level < 1 or class_resources.get("arcane_recovery_used"):
        return {}

    slots_restored = _restore_expended_spell_slots(
        character,
        recovery_budget=max(1, (character.level + 1) // 2),
        max_slot_level=5,
    )
    if slots_restored:
        class_resources["arcane_recovery_used"] = True
    return slots_restored


def _restore_expended_spell_slots(
    character,
    *,
    recovery_budget: int,
    max_slot_level: int,
) -> dict:
    slots_max = (character.derived or {}).get("spell_slots_max", {})
    current_slots = dict(character.spell_slots or {})
    recovered: dict[str, int] = {}
    budget = max(0, int(recovery_budget or 0))
    highest_slot_level = min(max_slot_level, len(SPELL_SLOT_LEVEL_KEYS))
    for level in range(highest_slot_level, 0, -1):
        slot_key = SPELL_SLOT_LEVEL_KEYS[level - 1]
        cap = int(slots_max.get(slot_key, 0) or 0)
        current = int(current_slots.get(slot_key, 0) or 0)
        while current < cap and budget >= level:
            current += 1
            budget -= level
            recovered[slot_key] = recovered.get(slot_key, 0) + 1
        if recovered.get(slot_key):
            current_slots[slot_key] = current
    if recovered:
        character.spell_slots = current_slots
    return recovered


