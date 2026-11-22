from __future__ import annotations

from typing import Any

from sqlalchemy.orm.attributes import flag_modified

from models import Character, CombatState, Session
from services.armor_proficiency_service import armor_roll_context
from services.combat_resistance_service import resolve_typed_damage_resistance, unknown_origin_fields
from services.combat_damage_origin_service import magical_origin, damage_origin_fields
from services.combat_service import CombatService
from services.dnd_rules import apply_character_damage, roll_dice, roll_saving_throw


DEFAULT_HAZARD_DAMAGE_DICE = "1d6"
DEFAULT_HAZARD_DAMAGE_TYPE = "environmental"
_UNROLLED_SAVE = object()


def movement_contacts_ground(combat, entity_id: str) -> bool:
    state = (getattr(combat, 'turn_states', None) or {}).get(str(entity_id)) or {}
    return not bool(state.get('jump_in_flight'))


def describe_movement_hazard(
    grid_data: dict | None,
    position: dict | None,
) -> dict[str, Any] | None:
    """Describe one contact hazard without rolling or changing combat state."""
    cell = _cell_key(position)
    if not cell:
        return None

    grid = grid_data or {}
    metadata = _hazard_metadata_for_cell(grid, cell)
    if not metadata:
        return None

    damage_dice = str(metadata.get("damage_dice") or DEFAULT_HAZARD_DAMAGE_DICE)
    damage_type = str(
        metadata.get("damage_type")
        or _infer_damage_type(metadata.get("label"), metadata.get("description"))
        or DEFAULT_HAZARD_DAMAGE_TYPE
    )
    label = str(metadata.get("label") or metadata.get("name") or "Hazard")

    return {
        "triggered": True,
        "cell": cell,
        "position": dict(position or {}),
        "terrain": "hazard",
        "label": label[:120],
        "damage_dice": damage_dice,
        "damage_type": damage_type,
        **damage_origin_fields(metadata),
        **_hazard_save_metadata(metadata),
    }


def resolve_movement_hazard(
    grid_data: dict | None,
    position: dict | None,
) -> dict[str, Any] | None:
    """Return rolled hazard damage for a grid cell, without mutating combat state."""
    hazard = describe_movement_hazard(grid_data, position)
    return resolve_described_hazard(hazard)


def resolve_described_hazard(hazard: dict[str, Any] | None) -> dict[str, Any] | None:
    """Roll the recorded contact, including one whose grid has since changed."""
    if hazard is None:
        return None
    damage_roll = roll_dice(hazard['damage_dice'])
    rolled_damage = max(0, int(damage_roll.get("total", 0) or 0))
    return {
        **hazard,
        "damage_roll": damage_roll,
        "rolled_damage": rolled_damage,
        "damage": rolled_damage,
        "final_damage": rolled_damage,
    }


def apply_movement_hazard_to_known_entity(
    *,
    session: Session | None,
    combat_state: CombatState,
    entity_id: str,
    position: dict | None,
    character: Character | None = None,
    combat_service: CombatService | None = None,
) -> dict[str, Any] | None:
    if not movement_contacts_ground(combat_state, entity_id):
        return None
    from services.combat_banishment_service import is_banished
    known_enemy = _find_enemy(list((session.game_state or {}).get('enemies') or []), entity_id) if session else None
    if is_banished(known_enemy or character):
        return None
    hazard = resolve_movement_hazard(getattr(combat_state, "grid_data", None) or {}, position)
    if not hazard:
        return None

    service = combat_service or CombatService()
    state = dict(session.game_state or {}) if session is not None else {}
    enemies = list(state.get("enemies") or [])
    enemy = _find_enemy(enemies, entity_id)
    if enemy is not None:
        applied = apply_hazard_damage_to_enemy(
            enemy,
            hazard,
            combat_service=service,
        )
        if session is not None:
            state["enemies"] = enemies
            session.game_state = state
            try:
                flag_modified(session, "game_state")
            except Exception:
                pass
        return applied

    if character is not None and str(getattr(character, "id", "")) == str(entity_id):
        return apply_hazard_damage_to_character(character, hazard, session=session)

    return {
        **hazard,
        "applied": False,
        "target_id": str(entity_id),
        "target_type": "unknown",
    }


async def apply_movement_hazard(
    *,
    db,
    session: Session,
    combat_state: CombatState,
    entity_id: str,
    position: dict | None,
    combat_service: CombatService | None = None,
) -> dict[str, Any] | None:
    # Jump coordinates project onto the ground. Contact hazards wait until
    # landing, including a forced displacement while the jump is in flight.
    if not movement_contacts_ground(combat_state, entity_id):
        return None
    character = await db.get(Character, entity_id)
    result = apply_movement_hazard_to_known_entity(
        session=session,
        combat_state=combat_state,
        entity_id=str(entity_id),
        position=position,
        character=character,
        combat_service=combat_service,
    )

    if result and result.get('target_type') == 'enemy':
        from services.combat_enemy_damage_service import finish_enemy_injury_result
        await finish_enemy_injury_result(db, session, list((session.game_state or {}).get('enemies') or []),
            result, combat=combat_state)
    return result


async def apply_turn_start_hazard(
    *,
    db,
    session: Session,
    combat_state: CombatState,
    entity_id: str,
    combat_service: CombatService | None = None,
) -> dict[str, Any] | None:
    positions = combat_state.entity_positions or {}
    hazard = await apply_movement_hazard(
        db=db,
        session=session,
        combat_state=combat_state,
        entity_id=str(entity_id),
        position=positions.get(str(entity_id)),
        combat_service=combat_service,
    )
    if hazard:
        hazard["trigger"] = "turn_start"
    return hazard


def apply_hazard_damage_to_enemy(
    enemy: dict[str, Any],
    hazard: dict[str, Any],
    *,
    combat_service: CombatService | None = None,
) -> dict[str, Any]:
    hp_before = max(0, int(enemy.get("hp_current", 0) or 0))
    rolled_damage = max(0, int(hazard.get("rolled_damage", hazard.get("damage", 0)) or 0))
    damage_type = str(hazard.get("damage_type") or DEFAULT_HAZARD_DAMAGE_TYPE)
    saving_throw = resolve_hazard_entity_save(enemy, hazard, is_enemy=True)
    damage_after_save = _damage_after_hazard_save(
        rolled_damage,
        hazard,
        saving_throw,
    )
    resolution = resolve_typed_damage_resistance(enemy, [{'damage': damage_after_save,
        'damage_type': damage_type, 'magical': magical_origin(hazard)}])
    final_damage = resolution['damage']
    from services.combat_enemy_damage_service import apply_enemy_hit_points
    injury = apply_enemy_hit_points(enemy, final_damage)
    hp_after = injury['hp_after']

    return {
        **hazard,
        **unknown_origin_fields(resolution),
        "applied": True,
        "target_id": str(enemy.get("id", "")),
        "target_name": enemy.get("name") or "Enemy",
        "target_type": "enemy",
        "hp_before": hp_before,
        "hp_after": hp_after,
        "damage": final_damage,
        "damage_result": injury,
        "damage_after_save": damage_after_save,
        "final_damage": final_damage,
        "saving_throw": saving_throw,
        "save_success": saving_throw.get("success") if saving_throw else None,
        "resistance_applied": final_damage != damage_after_save,
        "dead": bool(enemy.get("dead")),
    }


def apply_hazard_damage_to_character(
    character: Character,
    hazard: dict[str, Any],
    *,
    saving_throw=_UNROLLED_SAVE,
    session=None,
) -> dict[str, Any]:
    if saving_throw is _UNROLLED_SAVE:
        saving_throw = resolve_hazard_entity_save(character, hazard, session=session)
    preview = preview_hazard_damage(character, hazard, saving_throw)
    damage_after_save, resolution = preview['damage_after_save'], preview['resolution']
    final_damage, resisted = resolution['damage'], resolution['resistance_applied']
    damage_result = apply_character_damage(character, final_damage)

    return {
        **hazard,
        **unknown_origin_fields(resolution),
        "applied": True,
        "target_id": str(character.id),
        "target_name": character.name,
        "target_type": "character",
        "hp_before": damage_result.get("hp_before"),
        "hp_after": damage_result.get("hp_after"),
        "temporary_hp_before": damage_result.get("temporary_hp_before"),
        "temporary_hp_after": damage_result.get("temporary_hp_after"),
        "wild_shape_hp_before": damage_result.get("wild_shape_hp_before"),
        "wild_shape_hp_after": damage_result.get("wild_shape_hp_after"),
        "death_saves": damage_result.get("death_saves"),
        "conditions": damage_result.get("conditions"),
        "damage": final_damage,
        "damage_after_save": damage_after_save,
        "final_damage": final_damage,
        "saving_throw": saving_throw,
        "save_success": saving_throw.get("success") if saving_throw else None,
        "resistance_applied": resisted,
        "dead": bool(damage_result.get("dead")),
    }


def preview_hazard_damage(character, hazard, saving_throw):
    """Use the already resolved save and original damage without rolling or injury."""
    rolled = max(0, int(hazard.get('rolled_damage', hazard.get('damage', 0)) or 0))
    after_save = _damage_after_hazard_save(rolled, hazard, saving_throw)
    component = {'damage': after_save,
        'damage_type': str(hazard.get('damage_type') or DEFAULT_HAZARD_DAMAGE_TYPE),
        'magical': magical_origin(hazard)}
    return {'damage_after_save': after_save, 'component': component,
        'resolution': resolve_typed_damage_resistance(character, [component])}


def hazard_result_to_dice_display(hazard: dict[str, Any] | None) -> dict[str, Any] | None:
    if not hazard:
        return None
    damage_roll = hazard.get("damage_roll") if isinstance(hazard.get("damage_roll"), dict) else {}
    return {
        "label": f"{hazard.get('label') or 'Hazard'} damage",
        "kind": "damage",
        "damage_type": hazard.get("damage_type"),
        **damage_origin_fields(hazard),
        "formula": hazard.get("damage_dice"),
        "rolls": damage_roll.get("rolls", []),
        "raw": hazard.get("rolled_damage", damage_roll.get("total", 0)),
        "total": hazard.get("final_damage", hazard.get("damage", 0)),
    }


def hazard_result_to_log_text(hazard: dict[str, Any] | None) -> str:
    if not hazard:
        return ""
    if hazard.get('trigger') == 'banishment_returns':
        return ''  # Each completed return contact already has its own durable log.
    target = hazard.get("target_name") or hazard.get("target_id") or "A creature"
    if hazard.get('pending_damage'):
        return f'{target}触发{hazard.get("label") or "环境危险"}，伤害尚未结算。'
    if hazard.get('cancelled'):
        if hazard.get('trigger') == 'banishment_return':
            return f'{target}已离开返场位置，取消尚未结算的返场危险；保留已完成的结算。'
        return f'{target}已离场，取消尚未结算的环境伤害；保留原骰点和已付移动消耗。'
    if hazard.get('concentration_choice_cancelled'):
        return f'{target}的原专注已结束，关闭旧专注豁免；先前{hazard.get("final_damage", 0)}点环境伤害保留。'
    label = hazard.get("label") or "hazard"
    damage = hazard.get("final_damage", hazard.get("damage", 0))
    damage_type = hazard.get("damage_type") or DEFAULT_HAZARD_DAMAGE_TYPE
    save_text = _hazard_save_log_text(hazard)
    hp_before = hazard.get("hp_before")
    hp_after = hazard.get("hp_after")
    hp_text = f" HP {hp_before}->{hp_after}" if hp_before is not None and hp_after is not None else ""
    check = hazard.get('concentration_check') or {}
    concentration_text = ''
    if check:
        outcome = '专注中断' if check.get('broke') else '维持专注'
        concentration_text = f"；{outcome}：{check.get('spell_name') or ''}"
        if not check.get('automatic'):
            concentration_text += f"（专注豁免 {check.get('total')} vs DC{check.get('dc')}）"
    trigger = 'returns into' if hazard.get('trigger') == 'banishment_return' else 'triggers'
    absorption = hazard.get('absorb_elements') or {}
    absorption_text = f"；吸收元素 · {absorption['slot_level']}环" if absorption.get('slot_level') else ''
    return f"{target} {trigger} {label}, taking {damage} {damage_type} damage.{save_text}{hp_text}{concentration_text}{absorption_text}"


def _hazard_save_log_text(hazard: dict[str, Any]) -> str:
    save = hazard.get("saving_throw") if isinstance(hazard.get("saving_throw"), dict) else None
    if not save:
        return ""
    ability = str(save.get("ability") or "").upper()
    total = save.get("total")
    dc = save.get("dc")
    outcome = "success" if save.get("success") else "failure"
    if total is None or dc is None:
        return f" ({ability} save {outcome})"
    return f" ({ability} save {total} vs DC {dc}: {outcome})"


def _hazard_save_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    save_dc = _first_present(metadata, "save_dc", "dc", "saving_throw_dc")
    save_ability = _first_present(
        metadata,
        "save_ability",
        "saving_throw",
        "saving_throw_ability",
        "save",
    )
    half_on_save = _first_present(metadata, "half_on_save", "save_half", "half_damage_on_save")
    no_damage_on_save = _first_present(metadata, "no_damage_on_save", "negates_on_save")

    result: dict[str, Any] = {}
    if save_dc is not None:
        try:
            result["save_dc"] = int(save_dc)
        except (TypeError, ValueError):
            pass
    if save_ability:
        result["save_ability"] = _normalize_save_ability(save_ability)
    if half_on_save is not None:
        result["half_on_save"] = _coerce_bool(half_on_save)
    if no_damage_on_save is not None:
        result["no_damage_on_save"] = _coerce_bool(no_damage_on_save)
    return result


def _resolve_hazard_saving_throw(target: dict[str, Any], hazard: dict[str, Any]) -> dict[str, Any] | None:
    dc = hazard.get("save_dc")
    ability = _normalize_save_ability(hazard.get("save_ability"))
    if not dc or not ability:
        return None
    try:
        save_dc = int(dc)
    except (TypeError, ValueError):
        return None
    return roll_saving_throw(target, ability, save_dc)


def resolve_hazard_entity_save(entity, hazard, *, session=None, is_enemy=False):
    """Roll once and let only AI-controlled creatures automatically use Indomitable."""
    from services.indomitable_service import maybe_auto_reroll_save
    save = _resolve_hazard_saving_throw(entity if is_enemy else _character_rule_snapshot(entity), hazard)
    return (maybe_auto_reroll_save(entity, save, session=session, is_enemy=is_enemy, roller=roll_dice)
            if save else None)


def _damage_after_hazard_save(
    rolled_damage: int,
    hazard: dict[str, Any],
    saving_throw: dict[str, Any] | None,
) -> int:
    if not saving_throw or not saving_throw.get("success"):
        return rolled_damage
    if hazard.get("no_damage_on_save") is True:
        return 0
    if hazard.get("half_on_save") is False:
        return rolled_damage
    return rolled_damage // 2


def _character_rule_snapshot(character: Character) -> dict[str, Any]:
    return {
        **armor_roll_context(character),
        "ability_scores": getattr(character, "ability_scores", None) or {},
        "derived": getattr(character, "derived", None) or {},
        "conditions": getattr(character, "conditions", None) or [],
    }


def _cell_key(position: dict | None) -> str | None:
    if not position:
        return None
    try:
        return f"{int(position.get('x'))}_{int(position.get('y'))}"
    except (TypeError, ValueError):
        return None


def _hazard_metadata_for_cell(grid_data: dict, cell: str) -> dict[str, Any] | None:
    cell_value = grid_data.get(cell)
    cell_metadata = _coerce_cell_hazard(cell_value)
    if cell_metadata is None:
        return None

    template_metadata = _template_hazard_metadata(grid_data)
    merged = {**template_metadata, **cell_metadata}
    if isinstance(cell_value, dict):
        # An authored cell is its own source; an unrelated template's first
        # hazard cannot classify it. Missing/invalid metadata stays unknown.
        merged.pop('magical', None)
        merged.update(damage_origin_fields(cell_metadata))
    return merged


def _coerce_cell_hazard(value: Any) -> dict[str, Any] | None:
    if isinstance(value, str):
        return {"terrain": "hazard"} if value.lower() == "hazard" else None
    if not isinstance(value, dict):
        return None

    kind = str(
        value.get("type")
        or value.get("kind")
        or value.get("terrain")
        or value.get("category")
        or ""
    ).lower()
    if kind == "hazard" or value.get("hazard") is True or value.get("damage_dice"):
        return dict(value)
    return None


def _template_hazard_metadata(grid_data: dict) -> dict[str, Any]:
    template = grid_data.get("_encounter_template")
    if not isinstance(template, dict):
        return {}

    hazards = [item for item in template.get("hazards") or [] if item]
    if not hazards:
        return {}

    first = hazards[0]
    if isinstance(first, dict):
        return {
            key: value
            for key, value in first.items()
            if (key != "magical" or len(hazards) == 1) and key in {
                "magical",
                "label",
                "name",
                "description",
                "damage_dice",
                "damage_type",
                "save_dc",
                "dc",
                "saving_throw_dc",
                "save_ability",
                "saving_throw",
                "saving_throw_ability",
                "save",
                "half_on_save",
                "save_half",
                "half_damage_on_save",
                "no_damage_on_save",
                "negates_on_save",
            }
        }
    text = str(first)
    return {
        "label": text,
        "description": " ".join(str(item) for item in hazards[:3]),
    }


def _infer_damage_type(*texts: Any) -> str:
    text = " ".join(str(item or "") for item in texts).lower()
    if any(token in text for token in ("fire", "flame", "burn", "lava", "火", "焰")):
        return "fire"
    if any(token in text for token in ("lightning", "electric", "spark", "雷", "电")):
        return "lightning"
    if any(token in text for token in ("poison", "toxic", "venom", "毒")):
        return "poison"
    if any(token in text for token in ("acid", "corrosive", "酸")):
        return "acid"
    if any(token in text for token in ("ice", "cold", "frost", "冰", "寒")):
        return "cold"
    return ""


def _first_present(values: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in values and values[key] not in (None, ""):
            return values[key]
    return None


def _normalize_save_ability(value: Any) -> str:
    raw = str(value or "").strip().lower()
    aliases = {
        "strength": "str",
        "str": "str",
        "dexterity": "dex",
        "dex": "dex",
        "constitution": "con",
        "con": "con",
        "intelligence": "int",
        "int": "int",
        "wisdom": "wis",
        "wis": "wis",
        "charisma": "cha",
        "cha": "cha",
    }
    return aliases.get(raw, "")


def _coerce_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() not in {"0", "false", "no", "off", "none"}


def _find_enemy(enemies: list[dict[str, Any]], entity_id: str) -> dict[str, Any] | None:
    for enemy in enemies:
        if str(enemy.get("id")) == str(entity_id):
            return enemy
    return None
