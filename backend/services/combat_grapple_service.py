from dataclasses import dataclass
from typing import Any, Callable

from sqlalchemy.orm.attributes import flag_modified

from models import Character
from services.combat_action_rules_service import (
    CombatActionRuleError,
    validate_can_take_action,
    validate_can_take_reaction,
)
from services.combat_charmed_service import CHARMED_ATTACK_ERROR, is_charmed_by_target
from services.combat_narrator import narrate_action
from services.combat_reaction_service import (
    CuttingWordsError,
    calculate_cutting_words_ability_check_prevention,
    spend_cutting_words_resource,
)
from services.combat_service import CombatService
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.dnd_rules import _normalize_class, normalize_condition
from services.session_access_service import assert_character_in_session
from services.combat_grapple_rules_service import (
    grapple_admission_error, grapple_sources, with_grapple_sources,
)

svc = CombatService()


@dataclass
class CombatGrappleError(Exception):
    status_code: int
    detail: str

    def __str__(self) -> str:
        return self.detail


@dataclass
class GrappleShoveResolution:
    narration: str
    payload: dict[str, Any]
    log_dice_result: dict[str, Any]
    displacement: tuple[dict[str, Any], dict[str, Any]] | None = None


async def resolve_grapple_shove(
    db,
    *,
    session,
    combat,
    action_type: str,
    target_id: str,
    shove_type: str = "prone",
    combat_service: CombatService = svc,
    flag_modified_func: Callable[[Any, str], None] = flag_modified,
    save_turn_state_func: Callable[[Any, str, dict[str, Any]], None] = save_turn_state,
    narrate_action_func: Callable[..., Any] = narrate_action,
    use_cutting_words: bool = False,
    cutting_words_roll: int | None = None,
) -> GrappleShoveResolution:
    if not session.combat_active:
        raise CombatGrappleError(400, "当前不在战斗中")
    if not combat:
        raise CombatGrappleError(404, "战斗状态不存在")

    turn_order = combat.turn_order or []
    index = combat.current_turn_index or 0
    current = turn_order[index] if 0 <= index < len(turn_order) else {}
    player_id = current.get("character_id")
    if not player_id:
        raise CombatGrappleError(409, "Current turn actor is missing")

    player = await db.get(Character, player_id)
    if not player:
        raise CombatGrappleError(404, "玩家角色不存在")
    try:
        validate_can_take_action(player)
    except CombatActionRuleError as exc:
        raise CombatGrappleError(exc.status_code, exc.detail) from exc

    from services.combat_action_rules_service import is_slowed, slow_action_error
    turn_state = get_turn_state(combat, player_id)
    if error := slow_action_error(player, turn_state, 'action', makes_attack=True):
        raise CombatGrappleError(400, error)
    if turn_state.get("action_used"):
        raise CombatGrappleError(400, "本回合行动已用尽")
    max_attacks = combat_service.get_attack_count(
        player.derived or {},
        player.level,
        _normalize_class(player.char_class),
    )
    turn_state.setdefault("attacks_made", 0)
    if is_slowed(player):
        max_attacks = 1
    turn_state["attacks_max"] = max_attacks
    if turn_state["attacks_made"] >= max_attacks:
        if turn_state.get("action_used"):
            raise CombatGrappleError(400, "本回合行动已用尽")
        raise CombatGrappleError(400, "本回合攻击次数已达上限")

    state = session.game_state or {}
    enemies = list(state.get("enemies", []))
    target = await _resolve_grapple_target(db, session=session, enemies=enemies, target_id=target_id)
    if not target:
        raise CombatGrappleError(404, "目标不存在")

    if is_charmed_by_target(
        getattr(player, "conditions", None) or [],
        getattr(player, "condition_durations", None) or {},
        target_id,
    ):
        raise CombatGrappleError(400, CHARMED_ATTACK_ERROR)

    if action_type not in {"grapple", "shove"}:
        raise CombatGrappleError(400, f"未知动作类型：{action_type}")
    if (action_type == "grapple" and "grappled" in [normalize_condition(item) for item in target["conditions"]]
            and not grapple_sources(target.get("condition_durations"))):
        raise CombatGrappleError(409, "旧存档的擒抱缺少来源，需要先由 DM 核实，不能覆盖原状态")

    held_targets = {str(enemy["id"]) for enemy in enemies
                    if str(player_id) in grapple_sources(enemy.get("condition_durations"))
                    and "grappled" in [normalize_condition(item) for item in enemy.get("conditions") or []]}
    for entry in turn_order:
        if entry.get("is_enemy"):
            continue
        character = await db.get(Character, entry.get("character_id"))
        if (character and "grappled" in [normalize_condition(item) for item in character.conditions or []]
                and str(player_id) in grapple_sources(getattr(character, "condition_durations", None))):
            held_targets.add(str(character.id))
    # Carrying a downed ally occupies the same free hand as a grapple.
    rescued_id = (getattr(player, "class_resources", None) or {}).get("rescue_target")
    if rescued_id:
        held_targets.add(str(rescued_id))
    error = grapple_admission_error(player, target.get("enemy") or target.get("character"),
        combat.entity_positions, action_type=action_type, held_targets=held_targets)
    if error:
        raise CombatGrappleError(400, error)
    if shove_type not in {"prone", "push"}:
        raise CombatGrappleError(400, "推撞类型必须为倒地或推开")

    cutting_words_spend = None
    if use_cutting_words:
        if turn_state.get("reaction_used"):
            raise CombatGrappleError(400, "Reaction already used this turn.")
        try:
            validate_can_take_reaction(player)
        except CombatActionRuleError as exc:
            raise CombatGrappleError(exc.status_code, exc.detail) from exc
        try:
            cutting_words_spend = spend_cutting_words_resource(
                player,
                cutting_words_roll=cutting_words_roll,
            )
        except CuttingWordsError as exc:
            raise CombatGrappleError(400, str(exc)) from exc

    from services.combat_fear_service import fear_in_sight
    fear_context = {
        'attacker': player, 'target': target.get('enemy') or target.get('character'),
        'attacker_fear_visible': await fear_in_sight(db, player, combat=combat, session=session),
        'target_fear_visible': await fear_in_sight(db, target.get('enemy') or target.get('character'), combat=combat, session=session),
    }
    displacement = None
    if action_type == "grapple":
        check_result = combat_service.resolve_grapple(
            player.derived or {},
            target["derived"],
            player.proficient_skills or [],
            target["skills"],
            getattr(player, "condition_durations", None) or {},
            target.get("condition_durations", {}),
            list(getattr(player, "conditions", None) or []),
            target.get("conditions", []),
            **fear_context,
        )
        narration = _apply_grapple_result(
            session=session,
            state=state,
            enemies=enemies,
            target=target,
            player_name=player.name,
            player_id=player_id,
            target_name=target["name"],
            success=check_result["success"],
            flag_modified_func=flag_modified_func,
        )
    elif action_type == "shove":
        check_result = combat_service.resolve_shove(
            player.derived or {},
            target["derived"],
            player.proficient_skills or [],
            target["skills"],
            shove_type,
            getattr(player, "condition_durations", None) or {},
            target.get("condition_durations", {}),
            list(getattr(player, "conditions", None) or []),
            target.get("conditions", []),
            **fear_context,
        )
        narration, displacement = _apply_shove_result(
            combat=combat,
            session=session,
            state=state,
            enemies=enemies,
            target=target,
            player_id=player_id,
            target_id=target_id,
            player_name=player.name,
            target_name=target["name"],
            shove_type=shove_type,
            success=check_result["success"],
            flag_modified_func=flag_modified_func,
        )
    else:
        raise CombatGrappleError(400, f"未知动作类型：{action_type}")

    applied_before_cutting_words = bool(check_result["success"])
    cutting_words_result = None
    if cutting_words_spend:
        cutting_check = calculate_cutting_words_ability_check_prevention(
            check_result.get("target_roll"),
            cutting_words_roll=cutting_words_spend["roll"],
        )
        target_roll = dict(check_result.get("target_roll") or {})
        target_roll["total_before_cutting_words"] = cutting_check["check_total_before"]
        target_roll["total"] = cutting_check["check_total_after"]
        target_roll["cutting_words"] = {
            **cutting_words_spend,
            "context": "ability_check",
        }
        check_result["target_roll"] = target_roll
        check_result["success"] = (
            int((check_result.get("attacker_roll") or {}).get("total") or 0)
            > int(target_roll["total"])
        )
        cutting_words_result = {
            **cutting_words_spend,
            "context": "ability_check",
            "target_id": target_id,
            "target_name": target["name"],
            **cutting_check,
            "class_resources": player.class_resources or {},
        }

    if cutting_words_result and check_result["success"] and not applied_before_cutting_words:
        if action_type == "grapple":
            narration = _apply_grapple_result(
                session=session,
                state=state,
                enemies=enemies,
                target=target,
                player_name=player.name,
                player_id=player_id,
                target_name=target["name"],
                success=True,
                flag_modified_func=flag_modified_func,
            )
        elif action_type == "shove":
            narration, displacement = _apply_shove_result(
                combat=combat,
                session=session,
                state=state,
                enemies=enemies,
                target=target,
                player_id=player_id,
                target_id=target_id,
                player_name=player.name,
                target_name=target["name"],
                shove_type=shove_type,
                success=True,
                flag_modified_func=flag_modified_func,
            )

    if cutting_words_result:
        turn_state["reaction_used"] = True

    turn_state["attacks_made"] = turn_state.get("attacks_made", 0) + 1
    if turn_state["attacks_made"] >= max_attacks:
        turn_state["action_used"] = True
    save_turn_state_func(combat, player_id, turn_state)

    blocked_shove = action_type == 'shove' and shove_type == 'push' and check_result['success'] and not displacement
    if not blocked_shove:
        vivid = narrate_action_func(
            actor_name=player.name,
            actor_class=_normalize_class(player.char_class),
            target_name=target["name"],
            action_type=action_type,
            hit=check_result["success"],
        )
        vivid = await vivid if hasattr(vivid, "__await__") else vivid
        if vivid:
            narration = vivid
    if cutting_words_result:
        narration += (
            f" Cutting Words reduces {target['name']}'s check from "
            f"{cutting_words_result['check_total_before']} to {cutting_words_result['check_total_after']}."
        )

    target_state = _target_state(target, target_id)
    if displacement:
        target_state['position'] = displacement[1]
    condition_result = _condition_result_for_action(
        action_type=action_type,
        shove_type=shove_type,
        success=check_result["success"] and not blocked_shove,
    )
    log_dice_result = {
        "type": action_type,
        "success": check_result["success"],
        "attacker_roll": check_result["attacker_roll"],
        "target_roll": check_result["target_roll"],
        "target_id": target_id,
        "target_name": target["name"],
        "target_state": target_state,
        "condition_result": condition_result,
    }
    if cutting_words_result:
        log_dice_result["cutting_words"] = cutting_words_result
    payload = {
        "action": action_type,
        "success": check_result["success"],
        "narration": narration,
        "actor_id": str(player_id),
        "actor_name": player.name,
        "attacker_roll": check_result["attacker_roll"],
        "target_roll": check_result["target_roll"],
        "target_id": target_id,
        "target_name": target["name"],
        "target_state": target_state,
        "condition_result": condition_result,
        "dice_result": log_dice_result,
        "special_action": log_dice_result,
        "turn_state": turn_state,
        "combat_over": False,
        "outcome": None,
    }
    if cutting_words_result:
        payload["cutting_words"] = cutting_words_result
        payload["class_resources"] = player.class_resources or {}
    return GrappleShoveResolution(
        narration=narration,
        payload=payload,
        log_dice_result=log_dice_result,
        displacement=displacement,
    )


async def _resolve_grapple_target(db, *, session, enemies: list[dict[str, Any]], target_id: str) -> dict[str, Any] | None:
    from services.combat_presence_service import require_present
    target_character = await db.get(Character, target_id)
    if target_character:
        await assert_character_in_session(target_character, session, db)
        require_present(target_character)
        return {
            "id": target_id,
            "name": target_character.name,
            "derived": target_character.derived or {},
            "skills": target_character.proficient_skills or [],
            "conditions": target_character.conditions or [],
            "condition_durations": target_character.condition_durations or {},
            "is_enemy": False,
            "enemy": None,
            "character": target_character,
        }

    target_enemy = next((enemy for enemy in enemies if enemy["id"] == target_id), None)
    if not target_enemy:
        return None
    require_present(target_enemy)
    return {
        "id": target_id,
        "name": target_enemy["name"],
        "derived": target_enemy.get("derived", {}),
        "skills": [],
        "conditions": target_enemy.get("conditions", []),
        "condition_durations": target_enemy.get("condition_durations", {}),
        "is_enemy": True,
        "enemy": target_enemy,
        "character": None,
    }


def _condition_result_for_action(*, action_type: str, shove_type: str, success: bool) -> dict[str, Any]:
    if action_type == "grapple":
        return {
            "condition": "grappled",
            "applied": bool(success),
            "removed": False,
        }
    if action_type == "shove" and shove_type == "prone":
        return {
            "condition": "prone",
            "applied": bool(success),
            "removed": False,
        }
    return {
        "condition": None,
        "applied": bool(success),
        "removed": False,
    }


def _target_state(target: dict[str, Any], target_id: str) -> dict[str, Any]:
    if target.get("enemy"):
        enemy = target["enemy"]
        return {
            "target_id": target_id,
            "target_name": target["name"],
            "hp_current": enemy.get("hp_current"),
            "hp_max": enemy.get("hp_max", (enemy.get("derived") or {}).get("hp_max")),
            "conditions": list(enemy.get("conditions") or []),
            "condition_durations": dict(enemy.get("condition_durations") or {}),
            "is_enemy": True,
        }
    character = target.get("character")
    return {
        "target_id": target_id,
        "target_name": target["name"],
        "hp_current": getattr(character, "hp_current", None) if character else None,
        "hp_max": (getattr(character, "derived", None) or {}).get("hp_max") if character else None,
        "conditions": list(getattr(character, "conditions", None) or []) if character else [],
        "condition_durations": dict(getattr(character, "condition_durations", None) or {}) if character else {},
        "is_enemy": False,
    }


def _apply_grapple_result(
    *,
    session,
    state: dict[str, Any],
    enemies: list[dict[str, Any]],
    target: dict[str, Any],
    player_name: str,
    player_id: str,
    target_name: str,
    success: bool,
    flag_modified_func: Callable[[Any, str], None],
) -> str:
    if not success:
        return f"🤼 {player_name} 尝试擒抱 {target_name}，但失败了！"

    _add_condition_to_grapple_target(
        session=session,
        state=state,
        enemies=enemies,
        target=target,
        condition="grappled",
        source_id=player_id,
        flag_modified_func=flag_modified_func,
    )
    return f"🤼 {player_name} 成功擒抱 {target_name}！{target_name} 速度降为0！"


def _apply_shove_result(
    *,
    combat,
    session,
    state: dict[str, Any],
    enemies: list[dict[str, Any]],
    target: dict[str, Any],
    player_id: str,
    target_id: str,
    player_name: str,
    target_name: str,
    shove_type: str,
    success: bool,
    flag_modified_func: Callable[[Any, str], None],
) -> tuple[str, tuple[dict[str, Any], dict[str, Any]] | None]:
    if not success:
        return f"💥 {player_name} 尝试推撞 {target_name}，但失败了！", None

    if shove_type == "prone":
        _add_condition_to_grapple_target(
            session=session,
            state=state,
            enemies=enemies,
            target=target,
            condition="prone",
            flag_modified_func=flag_modified_func,
        )
        return f"💥 {player_name} 成功推倒 {target_name}！{target_name} 陷入倒地状态！", None

    displacement = _push_target_away(
        session=session,
        combat=combat,
        player_id=player_id,
        target_id=target_id,
        flag_modified_func=flag_modified_func,
    )
    if displacement is None:
        return f"💥 {player_name} 赢得推撞检定，{target_name} 无法被推入后方的格子。", None
    return f"💥 {player_name} 推开 {target_name}！{target_name} 被推后5英尺！", displacement


def _add_condition_to_grapple_target(
    *,
    session,
    state: dict[str, Any],
    enemies: list[dict[str, Any]],
    target: dict[str, Any],
    condition: str,
    flag_modified_func: Callable[[Any, str], None],
    source_id: str | None = None,
) -> None:
    if target["is_enemy"]:
        for enemy in enemies:
            if enemy["id"] == target["enemy"]["id"]:
                conditions = list(enemy.get("conditions", []))
                if condition not in [normalize_condition(item) for item in conditions]:
                    conditions.append(condition)
                enemy["conditions"] = conditions
                if source_id:
                    enemy["condition_durations"] = with_grapple_sources(enemy.get("condition_durations"),
                        [*grapple_sources(enemy.get("condition_durations")), str(source_id)])
        state["enemies"] = enemies
        session.game_state = dict(state)
        flag_modified_func(session, "game_state")
        return

    conditions = list(target["character"].conditions or [])
    if condition not in [normalize_condition(item) for item in conditions]:
        conditions.append(condition)
    target["character"].conditions = conditions
    if source_id:
        target["character"].condition_durations = with_grapple_sources(target["character"].condition_durations,
            [*grapple_sources(target["character"].condition_durations), str(source_id)])


def _push_target_away(
    *,
    combat,
    session=None,
    player_id: str,
    target_id: str,
    flag_modified_func: Callable[[Any, str], None],
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    from services.combat_movement_cost_service import movement_blocked_cells

    positions = dict(combat.entity_positions or {})
    player_position = positions.get(str(player_id))
    target_position = positions.get(str(target_id))
    if not player_position or not target_position:
        return None

    dx = target_position["x"] - player_position["x"]
    dy = target_position["y"] - player_position["y"]
    if not (dx or dy):
        return None
    push_x = target_position["x"] + (1 if dx > 0 else (-1 if dx < 0 else 0))
    push_y = target_position["y"] + (1 if dy > 0 else (-1 if dy < 0 else 0))
    if not (0 <= push_x < 20 and 0 <= push_y < 12):
        return None
    if any(str(other_id) != str(target_id) and (other['x'], other['y']) == (push_x, push_y)
           for other_id, other in positions.items()):
        return None

    destination = {**target_position, 'x': push_x, 'y': push_y}
    blocked = movement_blocked_cells(getattr(combat, 'grid_data', None), target_position, destination,
        include_corners=True)
    if len(blocked) > 1 or any((cell['x'], cell['y']) == (push_x, push_y) for cell in blocked):
        return None
    positions[str(target_id)] = destination
    from services.mending_contact_events_service import forget_displaced_contacts
    forget_displaced_contacts(session, combat.entity_positions, positions)
    combat.entity_positions = positions
    flag_modified_func(combat, "entity_positions")
    return dict(target_position), dict(destination)
