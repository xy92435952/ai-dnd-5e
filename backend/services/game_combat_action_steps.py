from typing import Any

from sqlalchemy.orm.attributes import flag_modified

from models import Session
from services.combat_damage_bonus_service import (
    apply_absorb_elements_damage_rider,
    apply_sustained_damage_effects,
)
from services.combat_hazard_service import (
    apply_movement_hazard_to_known_entity,
    hazard_result_to_dice_display,
    hazard_result_to_log_text,
)
from services.combat_movement_rules_service import MovementRuleError, validate_displacement_allowed


def execute_move_action(
    *,
    combat_state,
    positions: dict[str, Any],
    player_id: str,
    turn_state: dict[str, Any],
    move_remaining: int,
    action: dict[str, Any],
    actor_conditions: list[str] | None,
    action_results: list[str],
    executed_action_types: list[str],
    move_toward,
    save_turn_state,
    session: Session | None = None,
    actor: Any | None = None,
    combat_service=None,
    dice_display: list[dict[str, Any]] | None = None,
    hazard_results: list[dict[str, Any]] | None = None,
) -> int:
    move_target_id = action.get("target_id")
    move_target_pos = action.get("target_pos")
    destination = positions.get(str(move_target_id)) if move_target_id else move_target_pos
    if not destination:
        return move_remaining

    current_position = positions.get(player_id)
    if not current_position:
        return move_remaining

    desired_distance = max(
        abs(current_position.get("x", 0) - destination.get("x", 0)),
        abs(current_position.get("y", 0) - destination.get("y", 0)),
    )
    try:
        validate_displacement_allowed(actor_conditions or [], desired_distance)
    except MovementRuleError:
        action_results.append("速度为 0，无法移动")
        executed_action_types.append("move_blocked")
        return move_remaining

    result = move_toward(current_position, destination, move_remaining, positions, player_id)
    if not result:
        return move_remaining

    from services.mending_contact_events_service import forget_displaced_contacts
    forget_displaced_contacts(session, positions, {**positions, player_id: {"x": result["x"], "y": result["y"]}})
    positions[player_id] = {"x": result["x"], "y": result["y"]}
    combat_state.entity_positions = positions
    turn_state["movement_used"] += result["steps"]
    move_remaining -= result["steps"]
    save_turn_state(combat_state, player_id, turn_state)
    action_results.append(f"移动了 {result['steps'] * 5}ft")
    hazard = apply_movement_hazard_to_known_entity(
        session=session,
        combat_state=combat_state,
        entity_id=player_id,
        position=positions[player_id],
        character=actor,
        combat_service=combat_service,
    )
    if hazard:
        if hazard_results is not None:
            hazard_results.append(hazard)
        dice = hazard_result_to_dice_display(hazard)
        if dice_display is not None and dice:
            dice_display.append(dice)
        hazard_text = hazard_result_to_log_text(hazard)
        if hazard_text:
            action_results.append(hazard_text)
    executed_action_types.append("move")
    return move_remaining


def execute_attack_action(
    *,
    session: Session,
    combat_state,
    positions: dict[str, Any],
    state: dict[str, Any],
    enemies: list[dict[str, Any]],
    player: Any | None = None,
    player_id: str,
    player_derived: dict[str, Any],
    player_conditions: list[str] | None,
    player_concentration: str | None = None,
    action: dict[str, Any],
    action_results: list[str],
    dice_display: list[dict[str, Any]],
    executed_action_types: list[str],
    combat_service,
    check_attack_range,
    distance,
) -> int:
    target_id = action.get("target_id")
    is_ranged = action.get("is_ranged", False)
    if not target_id:
        target_id = find_closest_alive_enemy_id(
            enemies=enemies,
            positions=positions,
            player_position=positions.get(player_id, {}),
            distance=distance,
        )
    if not target_id:
        return 0

    attacker_position = positions.get(player_id)
    target_position = positions.get(str(target_id))
    in_range, dist, _ = check_attack_range(attacker_position, target_position, is_ranged)
    if not in_range:
        action_results.append(f"目标不在攻击范围内（距离{dist * 5}ft）")
        executed_action_types.append("out_of_range")
        return 0

    target_enemy = next((enemy for enemy in enemies if str(enemy["id"]) == str(target_id)), None)
    if not target_enemy:
        return 0

    target_conditions = list(target_enemy.get("conditions", []))
    advantage = "guiding_bolt" in target_conditions
    if advantage:
        target_conditions = [
            condition for condition in target_conditions
            if condition != "guiding_bolt"
        ]
        target_enemy["conditions"] = target_conditions
        durations = dict(target_enemy.get("condition_durations", {}))
        durations.pop("guiding_bolt", None)
        target_enemy["condition_durations"] = durations

    target_derived = target_enemy.get("derived", {})
    if not target_derived.get("ac"):
        target_derived["ac"] = target_enemy.get("ac", 13)

    from services.combat_distracting_service import consume_target_distracting
    if consume_target_distracting(target_enemy, player_id, combat=combat_state):
        advantage = True
    attack_result = combat_service.resolve_melee_attack(
        combat=combat_state,
        attacker_derived=player_derived,
        attacker_entity=player, target_id=target_id,
        target_derived=target_derived,
        advantage=advantage,
        is_ranged=is_ranged,
        attacker_conditions=player_conditions or [],
        target_conditions=target_conditions,
        distance=dist,
    )
    d20 = attack_result.attack_roll.get("d20", 0)
    hit = attack_result.attack_roll.get("hit", False)
    is_crit = attack_result.attack_roll.get("is_crit", False)
    damage = attack_result.damage
    dice_display.append({
        "label": "攻击检定",
        "dice_face": 20,
        "raw": d20,
        "total": attack_result.attack_roll.get("attack_total", d20),
        "against": f"AC {target_derived.get('ac', 13)}",
        "outcome": "暴击" if is_crit else ("命中" if hit else "未命中"),
    })

    total_damage = 0
    if hit:
        extra_damage_notes: list[str] = []
        damage_type = getattr(attack_result, 'damage_type', None) or player_derived.get("damage_type", "piercing")
        def resistance_func(amount, *_args):
            return amount
        from services.combat_sustained_source_service import capture_sustained_damage_context_from_target
        sustained_context = capture_sustained_damage_context_from_target(
            attacker=player, attacker_id=player_id, target=target_enemy, target_id=target_enemy['id'])
        sustained = apply_sustained_damage_effects(
            damage=damage,
            extra_damage_notes=extra_damage_notes,
            attacker_concentration=player_concentration,
            attacker_id=player_id,
            sustained_context=sustained_context,
            target_conditions=target_conditions,
            target_id=target_enemy["id"],
            target_is_enemy=True,
            enemies=enemies,
            weapon_damage_type=damage_type,
            weapon_magical=(player_derived.get('_weapon_profile') or {}).get('magical'),
            apply_damage_with_resistance=resistance_func,
        )
        damage = sustained.damage
        extra_damage_notes = sustained.extra_damage_notes
        absorb = apply_absorb_elements_damage_rider(
            combat=combat_state,
            attacker=player,
            damage=damage,
            extra_damage_notes=extra_damage_notes,
            is_ranged=is_ranged,
            target_id=target_enemy["id"],
            target_is_enemy=True,
            enemies=enemies,
            apply_damage_with_resistance=resistance_func,
        )
        damage = absorb.damage
        extra_damage_notes = absorb.extra_damage_notes
        from services.combat_resistance_service import apply_typed_damage_resistance
        damage = apply_typed_damage_resistance(target_enemy, sustained.damage_components + absorb.damage_components)
        from services.combat_core_spell_service import wake_magical_sleep
        wake_magical_sleep(target_enemy, damage)
        target_enemy["hp_current"] = combat_service.apply_damage(
            target_enemy.get("hp_current", 0),
            damage,
            target_enemy.get("derived", {}).get("hp_max", 10),
        )
        total_damage += damage
        dice_display.append({
            "label": "伤害",
            "dice_face": player_derived.get("hit_die", 8),
            "raw": damage,
            "total": damage,
        })
        crit_str = "暴击！" if is_crit else ""
        action_results.append(f"{crit_str}攻击命中 {target_enemy.get('name', '敌人')}，造成 {damage} 点伤害")
        if extra_damage_notes:
            action_results.append(f"额外伤害：{', '.join(extra_damage_notes)}")
        if target_enemy["hp_current"] <= 0:
            target_enemy["dead"] = True
            action_results.append(f"{target_enemy.get('name', '敌人')} 被击倒！")
    else:
        action_results.append(f"攻击 {target_enemy.get('name', '敌人')} 未命中（d20={d20}）")

    state["enemies"] = enemies
    # Earlier actions may have replaced the authoritative gameplay ledger.
    # This attack owns the enemy update, not the caller's pre-move snapshot.
    session.game_state = {**(session.game_state or {}), "enemies": enemies}
    try:
        flag_modified(session, "game_state")
    except Exception:
        pass
    executed_action_types.append("attack")
    return total_damage


def find_closest_alive_enemy_id(
    *,
    enemies: list[dict[str, Any]],
    positions: dict[str, Any],
    player_position: dict[str, Any],
    distance,
) -> str | None:
    target_id = None
    closest_distance = 999
    for enemy in enemies:
        if enemy.get("hp_current", 0) <= 0:
            continue
        enemy_position = positions.get(str(enemy["id"]), {})
        current_distance = distance(player_position, enemy_position)
        if current_distance < closest_distance:
            closest_distance = current_distance
            target_id = enemy["id"]
    return target_id
