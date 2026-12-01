from __future__ import annotations

from typing import Any

from sqlalchemy.orm.attributes import flag_modified

from services.artificer_initiate_service import (
    FEAT_SOURCES, SLOT_SOURCE, SOURCE_ID, knows as initiate_knows, remaining as initiate_remaining,
    resource_result as initiate_resource_result, spend as spend_initiate,
)
from services.dnd_rules import _normalize_class
from services.magic_initiate_spell_service import (
    MAGIC_INITIATE_RESOURCE_SOURCE, MagicInitiateSpellError, build_magic_initiate_resource_result,
    consume_magic_initiate_spell_use, magic_initiate_spell_uses_remaining,
)
from services.spell_service import SpellService, spell_service


class FeatherFallError(ValueError):
    pass


FEATHER_FALL_NAMES = {
    "feather fall",
    "featherfall",
    "feather-fall",
    "\u8dcc\u843d\u4e4b\u7fbd",
    "\u5760\u843d\u4e4b\u7fbd",
    "\u7fbd\u843d\u672f",
}

FEATHER_FALL_CLASSES = {"Bard", "Sorcerer", "Wizard"}
FEATHER_FALL_COMPONENT_SPELL = {'name_en': 'Feather Fall', 'level': 1}
FEATHER_FALL_FREE_SOURCES = {MAGIC_INITIATE_RESOURCE_SOURCE, SOURCE_ID}
FEATHER_FALL_SOURCE_LABELS = {
    MAGIC_INITIATE_RESOURCE_SOURCE: '魔法学徒', SOURCE_ID: '奇械师入门', SLOT_SOURCE: '奇械师入门',
}

FALL_DAMAGE_TYPES = {"fall", "falling"}
FALL_TEXT_TOKENS = {
    "fall",
    "falling",
    "fallen",
    "drop",
    "shaft",
    "pit",
    "chasm",
    "cliff",
    "ledge",
    "sinkhole",
    "\u8dcc\u843d",
    "\u5760\u843d",
    "\u6389\u843d",
    "\u5760\u4e0b",
    "\u843d\u7a74",
    "\u9677\u5751",
}


def is_fall_damage_event(event: dict[str, Any] | None) -> bool:
    """Return whether hazard/trap metadata represents a fall-damage trigger."""
    if not isinstance(event, dict):
        return False

    if any(_coerce_bool(event.get(key)) for key in (
        "is_fall",
        "fall",
        "falling",
        "fall_damage",
        "fall_trigger",
    )):
        return True

    if any(_positive_number(event.get(key)) for key in (
        "fall_distance",
        "fall_distance_ft",
        "fall_distance_feet",
        "height",
        "height_ft",
        "drop_distance",
        "drop_distance_ft",
    )):
        return True

    damage_type = _normalize_key(event.get("damage_type"))
    if damage_type in FALL_DAMAGE_TYPES:
        return True

    text_key = _event_text_key(event)
    if damage_type == "bludgeoning" and _contains_fall_token(text_key):
        return True
    return _contains_fall_token(text_key)


def character_knows_feather_fall(character: Any) -> bool:
    from services.spell_reference_service import character_reaction_spell_names

    names = character_reaction_spell_names(character, ("known_spells", "prepared_spells", "spellbook", "spells"))
    available = {_normalize_spell_key(name) for name in names}
    return any(_normalize_spell_key(name) in available for name in FEATHER_FALL_NAMES)


def _has_feather_fall_class_access(character: Any) -> bool:
    cls = _normalize_class(getattr(character, "char_class", ""))
    if cls in FEATHER_FALL_CLASSES or cls == 'Artificer':
        return True
    from services.third_caster_service import is_third_caster
    from services.third_caster_learning_service import third_caster_spell_access_error
    if not is_third_caster(cls, getattr(character, "subclass", None),
                           getattr(character, "level", 1)):
        return False
    spell = spell_service.get('跌落之羽')
    return bool(spell) and third_caster_spell_access_error(
        character, '跌落之羽', spell, 1, allow_magic_initiate=False,
    ) is None


def _available_feather_fall_slots(spell_slots):
    slots = spell_slots or {}
    return [(SpellService.slot_key(level), level) for level in range(1, 10)
            if _as_int(slots.get(SpellService.slot_key(level)), 0) > 0]


def choose_feather_fall_slot(spell_slots: dict[str, Any] | None) -> tuple[str, int] | None:
    return next(iter(_available_feather_fall_slots(spell_slots)), None)


def _feather_fall_initiate_class(character):
    from services.character_feat_service import magic_initiate_learning
    from services.spell_reference_service import character_spell_index

    choices = magic_initiate_learning(getattr(character, 'feats', None))
    if not choices:
        return None
    index = character_spell_index(character)
    return next((entry['spellcasting_class'] for entry in choices
        if entry['spellcasting_class'] in FEATHER_FALL_CLASSES
        and index.identity_id(entry['spell']) == '5e_2014:spell:feather-fall'), None)


def _feather_fall_cost(character, source, spell_slot_level=None):
    if source == MAGIC_INITIATE_RESOURCE_SOURCE:
        if spell_slot_level is not None:
            raise FeatherFallError('魔法学徒羽落术使用一环，不消耗法术位。')
        origin = _feather_fall_initiate_class(character)
        if not origin or not magic_initiate_spell_uses_remaining(character):
            raise FeatherFallError('魔法学徒的羽落术次数不可用。')
        return None, 1, origin
    if source in FEAT_SOURCES:
        if not initiate_knows(character, 'Feather Fall'):
            raise FeatherFallError('尚未通过奇械师入门学习羽落术。')
        if source == SOURCE_ID:
            if spell_slot_level is not None or not initiate_remaining(character):
                raise FeatherFallError('奇械师入门的羽落术免费次数不可用。')
            return None, 1, 'Artificer'
        if spell_slot_level is None:
            raise FeatherFallError('请选择奇械师入门羽落术使用的法术位环级。')
    elif source is None:
        if not _has_feather_fall_class_access(character):
            raise FeatherFallError("This character cannot cast Feather Fall.")
        cls = _normalize_class(getattr(character, 'char_class', ''))
        if not character_knows_feather_fall(character) and not (
                cls in {'Bard', 'Sorcerer'} and cls == _feather_fall_initiate_class(character)):
            raise FeatherFallError("Feather Fall is not known or prepared.")
    else:
        raise FeatherFallError('羽落术的施法来源无效。')
    available = _available_feather_fall_slots(getattr(character, 'spell_slots', None))
    slot = next((item for item in available if spell_slot_level is None or item[1] == spell_slot_level), None)
    if not slot:
        raise FeatherFallError('所选羽落术法术位已不可用，可重新选择或放弃。')
    slot_key, slot_level = slot
    return slot_key, slot_level, 'Artificer' if source == SLOT_SOURCE else None


def character_can_cast_feather_fall(
    character: Any,
    *,
    reaction_state: dict[str, Any] | None = None,
    component_others=(),
    session=None,
    metamagic=None,
    feather_fall_source=None,
    spell_slot_level=None,
) -> bool:
    if not character:
        return False
    if reaction_state and reaction_state.get("reaction_used"):
        return False
    if session is not None:
        from services.exploration_counter_context import budget
        if not session.combat_active and _entity_id(character) in budget(session).used:
            return False
    from services.combat_action_rules_service import can_take_reaction
    if not can_take_reaction(character):
        return False
    try:
        _, _, origin = _feather_fall_cost(character, feather_fall_source, spell_slot_level)
        _material_plan(character, component_others, session=session, metamagic=metamagic, origin=origin,
            source=feather_fall_source)
    except FeatherFallError:
        return False
    return True


def build_feather_fall_reaction_option(
    character: Any,
    fall_event: dict[str, Any] | None,
    *,
    targets: list[Any] | None = None,
    reaction_state: dict[str, Any] | None = None,
    component_others=(),
    session=None,
    metamagic=None,
    feather_fall_source=None,
    spell_slot_level=None,
) -> dict[str, Any] | None:
    if not is_fall_damage_event(fall_event):
        return None
    if not character_can_cast_feather_fall(character, reaction_state=reaction_state,
            component_others=component_others, session=session, metamagic=metamagic,
            feather_fall_source=feather_fall_source, spell_slot_level=spell_slot_level):
        return None
    slot_key, slot_level, _ = _feather_fall_cost(character, feather_fall_source, spell_slot_level)
    damage = fall_damage_amount(fall_event)
    option = {
        "id": "feather_fall",
        "name": "Feather Fall",
        "type": "feather_fall",
        "trigger": "fall_damage",
        "cost": f"{slot_key} spell slot + reaction",
        "slot_level": slot_key,
        "slot_level_number": slot_level,
        "damage_before": damage,
        "damage_after": 0,
        "damage_prevented": damage,
        "max_targets": 5,
        "target_ids": [_entity_id(target) for target in (targets or []) if _entity_id(target)],
    }
    label = FEATHER_FALL_SOURCE_LABELS.get(feather_fall_source)
    if feather_fall_source:
        option.update(feather_fall_source=feather_fall_source, resource_source=feather_fall_source)
        option['name'] = f'羽落术 · {label}'
    if feather_fall_source in FEATHER_FALL_FREE_SOURCES:
        resource = (initiate_resource_result(character) if feather_fall_source == SOURCE_ID
            else build_magic_initiate_resource_result(character))
        option.update(resource, cost=f"反应 + {label}次数（剩余{resource['uses_remaining']}，长休恢复）")
    else:
        option['spell_slot_level'] = slot_level
        option['slots_remaining'] = (getattr(character, 'spell_slots', None) or {}).get(slot_key, 0)
        if feather_fall_source == SLOT_SOURCE:
            option.update(name=f'羽落术 · {label} · {slot_level}环', cost=f'反应 + {slot_level}环法术位')
    if metamagic == 'subtle':
        name = f'精妙{option["name"]}' if label else '精妙羽落术'
        option.update(name=name, metamagic='subtle', cost=option['cost'] + ' + 1术法点',
            effect='仍需材料，符合可见条件时可被反制')
    return option


def build_feather_fall_reaction_options(character, fall_event, *, targets=None,
        reaction_state=None, component_others=(), session=None):
    slot_levels = [level for _, level in _available_feather_fall_slots(getattr(character, 'spell_slots', None))]
    return [
        option for mode in (None, 'subtle')
        for source in (None, MAGIC_INITIATE_RESOURCE_SOURCE, SOURCE_ID, SLOT_SOURCE)
        for level in ((None,) if source in FEATHER_FALL_FREE_SOURCES else slot_levels)
        if (option := build_feather_fall_reaction_option(character, fall_event, targets=targets,
            reaction_state=reaction_state, component_others=component_others, session=session,
            metamagic=mode, feather_fall_source=source, spell_slot_level=level))
    ]


def resolve_feather_fall_reaction(
    *,
    caster: Any,
    fall_event: dict[str, Any],
    targets: list[Any] | None = None,
    reaction_state: dict[str, Any] | None = None,
    component_others=(),
    session=None,
    metamagic=None,
    feather_fall_source=None,
    spell_slot_level=None,
) -> dict[str, Any]:
    if not is_fall_damage_event(fall_event):
        raise FeatherFallError("Feather Fall can only be used on fall damage.")
    if reaction_state and reaction_state.get("reaction_used"):
        raise FeatherFallError("Reaction already used this turn.")
    from services.combat_action_rules_service import can_take_reaction
    if not can_take_reaction(caster):
        raise FeatherFallError("This character cannot take a reaction.")
    if session is not None:
        from services.exploration_counter_context import budget
        if not session.combat_active and _entity_id(caster) in budget(session).used:
            raise FeatherFallError("Reaction already used in this six-second interval.")
    slot_key, slot_level, origin = _feather_fall_cost(caster, feather_fall_source, spell_slot_level)
    material_plan = _material_plan(caster, component_others, session=session, metamagic=metamagic, origin=origin,
        source=feather_fall_source)
    spell_slots = dict(getattr(caster, "spell_slots", None) or {})
    new_slots = spell_slots
    if slot_key:
        new_slots, slot_error = SpellService.consume_slot(spell_slots, slot_level)
        if slot_error:
            raise FeatherFallError(slot_error)

    target_list = list(targets or [])
    if len(target_list) > 5:
        raise FeatherFallError("Feather Fall can affect at most five creatures.")
    target_ids = [_entity_id(target) for target in target_list]
    if len(set(target_ids)) != len(target_ids) or any(identity is None for identity in target_ids):
        raise FeatherFallError("Feather Fall requires distinct creature identities.")

    from services.spell_material_service import pay_spell_material, material_receipt
    pay_spell_material(caster, material_plan)
    if feather_fall_source == SOURCE_ID:
        spend_initiate(caster, 'Feather Fall')
    elif feather_fall_source == MAGIC_INITIATE_RESOURCE_SOURCE:
        try:
            consume_magic_initiate_spell_use(caster)
        except MagicInitiateSpellError as exc:
            raise FeatherFallError(str(exc)) from exc
    else:
        caster.spell_slots = new_slots
        _flag_json_modified(caster, "spell_slots")
    if metamagic == 'subtle':
        from services.metamagic_service import spend_metamagic
        spend_metamagic(caster, metamagic)
    if session is not None and not session.combat_active:
        from services.exploration_counter_context import budget, save_budget
        clock = budget(session)
        clock.used.append(_entity_id(caster))
        save_budget(session, clock)

    damage_before = fall_damage_amount(fall_event)
    result = {
        "type": "feather_fall",
        "trigger": "fall_damage",
        "spell_name": "Feather Fall",
        "caster_id": _entity_id(caster),
        "caster_name": getattr(caster, "name", None),
        "slot_level": slot_key,
        "slot_level_number": slot_level,
        "reaction_spent": True,
        "damage_before": damage_before,
        "damage_after": 0,
        "damage_prevented": damage_before,
        "target_ids": [_entity_id(target) for target in target_list if _entity_id(target)],
        "target_names": [_entity_name(target) for target in target_list if _entity_name(target)],
        "spell_slots": dict(new_slots),
        "material_cost": material_receipt(material_plan),
    }
    if origin:
        result.update(feather_fall_source=feather_fall_source, resource_source=feather_fall_source,
            spellcasting_class=origin)
        if feather_fall_source == SOURCE_ID:
            result.update(initiate_resource_result(caster))
        elif feather_fall_source == MAGIC_INITIATE_RESOURCE_SOURCE:
            result.update(build_magic_initiate_resource_result(caster))
    if metamagic == 'subtle':
        result.update(metamagic='subtle', sorcery_points_paid=1)
    if reaction_state is not None:
        reaction_state["reaction_used"] = True
        reaction_state["feather_fall"] = {
            key: value
            for key, value in result.items()
            if key not in {"spell_slots", "material_cost"}
        }
    return result


def _material_plan(character, others, *, session=None, metamagic=None, origin=None, source=None):
    from fastapi import HTTPException
    from services.spell_material_service import material_requirement, plan_spell_material
    if material_requirement(FEATHER_FALL_COMPONENT_SPELL) is None:
        raise FeatherFallError('羽落术的成分定义暂不可用；未消耗反应或法术位。')
    try:
        if metamagic is not None:
            _require_subtle_feather_fall(character, session, metamagic)
        learning_source = None
        if source == MAGIC_INITIATE_RESOURCE_SOURCE:
            from schemas.mending_source import MendingSource
            from services.dnd_data import SPELLCASTING_ABILITY
            learning_source = MendingSource(id=f'magic_initiate:{origin}', spellcasting_class=origin,
                ability=SPELLCASTING_ABILITY[origin])
        return plan_spell_material(character, FEATHER_FALL_COMPONENT_SPELL, others=others,
            omit_verbal_somatic=metamagic == 'subtle', learning_source=learning_source, spell_resource=source)
    except HTTPException as exc:
        raise FeatherFallError(f'{exc.detail} 未消耗反应或法术位，可整理材料后重试或放弃。') from exc


def _require_subtle_feather_fall(character, session, metamagic):
    from fastapi import HTTPException
    from services.character_control_service import is_ai_controlled
    from services.metamagic_service import tune_spell

    if metamagic != 'subtle' or isinstance(character, dict):
        raise HTTPException(409, '所选羽落术超魔不可用。')
    tune_spell(character, FEATHER_FALL_COMPONENT_SPELL, metamagic)
    player_controlled = (not is_ai_controlled(session, character) if session is not None
        else getattr(character, 'is_player', False))
    if not player_controlled:
        raise HTTPException(409, '精妙羽落术需要角色当前操作者选择。')


def fall_damage_amount(event: dict[str, Any] | None) -> int:
    if not isinstance(event, dict):
        return 0
    for key in ("final_damage", "damage_after_save", "damage", "rolled_damage"):
        if key in event:
            return max(0, _as_int(event.get(key), 0))
    return 0


def apply_feather_fall_damage_prevention(
    fall_event: dict[str, Any],
    feather_fall_result: dict[str, Any],
) -> dict[str, Any]:
    prevented = max(0, _as_int(feather_fall_result.get("damage_prevented"), 0))
    original = fall_damage_amount(fall_event)
    return {
        **dict(fall_event or {}),
        "damage": max(0, original - prevented),
        "final_damage": max(0, original - prevented),
        "feather_fall": dict(feather_fall_result or {}),
    }


def _character_spell_keys(character: Any, fields) -> set[str]:
    from services.spell_reference_service import character_spell_names
    spells = character_spell_names(character, fields)
    return {_normalize_spell_key(spell) for spell in spells}


def _normalize_spell_key(value: Any) -> str:
    return _normalize_key(value).replace("_", " ").replace("-", " ")


def _normalize_key(value: Any) -> str:
    return " ".join(str(value or "").strip().lower().split())


def _event_text_key(event: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in (
        "id",
        "name",
        "label",
        "description",
        "type",
        "kind",
        "category",
        "terrain",
        "trigger",
        "effect",
    ):
        value = event.get(key)
        if value is not None:
            parts.append(str(value))
    return _normalize_key(" ".join(parts))


def _contains_fall_token(text: str) -> bool:
    if not text:
        return False
    return any(token in text for token in FALL_TEXT_TOKENS)


def _positive_number(value: Any) -> bool:
    try:
        return float(value) > 0
    except (TypeError, ValueError):
        return False


def _coerce_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _entity_id(entity: Any) -> str | None:
    if isinstance(entity, dict):
        value = entity.get("id") or entity.get("character_id")
    else:
        value = getattr(entity, "id", None)
    return str(value) if value not in (None, "") else None


def _entity_name(entity: Any) -> str | None:
    if isinstance(entity, dict):
        value = entity.get("name")
    else:
        value = getattr(entity, "name", None)
    return str(value) if value not in (None, "") else None


def _flag_json_modified(character: Any, field: str) -> None:
    try:
        flag_modified(character, field)
    except Exception:
        pass
