from __future__ import annotations

from typing import Any
from uuid import uuid4
from services.armor_proficiency_service import armor_roll_context
from services.artificer_initiate_service import (
    RESOURCE_KEY as ARTIFICER_RESOURCE_KEY, SLOT_SOURCE as ARTIFICER_SLOT, SOURCE_ID as ARTIFICER_FREE,
    knows as artificer_initiate_knows,
    resource_result as artificer_initiate_resource,
)
from services.dnd_dice import roll_dice

from sqlalchemy.orm.attributes import flag_modified

from services.combat_damage_service import normalize_damage_type
from services.combat_absorb_elements_service import apply_absorb_elements_state
from services.combat_tactical_service import terrain_kind
from services.dnd_rules import (
    _normalize_class,
    get_effective_hp_max,
    get_temporary_hp,
    get_wild_shape_hp,
    normalize_conditions,
    roll_saving_throw,
)


SLOT_LEVELS: dict[str, int] = {
    "1st": 1,
    "2nd": 2,
    "3rd": 3,
    "4th": 4,
    "5th": 5,
    "6th": 6,
    "7th": 7,
    "8th": 8,
    "9th": 9,
}

COUNTERSPELL_NAMES = {
    "counterspell",
    "counter-spell",
    "counter spell",
    "Counterspell",
    "Counter Spell",
    "反制法术",
    "反制法術",
}

COUNTERSPELL_RANGE_SQUARES = 12
SIGHT_BLOCKING_TERRAIN = {"wall", "opaque", "blocking", "blocker", "total_cover"}

ABSORB_ELEMENTS_NAMES = {
    "absorb elements",
    "absorb_elements",
    "Absorb Elements",
    "吸收元素",
}
ABSORB_ELEMENTS_DAMAGE_TYPES = {"acid", "cold", "fire", "lightning", "thunder"}
ABSORB_ELEMENTS_FREE_SOURCES = {'magic_initiate', ARTIFICER_FREE}


class CuttingWordsError(ValueError):
    pass


def _optional_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _snapshot_dict(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return dict(value)
    return None


def _snapshot_list(value: Any) -> list[Any] | None:
    if isinstance(value, list):
        return list(value)
    return None


def _flag_json_modified(character: Any, field: str) -> None:
    try:
        flag_modified(character, field)
    except Exception:
        pass


def _coerce_non_negative_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _parse_die_faces(die: Any) -> int:
    text = str(die or "").strip().lower()
    if text.startswith("d"):
        text = text[1:]
    try:
        faces = int(text)
    except (TypeError, ValueError) as exc:
        raise CuttingWordsError("Invalid Cutting Words die.") from exc
    if faces not in {6, 8, 10, 12}:
        raise CuttingWordsError("Invalid Cutting Words die.")
    return faces


def _normalize_cutting_words_roll(value: Any, die_faces: int) -> int:
    try:
        roll = int(value)
    except (TypeError, ValueError) as exc:
        raise CuttingWordsError("cutting_words_roll must be an integer.") from exc
    if roll < 1 or roll > die_faces:
        raise CuttingWordsError(f"cutting_words_roll must be between 1 and {die_faces}.")
    return roll


def get_cutting_words_die(character: Any) -> str | None:
    if not character_can_use_cutting_words(character):
        return None
    derived = dict(getattr(character, "derived", None) or {})
    subclass_effects = dict(derived.get("subclass_effects") or {})
    die = str(subclass_effects.get("inspiration_die") or "d6").strip().lower()
    try:
        _parse_die_faces(die)
    except CuttingWordsError:
        return "d6"
    return die


def character_can_use_cutting_words(character: Any) -> bool:
    if not character:
        return False
    if _normalize_class(getattr(character, "char_class", "")) != "Bard":
        return False
    if int(getattr(character, "level", 1) or 1) < 3:
        return False
    resources = dict(getattr(character, "class_resources", None) or {})
    if _coerce_non_negative_int(resources.get("bardic_inspiration_remaining", 0)) <= 0:
        return False

    derived = dict(getattr(character, "derived", None) or {})
    subclass_effects = dict(derived.get("subclass_effects") or {})
    if subclass_effects.get("cutting_words") or subclass_effects.get("lore_bard"):
        return True
    subclass = str(getattr(character, "subclass", "") or "").strip().lower()
    return "lore" in subclass or "知识" in subclass


def spend_cutting_words_resource(character: Any, *, cutting_words_roll: Any = None) -> dict[str, Any]:
    die = get_cutting_words_die(character)
    if not die:
        raise CuttingWordsError("Cutting Words is not available.")
    faces = _parse_die_faces(die)
    roll = roll_dice(f"1d{faces}")["total"] if cutting_words_roll is None else _normalize_cutting_words_roll(cutting_words_roll, faces)
    resources = dict(getattr(character, "class_resources", None) or {})
    remaining = _coerce_non_negative_int(resources.get("bardic_inspiration_remaining", 0))
    if remaining <= 0:
        raise CuttingWordsError("No Bardic Inspiration uses remaining.")
    resources["bardic_inspiration_remaining"] = remaining - 1
    character.class_resources = resources
    _flag_json_modified(character, "class_resources")
    return {
        "type": "cutting_words",
        "spent": True,
        "die": die,
        "roll": roll,
        "uses_remaining": remaining - 1,
    }


def calculate_cutting_words_prevention(
    pending_reaction: dict[str, Any] | None,
    *,
    cutting_words_roll: int,
) -> dict[str, Any]:
    events = list((pending_reaction or {}).get("events") or [])
    event = next(
        (
            item for item in events
            if bool(item.get("hit", True)) and _coerce_non_negative_int(item.get("damage", 0)) > 0
        ),
        None,
    )
    if not event:
        return {
            "attack_total_before": None,
            "attack_total_after": None,
            "target_ac": None,
            "blocked_attack": False,
            "hit_after": True,
            "original_damage": 0,
            "reduced_damage": 0,
            "damage_prevented": 0,
        }

    attack_total_before = int(event.get("attack_total") or 0)
    target_ac = int(event.get("target_ac") or 10)
    attack_total_after = attack_total_before - int(cutting_words_roll)
    is_crit = bool(event.get("is_crit"))
    blocked = (not is_crit) and attack_total_after < target_ac
    original_damage = _coerce_non_negative_int(event.get("damage", 0))
    reduced_damage = 0 if blocked else original_damage
    return {
        "attack_total_before": attack_total_before,
        "attack_total_after": attack_total_after,
        "target_ac": target_ac,
        "blocked_attack": blocked,
        "hit_after": not blocked,
        "original_damage": original_damage,
        "reduced_damage": reduced_damage,
        "damage_prevented": original_damage - reduced_damage,
    }


def calculate_cutting_words_damage_prevention(
    pending_reaction: dict[str, Any] | None,
    *,
    cutting_words_roll: int,
) -> dict[str, Any]:
    for index, event in enumerate((pending_reaction or {}).get("events") or []):
        rebuke = (pending_reaction or {}).get('active_rebuke_event') or {}
        original_damage = _coerce_non_negative_int((rebuke.get('damage_roll') or {}).get('total', event.get("damage", 0)))
        if not event.get("hit", True) or original_damage <= 0:
            continue
        roll = max(0, int(cutting_words_roll or 0))
        reduced_damage = max(0, original_damage - roll)
        return {
            "damage_type": normalize_damage_type(event.get("damage_type")) or None,
            "original_damage": original_damage,
            "reduced_damage": reduced_damage,
            "damage_roll_before": original_damage,
            "damage_roll_after": reduced_damage,
            "damage_prevented": original_damage - reduced_damage,
            "affected_attack_index": index,
        }
    return {
        "damage_type": None,
        "original_damage": 0,
        "reduced_damage": 0,
        "damage_roll_before": 0,
        "damage_roll_after": 0,
        "damage_prevented": 0,
        "affected_attack_index": None,
    }


def calculate_cutting_words_ability_check_prevention(
    check_roll: dict[str, Any] | None,
    *,
    cutting_words_roll: int,
) -> dict[str, Any]:
    total_before = int((check_roll or {}).get("total") or 0)
    roll = max(0, int(cutting_words_roll or 0))
    total_after = total_before - roll
    return {
        "check_total_before": total_before,
        "check_total_after": total_after,
        "check_prevented": roll,
    }


def build_pending_attack_reaction(
    *,
    attacker_id: str,
    attacker_name: str,
    target_id: str,
    attack_events: list[dict[str, Any]] | None,
    allow_zero_damage: bool = False,
) -> dict[str, Any] | None:
    """Capture server-side hit facts; legacy captures may already have applied damage."""
    normalized_events = []
    for event in attack_events or []:
        damage = int(event.get("damage") or 0)
        if damage < 0 or (damage == 0 and not allow_zero_damage):
            continue
        normalized = {
            "attack_total": int(event.get("attack_total") or 0),
            "target_ac": int(event.get("target_ac") or 10),
            "damage": damage,
            "damage_type": normalize_damage_type(event.get("damage_type")) or None,
            "hp_before": event.get("hp_before"),
            "hp_after": event.get("hp_after"),
            "hit": bool(event.get("hit", True)),
            "is_crit": bool(event.get("is_crit", False)),
            "is_fumble": bool(event.get("is_fumble", False)),
            "selected_d20": event.get("selected_d20") or event.get("d20"),
            "forced_crit": event.get("forced_crit"),
        }
        for key in (
            "temporary_hp_before",
            "temporary_hp_after",
            "wild_shape_hp_before",
            "wild_shape_hp_after",
        ):
            value = _optional_int(event.get(key))
            if value is not None:
                normalized[key] = value
        for key in ("class_resources_before", "condition_durations_before"):
            value = _snapshot_dict(event.get(key))
            if value is not None:
                normalized[key] = value
        conditions_before = _snapshot_list(event.get("conditions_before"))
        if conditions_before is not None:
            normalized["conditions_before"] = conditions_before
        normalized_events.append(normalized)

    if not normalized_events:
        return None

    hp_before_values = [
        _optional_int(event.get("hp_before"))
        for event in normalized_events
        if _optional_int(event.get("hp_before")) is not None
    ]
    temporary_hp_before_values = [
        event["temporary_hp_before"]
        for event in normalized_events
        if "temporary_hp_before" in event
    ]
    wild_shape_hp_before_values = [
        event["wild_shape_hp_before"]
        for event in normalized_events
        if "wild_shape_hp_before" in event
    ]
    first_resource_snapshot = next(
        (event["class_resources_before"] for event in normalized_events if "class_resources_before" in event),
        None,
    )
    first_conditions_snapshot = next(
        (event["conditions_before"] for event in normalized_events if "conditions_before" in event),
        None,
    )
    first_durations_snapshot = next(
        (
            event["condition_durations_before"]
            for event in normalized_events
            if "condition_durations_before" in event
        ),
        None,
    )

    return {
        "pending_reaction_id": str(uuid4()),
        "trigger": "incoming_attack",
        "attacker_id": str(attacker_id),
        "attacker_name": attacker_name,
        "target_id": str(target_id),
        "incoming_damage": sum(event["damage"] for event in normalized_events),
        "target_hp_before_damage": max(hp_before_values) if hp_before_values else None,
        "target_temporary_hp_before_damage": (
            max(temporary_hp_before_values) if temporary_hp_before_values else None
        ),
        "target_wild_shape_hp_before_damage": (
            max(wild_shape_hp_before_values) if wild_shape_hp_before_values else None
        ),
        "target_class_resources_before_damage": first_resource_snapshot,
        "target_conditions_before_damage": first_conditions_snapshot,
        "target_condition_durations_before_damage": first_durations_snapshot,
        "events": normalized_events,
    }


def _normalized_spell_key(value: Any) -> str:
    return str(value or "").strip().lower().replace("_", " ").replace("-", " ")


def _reaction_spell_keys(character: Any) -> set[str]:
    from services.spell_reference_service import character_reaction_spell_names

    return {_normalized_spell_key(spell) for spell in character_reaction_spell_names(character)}


def character_knows_counterspell(character: Any) -> bool:
    available = _reaction_spell_keys(character)
    return any(_normalized_spell_key(name) in available for name in COUNTERSPELL_NAMES)


def character_knows_absorb_elements(character: Any) -> bool:
    available = _reaction_spell_keys(character)
    return any(_normalized_spell_key(name) in available for name in ABSORB_ELEMENTS_NAMES)


def _absorb_elements_initiate_class(character):
    from services.character_feat_service import magic_initiate_learning
    from services.spell_reference_service import character_spell_index

    entries = magic_initiate_learning(getattr(character, 'feats', None))
    if not entries:
        return None
    index = character_spell_index(character)
    spell_id = index.identity_id('Absorb Elements')
    return next((entry['spellcasting_class'] for entry in entries
        if spell_id and entry['spellcasting_class'] in {'Druid', 'Sorcerer', 'Wizard'}
        and index.identity_id(entry['spell']) == spell_id), None)


def available_absorb_elements_feat(character):
    from services.magic_initiate_spell_service import magic_initiate_spell_resource

    if (getattr(character, 'class_resources', None) or {}).get('wild_shape_active'):
        return None
    if not _absorb_elements_initiate_class(character):
        return None
    resource = magic_initiate_spell_resource(character, spell_name='Absorb Elements',
        spell={'name_en': 'Absorb Elements', 'level': 1}, spell_level=1)
    return resource if resource and resource['uses_remaining'] > 0 else None


def absorb_elements_resources(character):
    """Describe the distinct class slots and feat use for a new reaction."""
    from services.dnd_rules import _normalize_class

    slots = getattr(character, 'spell_slots', None) or {}
    result = []
    if character_knows_absorb_elements(character) or (
            _normalize_class(getattr(character, 'char_class', '')) == 'Sorcerer'
            and _absorb_elements_initiate_class(character) == 'Sorcerer'):
        result.extend({'spell_slot_level': level, 'slot_level': key, 'slots_remaining': int(slots[key])}
            for key, level in SLOT_LEVELS.items() if choose_absorb_elements_slot(slots, level))
    if resource := available_absorb_elements_feat(character):
        result.append({'spell_slot_level': 1, 'slot_level': None,
            'absorb_elements_source': resource['resource_source'], **resource})
    if (not (getattr(character, 'class_resources', None) or {}).get('wild_shape_active')
            and artificer_initiate_knows(character, 'Absorb Elements')):
        resource = artificer_initiate_resource(character)
        if resource['uses_remaining']:
            result.append({'spell_slot_level': 1, 'slot_level': None,
                'absorb_elements_source': ARTIFICER_FREE, **resource})
        result.extend({'spell_slot_level': level, 'slot_level': key, 'slots_remaining': int(slots[key]),
            'absorb_elements_source': ARTIFICER_SLOT, 'resource_source': ARTIFICER_SLOT}
            for key, level in SLOT_LEVELS.items() if choose_absorb_elements_slot(slots, level))
    return result


def choose_absorb_elements_resource(character, *, slot_level=None, absorb_elements_source=None):
    if absorb_elements_source == ARTIFICER_SLOT and slot_level is None:
        return None
    eligible = [row for row in absorb_elements_resources(character)
        if row.get('absorb_elements_source') == absorb_elements_source
        and (slot_level is None or row['spell_slot_level'] == slot_level)]
    return min(eligible, key=lambda row: row['spell_slot_level'], default=None)


def describe_absorb_elements_resource(resource, *, detailed=False):
    source = resource.get('absorb_elements_source')
    level = resource['spell_slot_level']
    if source in ABSORB_ELEMENTS_FREE_SOURCES:
        name = '魔法学徒' if source == 'magic_initiate' else '奇械师入门'
        rest = '，长休恢复' if detailed else ''
        return f'吸收元素 · {name}', f"反应 + {name}次数（剩余{resource['uses_remaining']}{rest}）"
    name = f'吸收元素 · {level}环' if source is None else f'吸收元素 · 奇械师入门 · {level}环'
    remaining = f"（剩余{resource['slots_remaining']}）" if detailed else ''
    return name, f'反应 + {level}环法术位{remaining}'


def artificer_absorb_offer(options):
    free = any(row.get('absorb_elements_source') == ARTIFICER_FREE for row in options)
    slots = sorted({row['spell_slot_level'] for row in options if row.get('absorb_elements_source') == ARTIFICER_SLOT})
    return {'free': free, 'slots': slots} if free or slots else None


def absorb_elements_feat_offered(marker, source, level):
    if source == 'magic_initiate':
        return marker.get('initial_magic_initiate') is True
    artificer = marker.get('initial_artificer_choices') or {}
    if source == ARTIFICER_FREE:
        return artificer.get('free') is True
    return source == ARTIFICER_SLOT and level in artificer.get('slots', ())


def absorb_elements_paid_source_matches(request, payment):
    source = request.get('absorb_elements_source')
    if source != payment.get('absorb_elements_source') or source != payment.get('resource_source'):
        return False
    if source is None:
        return True
    if source in ABSORB_ELEMENTS_FREE_SOURCES:
        if source == ARTIFICER_FREE and (payment.get('resource_key') != ARTIFICER_RESOURCE_KEY
                or payment.get('uses_remaining') != 0):
            return False
        return (request.get('spell_slot_level') is None and payment.get('slot_used') is None
            and payment.get('slot_level') == 1)
    level = request.get('spell_slot_level')
    return (source == ARTIFICER_SLOT and type(level) is int and level == payment.get('slot_level')
        and SLOT_LEVELS.get(payment.get('slot_used')) == level)


def matches_absorb_elements_option(options, resource, metamagic, *, damage_type=None):
    return resource is not None and any(option.get('spell_slot_level') == resource['spell_slot_level']
        and option.get('absorb_elements_source') == resource.get('absorb_elements_source')
        and option.get('metamagic') == metamagic
        and (damage_type is None or option.get('absorb_elements_damage_type') == damage_type) for option in options)


def character_knows_shield(character: Any) -> bool:
    return bool(_reaction_spell_keys(character) & {'shield', '护盾', '护盾术'})


def choose_counterspell_slot(
    spell_slots: dict[str, Any] | None,
    countered_spell_level: int,
) -> tuple[str, int] | None:
    """Choose the lowest useful Counterspell slot, preferring automatic counters."""
    slots = dict(spell_slots or {})
    target_level = max(int(countered_spell_level or 0), 3)
    available = [
        (key, level)
        for key, level in SLOT_LEVELS.items()
        if level >= 3 and int(slots.get(key) or 0) > 0
    ]
    if not available:
        return None

    auto_slots = [(key, level) for key, level in available if level >= target_level]
    if auto_slots:
        return min(auto_slots, key=lambda item: item[1])
    return min(available, key=lambda item: item[1])


def choose_absorb_elements_slot(
    spell_slots: dict[str, Any] | None, slot_level: int | None = None,
) -> tuple[str, int] | None:
    """Keep the legacy lowest-slot default; an explicit choice never falls back."""
    if slot_level is not None and (type(slot_level) is not int or not 1 <= slot_level <= 9):
        return None
    slots = dict(spell_slots or {})
    available = [
        (key, level)
        for key, level in SLOT_LEVELS.items()
        if level >= 1 and int(slots.get(key) or 0) > 0
        and (slot_level is None or level == slot_level)
    ]
    if not available:
        return None
    return min(available, key=lambda item: item[1])


def build_pending_spell_reaction(
    *,
    caster_id: str,
    caster_name: str,
    reactor_id: str,
    spell_name: str,
    spell_level: int,
    spell_target_id: str | None,
    decision: dict[str, Any],
    decided_reason: str,
) -> dict[str, Any]:
    from services.combat_spell_reference_service import execution_identity_fields
    return {
        "pending_reaction_id": str(uuid4()),
        "trigger": "spell_cast",
        "caster_id": str(caster_id),
        "caster_name": caster_name,
        "reactor_id": str(reactor_id),
        "spell_name": spell_name,
        **execution_identity_fields(spell_name),
        "spell_level": int(spell_level or 0),
        "spell_target_id": str(spell_target_id) if spell_target_id is not None else None,
        "decision": dict(decision or {}),
        "decided_reason": decided_reason or "",
    }


def _position(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    if "x" not in value or "y" not in value:
        return None
    return value


def _distance_squares(pos_a: dict[str, Any], pos_b: dict[str, Any]) -> int:
    return max(
        abs(int(pos_a.get("x", 0)) - int(pos_b.get("x", 0))),
        abs(int(pos_a.get("y", 0)) - int(pos_b.get("y", 0))),
    )


def _line_cells_between(pos_a: dict[str, Any], pos_b: dict[str, Any]) -> list[str]:
    ax, ay = int(pos_a.get("x", 0)), int(pos_a.get("y", 0))
    bx, by = int(pos_b.get("x", 0)), int(pos_b.get("y", 0))
    dx = bx - ax
    dy = by - ay
    steps = max(abs(dx), abs(dy))
    if steps <= 1:
        return []

    cells = []
    for step in range(1, steps):
        cx = ax + round(dx * step / steps)
        cy = ay + round(dy * step / steps)
        cells.append(f"{cx}_{cy}")
    return cells


def _conditions(value: Any) -> list[str]:
    if isinstance(value, dict):
        raw = value.get("conditions") or []
    else:
        raw = getattr(value, "conditions", None) or []
    return normalize_conditions(raw)


def resolve_counterspell_eligibility(
    *,
    reactor: Any,
    caster_id: str | None,
    combat: Any | None = None,
    caster_conditions: list[str] | None = None,
    range_squares: int = COUNTERSPELL_RANGE_SQUARES,
) -> dict[str, Any]:
    """Return whether a reactor can see a spellcaster within Counterspell range."""
    result = {
        "can_counterspell": True,
        "reason": None,
        "distance_squares": None,
        "distance_ft": None,
        "range_squares": int(range_squares),
        "range_ft": int(range_squares) * 5,
        "visible": True,
    }
    if not reactor or not caster_id:
        result.update({
            "can_counterspell": False,
            "reason": "missing_reactor_or_caster",
        })
        return result

    reactor_conditions = _conditions(reactor)
    normalized_caster_conditions = normalize_conditions(caster_conditions or [])
    if "blinded" in reactor_conditions:
        result.update({
            "can_counterspell": False,
            "reason": "reactor_blinded",
            "visible": False,
        })
        return result
    if {"invisible", "hidden"} & set(normalized_caster_conditions):
        result.update({
            "can_counterspell": False,
            "reason": "caster_not_visible",
            "visible": False,
        })
        return result

    positions = dict(getattr(combat, "entity_positions", None) or {}) if combat else {}
    reactor_pos = _position(positions.get(str(getattr(reactor, "id", ""))))
    caster_pos = _position(positions.get(str(caster_id)))
    if not reactor_pos or not caster_pos:
        return result

    distance = _distance_squares(reactor_pos, caster_pos)
    result["distance_squares"] = distance
    result["distance_ft"] = distance * 5
    if distance > int(range_squares):
        result.update({
            "can_counterspell": False,
            "reason": "out_of_range",
        })
        return result

    grid_data = dict(getattr(combat, "grid_data", None) or {})
    for cell in _line_cells_between(reactor_pos, caster_pos):
        if terrain_kind(grid_data.get(cell, "")) in SIGHT_BLOCKING_TERRAIN:
            result.update({
                "can_counterspell": False,
                "reason": "caster_not_visible",
                "visible": False,
            })
            return result

    return result


def calculate_counterspell_result(
    *,
    countered_spell_level: int,
    counterspell_slot_level: int,
    roll_dice_func,
    caster_derived: dict[str, Any] | None = None,
    caster: dict | object | None = None,
    fear_visible: bool | None = None,
) -> dict[str, Any]:
    """Resolve the 2014 Counterspell check for spells above the slot used."""
    spell_level = int(countered_spell_level or 0)
    slot_level = int(counterspell_slot_level or 3)
    if spell_level <= slot_level:
        return {
            "success": True,
            "automatic": True,
            "dc": None,
            "d20": None,
            "modifier": 0,
            "total": None,
        }

    from services.combat_core_spell_service import field
    from services.dnd_character_rules import (
        get_ability_check_disadvantage_reasons, get_effective_derived, proficiency_bonus,
    )

    derived = caster_derived or {}
    if caster is not None and caster_derived is None:
        derived = get_effective_derived(caster)
    spell_ability = derived.get("spell_ability")
    modifier = 0
    if spell_ability:
        modifier = int((derived.get("ability_modifiers") or {}).get(spell_ability, 0) or 0)
    cls = _normalize_class(field(caster, "char_class", ""))
    level = int(field(caster, "level", 1) or 1)
    subclass = str(field(caster, "subclass") or "").casefold()
    proficiency = int(derived.get("proficiency_bonus") or proficiency_bonus(level))
    feature_bonus = 0
    if cls == "Wizard" and level >= 10 and any(name in subclass for name in ("abjuration", "防护", "防護")):
        feature_bonus = proficiency
    elif cls == "Bard" and level >= 2:
        feature_bonus = proficiency // 2

    reasons = get_ability_check_disadvantage_reasons(caster, spell_ability)
    if fear_visible is False:
        reasons = [reason for reason in reasons if reason != "frightened"]
    rolls = [int((roll_dice_func("1d20").get("rolls") or [0])[0]) for _ in range(2 if reasons else 1)]
    d20 = min(rolls)
    dc = 10 + spell_level
    total = d20 + modifier + feature_bonus
    result = {
        "success": total >= dc,
        "automatic": False,
        "dc": dc,
        "d20": d20,
        "modifier": modifier,
        "total": total,
    }
    if caster is not None:
        result.update(ability=spell_ability, feature_bonus=feature_bonus, rolls=rolls,
                      disadvantage_reasons=reasons)
    return result


async def _older_authored_counterspell_stats(db, session, caster):
    """Recover the class ability for an older trusted stat block without editing it."""
    if not isinstance(caster, dict) or (caster.get('derived') or {}).get('spell_ability') is not None:
        return None
    if caster.get('spell_ability') is not None or not caster.get('source_monster_id'):
        return None
    module_id = getattr(session, 'module_id', None)
    if not module_id:
        return None

    from models import Module
    from services.dnd_character_rules import get_effective_derived
    from services.game_combat_setup_service import authored_monster_spell_ability
    from services.module_content import get_module_content
    from services.physical_space_service import is_authored_module

    char_class = caster.get('char_class')
    ability = authored_monster_spell_ability({'char_class': char_class})
    if ability is None:
        return None
    module = await db.get(Module, module_id)
    if not is_authored_module(module):
        return None
    sources = [monster for monster in get_module_content(module).get('monsters') or []
        if isinstance(monster, dict) and monster.get('id') == caster['source_monster_id']]
    if len(sources) != 1:
        return None
    original_class = sources[0].get('char_class')
    if not isinstance(original_class, str) or _normalize_class(original_class.strip()) != _normalize_class(char_class.strip()):
        return None
    return {**get_effective_derived(caster), 'spell_ability': ability}


async def resolve_counterspell_result(db, session, combat, *, caster, countered_spell_level,
                                      counterspell_slot_level, roll_dice_func):
    """Read the caster's fear visibility and casting ability for a real check."""
    from services.combat_fear_service import fear_in_sight

    check_required = int(countered_spell_level or 0) > int(counterspell_slot_level or 3)
    derived = await _older_authored_counterspell_stats(db, session, caster) if check_required else None
    fear_visible = await fear_in_sight(db, caster, combat=combat, session=session) if check_required else None
    return calculate_counterspell_result(countered_spell_level=countered_spell_level,
        counterspell_slot_level=counterspell_slot_level, caster=caster, caster_derived=derived,
        roll_dice_func=roll_dice_func, fear_visible=fear_visible)


def calculate_shield_prevention(pending_reaction: dict[str, Any] | None) -> dict[str, Any]:
    """Return how much already-applied damage Shield turns back into a miss."""
    events = (pending_reaction or {}).get("events") or []
    bonus = 0 if 'shield_spell' in (pending_reaction or {}).get('target_conditions_before_damage', []) else 5
    blocked = [
        event
        for event in events
        if event.get("hit") and event.get('selected_d20') != 20
        and not (event.get('is_crit') and not event.get('forced_crit'))
        and int(event.get("attack_total") or 0) < int(event.get("target_ac") or 10) + bonus
    ]
    prevented = sum(int(event.get("damage") or 0) for event in blocked)
    return {
        "damage_prevented": prevented,
        "blocked_attacks": len(blocked),
    }


def available_shield_slots(character):
    """Shield may spend any available slot of level one or higher (2014)."""
    from services.dnd_rules import _normalize_class

    if not character_knows_shield(character):
        # Sorcerer Spellcasting uses known Sorcerer spells, including the feat's
        # spell. Wizards still use the ordinary preparation check.
        if _normalize_class(getattr(character, 'char_class', '')) != 'Sorcerer':
            return []
        origin, resource = _shield_initiate_resource(character)
        if origin != 'Sorcerer' or resource is None:
            return []
    slots = dict(character.spell_slots or {})
    return [(key, level) for key, level in sorted(SLOT_LEVELS.items(), key=lambda item: item[1])
        if level >= 1 and int(slots.get(key) or 0) > 0]


def _shield_initiate_resource(character):
    from services.character_feat_service import magic_initiate_learning
    from services.magic_initiate_spell_service import magic_initiate_spell_resource
    from services.spell_reference_service import canonical_spell_name
    from services.spell_service import spell_service

    learning = magic_initiate_learning(getattr(character, 'feats', None))
    if not learning:
        return None, None
    origin = learning[0]['spellcasting_class']
    spell = spell_service.get(canonical_spell_name('Shield')) or {}
    if origin not in spell.get('classes', []):
        return None, None
    return origin, magic_initiate_spell_resource(character, spell_name='Shield', spell=spell, spell_level=1)


def available_shield_feat(character):
    """Return the saved Magic Initiate use when Shield was learned from a valid list."""
    if (getattr(character, 'class_resources', None) or {}).get('wild_shape_active'):
        return None  # Beast Spells applies to the druid's own spells.
    _, resource = _shield_initiate_resource(character)
    return resource if resource and resource['uses_remaining'] > 0 else None


def apply_shield_spell(character, combat, *, slot_level=None, shield_source=None, component_others=(),
                       metamagic=None, session=None):
    """Pay and apply Shield when its parent has no counterspell window."""
    payment = pay_shield_spell(character, slot_level=slot_level, shield_source=shield_source,
        component_others=component_others, metamagic=metamagic, session=session)
    apply_paid_shield(character, combat, payment['slot_level'])
    return payment


def pay_shield_spell(character, *, slot_level=None, shield_source=None, component_others=(),
                     metamagic=None, session=None):
    """Pay a new Shield cast without applying its interruptible effect."""
    from fastapi import HTTPException
    from services.combat_reaction_component_service import require_reaction_components
    from services.magic_initiate_spell_service import (
        MAGIC_INITIATE_RESOURCE_SOURCE, MagicInitiateSpellError,
        build_magic_initiate_resource_result, consume_magic_initiate_spell_use,
    )
    if metamagic is None:
        require_reaction_components(character, 'shield', others=component_others)
    else:
        if metamagic != 'subtle' or (slot_level is None and shield_source is None):
            raise HTTPException(409, '精妙护盾术须选择一个可用法术位或魔法学徒次数。')
        from services.combat_reaction_component_service import subtle_reaction_error

        if error := subtle_reaction_error(session, character, 'shield'):
            raise HTTPException(409, error)
    if shield_source is not None:
        if shield_source != MAGIC_INITIATE_RESOURCE_SOURCE or slot_level is not None:
            raise HTTPException(409, '魔法学徒的护盾术使用一级施法，不可另选法术位。')
        if available_shield_feat(character) is None:
            raise HTTPException(409, '魔法学徒的护盾术次数已不可用；请刷新选择或放弃本次反应。')
        try:
            consume_magic_initiate_spell_use(character)
        except MagicInitiateSpellError as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc
        payment = {'slot_used': None, 'slot_level': 1, **build_magic_initiate_resource_result(character)}
    else:
        available = available_shield_slots(character)
        selected = next((entry for entry in available if slot_level is None or entry[1] == slot_level), None)
        if selected is None:
            raise HTTPException(409, '所选护盾术法术位已不可用；请刷新选择其他环级，或放弃本次反应。')
        slot_key, level = selected
        slots = dict(character.spell_slots or {})
        slots[slot_key] -= 1
        character.spell_slots = slots
        payment = {'slot_used': slot_key, 'slot_level': level}
    if metamagic == 'subtle':
        from services.metamagic_service import spend_metamagic

        spend_metamagic(character, metamagic)
        payment.update(metamagic=metamagic, sorcery_points_paid=1)
    return payment


def apply_paid_shield(character, combat, level):
    """Apply an already-paid, successfully resolved Shield."""
    from services.combat_death_save_service import turn_token
    conditions = list(character.conditions or [])
    if 'shield_spell' not in conditions:
        conditions.append('shield_spell')
    character.conditions = conditions
    character.condition_durations = {**(character.condition_durations or {}), 'shield_spell': {
        'rounds': 1, 'expires_on': 'turn_start',
        'applied_turn_token': turn_token(combat) if combat is not None else None, 'spell_level': level}}


def calculate_uncanny_dodge_prevention(pending_reaction: dict[str, Any] | None) -> dict[str, Any]:
    """Return the damage prevented by halving the first qualifying attack."""
    for event in (pending_reaction or {}).get("events") or []:
        damage = int(event.get("damage") or 0)
        if event.get("hit") and damage > 0:
            reduced_damage = damage // 2
            return {
                "original_damage": damage,
                "reduced_damage": reduced_damage,
                "damage_prevented": damage - reduced_damage,
            }
    return {
        "original_damage": 0,
        "reduced_damage": 0,
        "damage_prevented": 0,
    }


def absorb_elements_damage_choices(pending_reaction, character=None):
    """List positive damage types from the first qualifying injury in the window."""
    pending = pending_reaction or {}
    captured_types = pending.get('_absorb_elements_damage_types')
    for index, event in enumerate(pending.get('events') or []):
        if not event.get('hit'):
            continue
        if pending.get('damage_basis') == 'raw_v1':
            from services.combat_damage_origin_service import group_damage_origins
            from services.combat_resistance_service import resolve_typed_damage_resistance
            parts = group_damage_origins(event.get('damage_components') or [event],
                default_type=event.get('damage_type'))
            before = resolve_typed_damage_resistance(character, parts)
            choices = []
            for component in before['components']:
                kind, current = component['damage_type'], component['damage_after_resistance']
                if kind not in ABSORB_ELEMENTS_DAMAGE_TYPES or current <= 0:
                    continue
                after = resolve_typed_damage_resistance(character, parts, additional_resistance=kind)
                reduced = next(part['damage_after_resistance'] for part in after['components']
                    if part['damage_type'] == kind)
                choices.append({'damage_type': kind, 'original_damage': current, 'reduced_damage': reduced,
                    'damage_prevented': current - reduced, 'affected_attack_index': index})
            if choices:
                return [choice for choice in choices
                    if captured_types is None or choice['damage_type'] in captured_types]
            continue
        damage = int(event.get('damage') or 0)
        kind = normalize_damage_type(event.get('damage_type'))
        if damage > 0 and kind in ABSORB_ELEMENTS_DAMAGE_TYPES:
            reduced = damage // 2
            return [{'damage_type': kind, 'original_damage': damage, 'reduced_damage': reduced,
                'damage_prevented': damage - reduced, 'affected_attack_index': index}]
    return []


def calculate_absorb_elements_prevention(pending_reaction, character=None, *, damage_type=None):
    """Resolve one original injury type, retaining the oldest client's default."""
    choices = absorb_elements_damage_choices(pending_reaction, character)
    return next((choice for choice in choices if damage_type is None or choice['damage_type'] == damage_type),
        {'damage_type': None, 'original_damage': 0, 'reduced_damage': 0,
         'damage_prevented': 0, 'affected_attack_index': None})


def require_absorb_elements_damage(pending_reaction, character, req, *, missing_status=409):
    from fastapi import HTTPException

    damage_type = getattr(req, 'absorb_elements_damage_type', None)
    choice = calculate_absorb_elements_prevention(pending_reaction, character, damage_type=damage_type)
    if choice['damage_type'] is None:
        raise HTTPException(409 if damage_type else missing_status, '所选元素并非原伤害中可吸收的类型，请刷新或放弃。')
    return choice


def calculate_reaction_save(
    target_derived: dict[str, Any] | None,
    *,
    ability: str,
    dc: int,
    d20: int,
    conditions: list[str] | None = None,
    condition_durations: dict[str, Any] | None = None,
    target=None,
) -> dict[str, Any]:
    """Resolve a saving throw detail for reaction spells such as Hellish Rebuke."""
    return roll_saving_throw(
        {
            **armor_roll_context(target),
            "derived": target_derived or {},
            "conditions": conditions or [],
            "condition_durations": condition_durations or {},
        },
        ability,
        int(dc),
        d20_roller=lambda _expr: {"rolls": [int(d20)], "total": int(d20)},
    )


def calculate_hellish_rebuke_damage(base_damage: int, save_detail: dict[str, Any] | None) -> dict[str, int | bool]:
    """Hellish Rebuke deals half fire damage on a successful DEX save."""
    rolled_damage = max(int(base_damage or 0), 0)
    saved = bool((save_detail or {}).get("success"))
    damage_dealt = rolled_damage // 2 if saved else rolled_damage
    return {
        "rolled_damage": rolled_damage,
        "damage_dealt": damage_dealt,
        "save_success": saved,
    }


def _restore_temporary_hp_snapshot(
    character: Any,
    *,
    amount: int,
    pending_reaction: dict[str, Any] | None,
) -> None:
    snapshot = _snapshot_dict((pending_reaction or {}).get("target_class_resources_before_damage")) or {}
    resources = dict(getattr(character, "class_resources", None) or {})
    resources["temporary_hp"] = amount
    resources.pop("temp_hp", None)
    source = snapshot.get("temporary_hp_source", resources.get("temporary_hp_source", "generic"))
    resources["temporary_hp_source"] = source
    for key in (
        "armor_of_agathys_active",
        "armor_of_agathys_damage",
        "armor_of_agathys_spell_level",
    ):
        if key in snapshot:
            resources[key] = snapshot[key]
    character.class_resources = resources
    _flag_json_modified(character, "class_resources")

    if source == "armor_of_agathys":
        before_conditions = _snapshot_list(
            (pending_reaction or {}).get("target_conditions_before_damage")
        ) or []
        if "armor_of_agathys" in before_conditions:
            conditions = list(getattr(character, "conditions", None) or [])
            if "armor_of_agathys" not in conditions:
                conditions.append("armor_of_agathys")
            character.conditions = conditions
            _flag_json_modified(character, "conditions")

        before_durations = _snapshot_dict(
            (pending_reaction or {}).get("target_condition_durations_before_damage")
        ) or {}
        if "armor_of_agathys" in before_durations:
            durations = dict(getattr(character, "condition_durations", None) or {})
            durations["armor_of_agathys"] = before_durations["armor_of_agathys"]
            character.condition_durations = durations
            _flag_json_modified(character, "condition_durations")


def _restore_wild_shape_hp_snapshot(
    character: Any,
    *,
    amount: int,
    pending_reaction: dict[str, Any] | None,
) -> None:
    snapshot = _snapshot_dict((pending_reaction or {}).get("target_class_resources_before_damage")) or {}
    resources = dict(getattr(character, "class_resources", None) or {})
    active_form = snapshot.get("wild_shape_active") or resources.get("wild_shape_active")
    if active_form and amount > 0:
        resources["wild_shape_active"] = active_form
        resources["wild_shape_hp"] = amount
    character.class_resources = resources
    _flag_json_modified(character, "class_resources")


def restore_prevented_damage(character, pending_reaction: dict[str, Any] | None, damage_prevented: int) -> dict[str, int]:
    """Retroactively restore HP without exceeding the pre-attack HP snapshot."""
    before_hp = int(character.hp_current or 0)
    if (pending_reaction or {}).get("resolution_stage") == "before_damage":
        # New hits are unapplied. The command will settle the remaining damage
        # once; legacy saves below still need their already-applied HP restored.
        return {"hp_before_reaction": before_hp, "hp_after_reaction": before_hp, "hp_restored": 0}
    before_temporary_hp = get_temporary_hp(character)
    before_wild_shape_hp = get_wild_shape_hp(character)
    hp_max = get_effective_hp_max(character, (character.derived or {}).get("hp_max", before_hp))
    pre_attack_cap = (pending_reaction or {}).get("target_hp_before_damage")
    if not isinstance(pre_attack_cap, int):
        pre_attack_cap = hp_max
    cap = min(hp_max, pre_attack_cap)
    remaining_restore = max(int(damage_prevented or 0), 0)

    hp_restored = min(max(0, cap - before_hp), remaining_restore)
    after_hp = before_hp + hp_restored
    character.hp_current = after_hp

    if after_hp > 0 and pre_attack_cap > 0:
        if getattr(character, "death_saves", None) is not None:
            character.death_saves = None
        conditions = list(getattr(character, "conditions", None) or [])
        if "unconscious" in conditions:
            character.conditions = [condition for condition in conditions if condition != "unconscious"]
            _flag_json_modified(character, "conditions")

    remaining_restore -= hp_restored

    temporary_hp_restored = 0
    temporary_hp_cap = _optional_int(
        (pending_reaction or {}).get("target_temporary_hp_before_damage")
    )
    if remaining_restore > 0 and temporary_hp_cap is not None:
        temporary_hp_restored = min(
            max(0, temporary_hp_cap - before_temporary_hp),
            remaining_restore,
        )
        if temporary_hp_restored > 0:
            _restore_temporary_hp_snapshot(
                character,
                amount=before_temporary_hp + temporary_hp_restored,
                pending_reaction=pending_reaction,
            )
            remaining_restore -= temporary_hp_restored

    wild_shape_hp_restored = 0
    wild_shape_hp_cap = _optional_int(
        (pending_reaction or {}).get("target_wild_shape_hp_before_damage")
    )
    if remaining_restore > 0 and wild_shape_hp_cap is not None:
        wild_shape_hp_restored = min(
            max(0, wild_shape_hp_cap - before_wild_shape_hp),
            remaining_restore,
        )
        if wild_shape_hp_restored > 0:
            _restore_wild_shape_hp_snapshot(
                character,
                amount=before_wild_shape_hp + wild_shape_hp_restored,
                pending_reaction=pending_reaction,
            )

    result = {
        "hp_before_reaction": before_hp,
        "hp_after_reaction": after_hp,
        "hp_restored": hp_restored,
    }
    if temporary_hp_cap is not None or before_temporary_hp > 0:
        result.update({
            "temporary_hp_before_reaction": before_temporary_hp,
            "temporary_hp_after_reaction": get_temporary_hp(character),
            "temporary_hp_restored": temporary_hp_restored,
        })
    if wild_shape_hp_cap is not None or before_wild_shape_hp > 0:
        result.update({
            "wild_shape_hp_before_reaction": before_wild_shape_hp,
            "wild_shape_hp_after_reaction": get_wild_shape_hp(character),
            "wild_shape_hp_restored": wild_shape_hp_restored,
        })
    return result
