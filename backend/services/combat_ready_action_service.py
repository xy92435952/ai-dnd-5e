from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from models import Character, GameLog
from services.combat_attack_damage_service import apply_attack_damage_to_target
from services.combat_attack_roll_service import CombatAttackRollError
from services.combat_attack_targeting_service import get_target_conditions, resolve_attack_target
from services.combat_ai_spell_service import resolve_ai_spell_action
from services.combat_direct_attack_service import PreparedDirectAttack, prepare_direct_attack
from services.combat_direct_spell_service import CombatDirectSpellError, cast_direct_spell
from services.combat_spell_confirm_service import confirm_pending_spell
from services.combat_spell_prepare_service import prepare_spell_roll
from services.combat_spell_resolution_service import CombatSpellResolutionError
from services.combat_spell_roll_service import CombatSpellRollError, spell_action_cost, spell_requires_attack_roll
from services.combat_ready_spell_concentration_service import (
    READY_CONTROL_CAST,
    READY_SPELL_CONCENTRATION_PREFIX,
    build_ready_spell_actor_state,
    build_ready_spell_concentration_name,
    clear_expired_ready_spell_concentration_hold,
    clear_ready_spell_concentration_hold,
    is_ready_spell_concentration,
    matches_ready_control_hold,
    ready_spell_concentration_matches,
    ready_spell_name_from_concentration,
    set_ready_spell_concentration_hold,
)
from services.combat_turn_state_service import DEFAULT_TURN_STATE, get_turn_state, save_turn_state
from services.combat_action_rules_service import can_take_reaction
from services.spell_service import spell_service


READY_TRIGGER_TARGET_MOVES = "target_moves"
READY_TRIGGER_TARGET_DODGES = "target_dodges"
READY_TRIGGER_MATCH_ANY = "any_movement"
READY_TRIGGER_MATCH_ENTERS_REACH = "enters_reach"
READY_TRIGGER_MATCH_LEAVES_REACH = "leaves_reach"
READY_TRIGGER_MATCH_ENTERS_SQUARE = "enters_square"
READY_TRIGGER_MATCHES = {
    READY_TRIGGER_MATCH_ANY,
    READY_TRIGGER_MATCH_ENTERS_REACH,
    READY_TRIGGER_MATCH_LEAVES_REACH,
    READY_TRIGGER_MATCH_ENTERS_SQUARE,
}


def normalize_ready_trigger_match(value: str | None) -> str:
    raw = str(value or "").strip().lower()
    return raw if raw in READY_TRIGGER_MATCHES else READY_TRIGGER_MATCH_ANY


def build_ready_attack_payload(
    *,
    actor_id: str,
    actor_name: str,
    target_id: str,
    target_name: str,
    is_ranged: bool = False,
    condition_text: str | None = None,
    trigger_match: str | None = None,
    attack_maneuver: str | None = None,
) -> dict[str, Any]:
    return {
        "type": "ready_action",
        "action_type": "attack",
        "trigger": READY_TRIGGER_TARGET_MOVES,
        "trigger_match": normalize_ready_trigger_match(trigger_match),
        "actor_id": str(actor_id),
        "actor_name": actor_name,
        "target_id": str(target_id),
        "target_name": target_name,
        "is_ranged": bool(is_ranged),
        **({'attack_maneuver': attack_maneuver} if attack_maneuver else {}),
        "condition_text": condition_text or f"当 {target_name} 移动时发动一次攻击",
    }


def build_ready_spell_payload(
    *,
    actor_id: str,
    actor_name: str,
    target_id: str,
    target_name: str,
    spell_name: str,
    spell_level: int = 0,
    condition_text: str | None = None,
    slot_already_consumed: bool = False,
    slot_key: str | None = None,
    slots_remaining: int | None = None,
    concentration_spell_name: str | None = None,
    trigger: str = READY_TRIGGER_TARGET_MOVES,
    trigger_match: str | None = None,
    trigger_square: dict | None = None,
) -> dict[str, Any]:
    match = normalize_ready_trigger_match(trigger_match)
    circumstance = {
        READY_TRIGGER_MATCH_ENTERS_REACH: '进入我周围5尺内',
        READY_TRIGGER_MATCH_LEAVES_REACH: '离开我周围5尺',
    }.get(match, '移动')
    if trigger_square is not None:
        circumstance = f"进入 ({trigger_square['x']}, {trigger_square['y']}) 高度 {trigger_square['z']:g} 尺"
    if trigger == READY_TRIGGER_TARGET_DODGES:
        circumstance = '完成闪避'
    payload = {
        "type": "ready_action",
        "action_type": "spell",
        "trigger": trigger,
        **({"trigger_match": match} if trigger == READY_TRIGGER_TARGET_MOVES else {}),
        **({'trigger_square': trigger_square} if trigger_square is not None else {}),
        "actor_id": str(actor_id),
        "actor_name": actor_name,
        "target_id": str(target_id),
        "target_name": target_name,
        "spell_name": spell_name,
        "spell_level": int(spell_level or 0),
        "condition_text": condition_text or f"当 {target_name} {circumstance}时施放 {spell_name}",
    }
    payload["requires_concentration"] = True
    from services.combat_spell_reference_service import execution_identity_fields
    payload.update(execution_identity_fields(spell_name))
    from services.combat_magic_missile_service import is_magic_missile
    if is_magic_missile(spell_name):
        payload['magic_missile_policy'] = {'version': 2, 'damage': 'shared_1d4_plus_1', 'events': 'each_dart'}
    payload["concentration_spell_name"] = concentration_spell_name or build_ready_spell_concentration_name(spell_name)
    if slot_already_consumed:
        payload["slot_already_consumed"] = True
        if slot_key:
            payload["slot_key"] = slot_key
        if slots_remaining is not None:
            payload["slots_remaining"] = int(slots_remaining)
    return payload


def build_ready_move_payload(
    *,
    actor_id: str,
    actor_name: str,
    target_id: str,
    target_name: str,
    move_from: dict[str, Any],
    move_to: dict[str, Any],
    move_distance: int,
    condition_text: str | None = None,
    trigger_match: str | None = None,
) -> dict[str, Any]:
    to_x = int(move_to.get("x", 0))
    to_y = int(move_to.get("y", 0))
    return {
        "type": "ready_action",
        "action_type": "move",
        "trigger": READY_TRIGGER_TARGET_MOVES,
        "trigger_match": normalize_ready_trigger_match(trigger_match),
        "actor_id": str(actor_id),
        "actor_name": actor_name,
        "target_id": str(target_id),
        "target_name": target_name,
        "move_from": {"x": int(move_from.get("x", 0)), "y": int(move_from.get("y", 0))},
        "move_to": {"x": to_x, "y": to_y},
        "move_distance": int(move_distance),
        "condition_text": condition_text
        or f"\u5f53 {target_name} \u79fb\u52a8\u65f6\u79fb\u52a8\u5230 ({to_x}, {to_y})",
    }


def build_ready_action_expiry(combat, actor_id: str) -> dict[str, Any] | None:
    turn_state = get_turn_state(combat, str(actor_id))
    ready_action = turn_state.get("ready_action")
    if not isinstance(ready_action, dict) or not ready_action:
        return None

    from services.combat_disguise_service import subtle_disguise_ready_visibility
    expiry = {
        **subtle_disguise_ready_visibility(ready_action, actor_id),
        "type": "ready_action_expired",
        "applied": False,
        "reason": "next_turn_started",
        "trigger": ready_action.get("trigger") or READY_TRIGGER_TARGET_MOVES,
        "trigger_match": normalize_ready_trigger_match(ready_action.get("trigger_match")),
        "actor_id": str(actor_id),
        "actor_name": ready_action.get("actor_name") or str(actor_id),
        "target_id": ready_action.get("target_id"),
        "target_name": ready_action.get("target_name"),
        "action_type": ready_action.get("action_type") or "attack",
    }
    for key in (
        "spell_name",
        "spell_level",
        "requires_concentration",
        "concentration_spell_name",
        "slot_already_consumed",
        "slot_key",
        "slots_remaining",
        "move_to",
        "move_distance",
        READY_CONTROL_CAST,
        "trigger_match",
        "condition_text",
    ):
        if key in ready_action:
            expiry[key] = ready_action.get(key)
    return expiry


def apply_ready_action_expiry_to_turn_state(combat, actor_id: str, expiry: dict[str, Any] | None) -> None:
    if not expiry:
        return
    turn_state = get_turn_state(combat, str(actor_id))
    turn_state.pop("ready_action", None)
    turn_state.pop('ready_trigger_decision', None)
    turn_state["ready_action_expired"] = expiry
    save_turn_state(combat, str(actor_id), turn_state)


def format_ready_action_expiry_log(expiry: dict[str, Any]) -> str:
    actor_name = expiry.get("actor_name") or "目标"
    from services.combat_disguise_service import SUBTLE_READY_OWNER
    if expiry.get(SUBTLE_READY_OWNER):
        return f"{actor_name} 的准备动作到期。"
    action_type = expiry.get("action_type") or "attack"
    target_name = expiry.get("target_name") or expiry.get("target_id") or "目标"
    condition_text = str(expiry.get("condition_text") or "").strip()
    if action_type == "spell":
        action_text = f"准备法术 {expiry.get('spell_name') or '法术'}"
    elif action_type == "move":
        action_text = "准备移动"
    else:
        action_text = "准备攻击"
    if condition_text:
        return f"{actor_name} 的{action_text}条件「{condition_text}」未触发，到下个回合开始时失效。"
    return f"{actor_name} 的{action_text}没有在 {target_name} 移动时触发，到下个回合开始时失效。"


def build_ready_action_expiry_log(session_id: str, expiry: dict[str, Any]) -> GameLog:
    return GameLog(
        session_id=session_id,
        role="system",
        content=format_ready_action_expiry_log(expiry),
        log_type="combat",
        dice_result=expiry,
    )


def validate_ready_spell(spell_name: str | None, spell_level: int) -> dict[str, Any]:
    if not spell_name:
        raise HTTPException(400, "准备法术需要指定法术")
    from services.combat_spell_reference_service import saved_spell_name
    spell_name = saved_spell_name({'spell_name': spell_name})
    spell = spell_service.get(spell_name)
    if not spell:
        raise HTTPException(400, f"未知法术：{spell_name}")
    base_level = int(spell.get("level", 0) or 0)
    effective_spell_level = int(spell_level or base_level or 0)
    slot_error = spell_service.validate_slot_level(spell_name, effective_spell_level)
    if slot_error:
        raise HTTPException(400, slot_error)
    if spell_action_cost(spell) != "action":
        raise HTTPException(400, "当前准备法术仅支持施法时间为动作的法术")
    from services.combat_area_cast_service import supports_ready_area_spell
    if spell.get("aoe") and not supports_ready_area_spell(spell):
        raise HTTPException(400, "当前准备法术仅支持单体法术")
    return spell


async def resolve_ready_actions_for_movement(
    *,
    db,
    session,
    combat,
    moving_id: str,
    old_pos: dict[str, Any] | None,
    new_pos: dict[str, Any] | None,
    combat_service,
    has_ally_adjacent_to,
    resolve_opportunity_attacks=None,
    allow_incoming_reactions: bool = False,
    movement_owner_id: str | None = None,
    movement_depth: int = 0,
    released_only: bool = False,
    excluded_actor_id: str | None = None,
    excluded_actor_ids: set[str] | None = None,
    revalidate_entered_position: bool = False,
    include_elevation: bool = False,
) -> list[dict[str, Any]]:
    if not old_pos or not new_pos or old_pos == new_pos:
        return []

    states = dict(combat.turn_states or {})
    if not states:
        return []

    state = session.game_state or {}
    enemies = list(state.get("enemies") or [])
    results: list[dict[str, Any]] = []

    for actor_id in list(states):
        if actor_id == excluded_actor_id or actor_id in (excluded_actor_ids or ()):
            continue
        from services.combat_banishment_return_ready_spell_service import ready_return_frame
        released = ready_return_frame(combat, actor_id, {'_movement_owner_id': str(movement_owner_id or moving_id),
            '_movement_depth': movement_depth, 'target_id': moving_id})
        weapon_frame = _released_enemy_ready_weapon(combat, actor_id, str(movement_owner_id or moving_id),
            movement_depth, moving_id)
        left_entered_square = revalidate_entered_position and (combat.entity_positions or {}).get(moving_id) != new_pos
        if (released_only or left_entered_square) and not (released or weapon_frame):
            continue
        from services.combat_core_spell_service import resolve_target
        from services.combat_banishment_service import is_banished
        if not released and is_banished(await resolve_target(db, enemies, moving_id)):
            # A released ray still owns a paid checkpoint. Let that frame finish
            # its applied injury and cancel unapplied rays even after departure.
            continue
        if not released and is_banished(await resolve_target(db, enemies, actor_id)):
            continue
        # A nested reaction may already have consumed another actor's Ready.
        turn_state = get_turn_state(combat, actor_id)
        ready = deepcopy((released or {}).get('ready_action') or (weapon_frame or {}).get('ready')
            or turn_state.get('ready_action') or {})
        # A dragged target can defend while a different creature owns the route.
        # Keep this per-trigger context out of the held Ready declaration.
        ready['_movement_owner_id'] = str(movement_owner_id or moving_id)
        ready['_movement_depth'] = movement_depth
        if not (released or weapon_frame) and not _ready_action_matches_movement(
            ready,
            actor_id,
            moving_id,
            old_pos=old_pos,
            new_pos=new_pos,
            positions=combat.entity_positions or {},
            include_elevation=include_elevation,
        ):
            continue

        result = await resolve_ready_action(db=db, session=session, combat=combat,
            actor_id=str(actor_id), target_id=str(moving_id), ready=ready,
            combat_service=combat_service, has_ally_adjacent_to=has_ally_adjacent_to,
            old_pos=old_pos, allow_incoming_reactions=allow_incoming_reactions,
            resolve_opportunity_attacks=resolve_opportunity_attacks)
        if result:
            results.append(result)
            enemies = list((session.game_state or {}).get('enemies') or [])
            if result.get('awaiting_return') or result.get('reaction_prompt') or (result.get("target_new_hp") is not None and result.get("target_new_hp") <= 0):
                break
            # A paid injury can defer its after-damage reaction until actual
            # arrivals finish. Keep later Ready triggers for the saved step.
            from services.combat_banishment_return_push_damage_service import pushing_hit_return_pending
            from services.combat_banishment_return_move_service import moving_hit_return_pending
            if (pushing_hit_return_pending(combat, movement_owner_id or moving_id)
                    or moving_hit_return_pending(combat, movement_owner_id or moving_id)):
                break

    return results


def _released_enemy_ready_weapon(combat, actor_id, owner_id, depth, target_id):
    from services.combat_death_save_service import turn_token
    from services.combat_movement_precision_service import FRAME

    frame = get_turn_state(combat, actor_id).get(FRAME)
    if (frame and frame.get('source') == 'ready' and frame.get('maneuver_stage') == 'paid_enemy_damage'
            and frame.get('decision') == 'continue' and frame.get('turn_token') == turn_token(combat)
            and frame.get('movement_owner_id') == owner_id and frame.get('movement_depth') == depth
            and (frame.get('context') or {}).get('target_id') == target_id):
        return frame
    return None


async def resolve_ready_action(*, db, session, combat, actor_id, target_id, ready,
        combat_service, has_ally_adjacent_to, old_pos=None, allow_incoming_reactions=False,
        resolve_opportunity_attacks=None):
    """Execute one already-matched trigger; its parent owns timing and persistence."""
    from services.combat_banishment_return_ready_spell_service import ready_return_frame, resume_ready_return
    released = ready_return_frame(combat, actor_id, ready)
    if released:
        return await resume_ready_return(db, session, combat, actor_id, released)
    moving_id = str(target_id)
    turn_state = get_turn_state(combat, actor_id)
    enemies = list((session.game_state or {}).get('enemies') or [])
    if ready.get("action_type") == "spell":
        result = await _resolve_ready_spell(
            db=db,
            session=session,
            combat=combat,
            turn_state=turn_state,
            actor_id=str(actor_id),
            moving_id=str(moving_id),
            ready_action=ready,
            enemies=enemies,
            combat_service=combat_service,
            old_pos=old_pos,
            allow_incoming_reactions=allow_incoming_reactions,
        )
        if result:
            from services.combat_ready_spell_hit_service import ENEMY_SHIELD_SOURCE
            from services.ready_enemy_spell_shield_counterspell_service import FLAG
            if ((result.get('reaction_prompt') or {}).get(FLAG)
                    or (result.get('reaction_effect') or {}).get('source') == ENEMY_SHIELD_SOURCE):
                enemies[:] = (session.game_state or {}).get('enemies') or []
    elif ready.get("action_type") == "move":
        result = await _resolve_ready_move(
            db=db,
            session=session,
            combat=combat,
            turn_state=turn_state,
            actor_id=str(actor_id),
            moving_id=str(moving_id),
            ready_action=ready,
            combat_service=combat_service,
            resolve_opportunity_attacks=resolve_opportunity_attacks,
            old_pos=old_pos,
            allow_incoming_reactions=allow_incoming_reactions,
        )
    else:
        result = await _resolve_ready_attack(
            db=db,
            session=session,
            combat=combat,
            turn_state=turn_state,
            actor_id=str(actor_id),
            moving_id=str(moving_id),
            ready_action=ready,
            enemies=enemies,
            combat_service=combat_service,
            has_ally_adjacent_to=has_ally_adjacent_to,
            old_pos=old_pos,
            allow_incoming_reactions=allow_incoming_reactions,
        )
    if result and ready.get('action_type') != 'move' and (
            result.get('target_is_enemy') or result.get('actor_is_enemy')):
        session.game_state = {**(session.game_state or {}), 'enemies': enemies}
        flag_modified(session, 'game_state')
    return result


async def _resolve_ready_attack(
    *,
    db,
    session,
    combat,
    turn_state: dict[str, Any],
    actor_id: str,
    moving_id: str,
    ready_action: dict[str, Any],
    enemies: list[dict[str, Any]],
    combat_service,
    has_ally_adjacent_to,
    old_pos: dict[str, Any] | None = None,
    allow_incoming_reactions: bool = False,
) -> dict[str, Any] | None:
    from services.combat_movement_precision_service import (
        FRAME, saved_ready_attack, resume_ready_attack, MovementPrecisionPending,
    )
    saved_attack = saved_ready_attack(combat, actor_id, ready_action, moving_id)
    paid_enemy_damage = bool(saved_attack and saved_attack.get('maneuver_stage') == 'paid_enemy_damage')
    if turn_state.get("reaction_used") and not saved_attack:
        return _ready_action_reaction_already_used_result(
            db=db,
            session=session,
            combat=combat,
            turn_state=turn_state,
            actor_id=actor_id,
            moving_id=moving_id,
            ready_action=ready_action,
            enemies=enemies,
        )

    actor = await db.get(Character, actor_id)
    if not actor:
        enemy_actor = _ready_enemy_by_id(enemies, actor_id)
        if enemy_actor:
            return await _resolve_enemy_ready_attack(
                db=db,
                session=session,
                combat=combat,
                turn_state=turn_state,
                actor_id=actor_id,
                moving_id=moving_id,
                ready_action=ready_action,
                enemy_actor=enemy_actor,
                enemies=enemies,
                combat_service=combat_service,
                old_pos=old_pos,
                allow_incoming_reactions=allow_incoming_reactions,
            )
        return None
    if not saved_attack and int(actor.hp_current or 0) <= 0:
        return None
    if not saved_attack and not can_take_reaction(actor):
        turn_state.pop("ready_action", None)
        turn_state["ready_action_expired"] = {
            "reason": "reaction_blocked",
            "triggered_by": moving_id,
        }
        save_turn_state(combat, actor_id, turn_state)
        return None

    # A trigger may be ignored while the target is out of reach. Keep the
    # held action for a later legal step, as the monster Ready path does.
    from services.combat_weapon_range_service import check_weapon_range
    from services.combat_ammunition_service import character_melee_reach, choose_attack_weapon
    from services.combat_ready_precision_service import ready_maneuver_choice
    from services.combat_reaction_attack_maneuver_service import lunging_unavailable
    from services.character_control_service import is_ai_controlled
    declared_maneuver, precision_unavailable = ready_maneuver_choice(actor, combat, ready_action)
    can_lunge = (not lunging_unavailable(actor, combat, moving_id, is_ranged=bool(ready_action.get('is_ranged')))
        and (declared_maneuver == 'lunging' or (allow_incoming_reactions and not is_ai_controlled(session, actor))))
    positions = combat.entity_positions or {}
    in_range, _, _ = check_weapon_range(positions.get(str(actor_id)), positions.get(str(moving_id)),
        bool(ready_action.get('is_ranged')), weapon=choose_attack_weapon(actor.equipment, is_ranged=bool(ready_action.get('is_ranged'))),
        melee_reach=character_melee_reach(actor) + (5 if can_lunge else 0))
    if not saved_attack and not in_range:
        return None
    from services.combat_movement_protection_service import MovementProtectionPending
    from services.combat_ready_trigger_service import ready_attack_before_roll, ReadyTriggerPending, clear_ready_trigger
    from services.combat_ready_hit_maneuver_service import stage_ready_roll
    enemy_absorb = None
    try:
        is_ranged = bool(ready_action.get("is_ranged"))
        if paid_enemy_damage:
            if saved_attack.get('decision') != 'continue':
                raise HTTPException(409, '请先完成原准备攻击的吸收元素。')
            prepared = PreparedDirectAttack(**saved_attack['paid_enemy_damage']['prepared'])
            precision_unavailable = saved_attack.get('precision_unavailable')
            enemy_absorb = saved_attack['enemy_absorb_effect']
            source_state = get_turn_state(combat, actor_id)
            source_state.pop(FRAME)
            save_turn_state(combat, actor_id, source_state)
        elif saved_attack:
            precision_unavailable = saved_attack.get('precision_unavailable')
            prepared = await resume_ready_attack(db, session=session, combat=combat, actor=actor,
                enemies=enemies, frame=saved_attack, combat_service=combat_service)
        else:
            prepared = await prepare_direct_attack(
                db,
                combat=combat,
                player=actor,
                player_id=actor_id,
                target_id=moving_id,
                enemies=enemies,
                is_ranged=is_ranged,
                session=session,
                combat_service=combat_service,
                has_ally_adjacent_to=has_ally_adjacent_to,
                reaction_attack=True,
                declared_maneuver=declared_maneuver,
                allow_launch_choice=allow_incoming_reactions,
                defer_hit_effects=allow_incoming_reactions,
                after_roll=(lambda context, result: stage_ready_roll(db, session, combat, actor, ready_action,
                    context, result, precision_unavailable, enemies=enemies)) if allow_incoming_reactions else None,
                before_roll=(lambda target: ready_attack_before_roll(db, session, combat, actor, target,
                    ready_action, old_pos)) if allow_incoming_reactions else None,
            )
    except (MovementProtectionPending, ReadyTriggerPending, MovementPrecisionPending) as waiting:
        return waiting.result
    except CombatAttackRollError as exc:
        clear_ready_trigger(combat, actor_id)
        turn_state = get_turn_state(combat, actor_id)
        turn_state.pop("ready_action", None)
        turn_state["ready_action_failed"] = {
            "reason": exc.detail,
            "triggered_by": moving_id,
        }
        save_turn_state(combat, actor_id, turn_state)
        db.add(GameLog(
            session_id=str(session.id),
            role="system",
            content=f"{actor.name} 的准备动作触发失败：{exc.detail}",
            log_type="combat",
            dice_result={
                "type": "ready_action",
                "applied": False,
                "reason": exc.detail,
                "condition_text": ready_action.get("condition_text"),
                "actor_id": actor_id,
                "target_id": moving_id,
            },
        ))
        return {
            "type": "ready_action",
            "applied": False,
            "actor_id": actor_id,
            "actor_name": actor.name,
            "target_id": moving_id,
            "target_name": ready_action.get("target_name") or moving_id,
            "condition_text": ready_action.get("condition_text"),
            "reason": exc.detail,
        }

    if not paid_enemy_damage:
        clear_ready_trigger(combat, actor_id)
        # Ready paid an action at declaration. Release spends the reaction.
        source_state = {**get_turn_state(combat, actor_id), 'reaction_used': True}
        source_state.pop('ready_action', None)
        save_turn_state(combat, actor_id, source_state)
        if allow_incoming_reactions and prepared.target_is_enemy and prepared.attack_result['hit']:
            waiting, enemy_absorb = await _stage_ready_enemy_absorb(
                db, session, combat, actor, ready_action, prepared, precision_unavailable)
            if waiting or enemy_absorb:
                enemies[:] = (session.game_state or {}).get('enemies') or []
            if waiting:
                return {'type': 'ready_action', 'action_type': 'attack', 'applied': False,
                    'actor_id': actor_id, 'actor_name': prepared.player_name, 'target_id': prepared.target_id,
                    'target_name': prepared.target_name, 'target_is_enemy': True,
                    'awaiting_attack': True, 'reaction_used': True, 'pending_counterspell': True,
                    'attack_result': deepcopy(prepared.attack_result), 'reaction_prompt': waiting,
                    'narration': f'{prepared.target_name}的吸收元素等待反制；准备攻击的原伤害已保存。'}
    if enemy_absorb:
        from services.combat_resistance_service import resolve_typed_damage_resistance

        target = _ready_enemy_by_id(enemies, prepared.target_id)
        if target is None:
            raise HTTPException(409, '原准备攻击的吸收元素目标已改变，请刷新。')
        defended = resolve_typed_damage_resistance(target, prepared.damage_components)
        prepared.damage = defended['damage']
        prepared.damage_evidence = {'damage_resolution_components': defended['components']}
    target_new_hp = None
    target_state = None
    concentration_log = None
    incoming_result = None
    reaction_prompt = None
    if allow_incoming_reactions and not prepared.target_is_enemy:
        from services.combat_move_continuation_service import resolve_movement_hit
        from services.combat_service import AttackResult
        character = await db.get(Character, prepared.target_id)
        raw_result = AttackResult(prepared.attack_result, prepared.raw_damage,
            prepared.damage_roll, '', prepared.damage_type)
        entry = await resolve_movement_hit(db, session, combat, character,
            attacker={'id': actor_id, 'name': actor.name}, result=raw_result,
            damage_components=prepared.damage_components, is_ranged=is_ranged, source='ready',
            deferred_hit_effects=prepared.deferred_hit_effects,
            movement_owner_id=ready_action.get('_movement_owner_id'))
        incoming_result, reaction_prompt = entry['result'], entry['reaction_prompt']
        if not incoming_result['awaiting_damage']:
            target_new_hp = character.hp_current
            target_state = (incoming_result.get('incoming_attack') or {}).get('target_state')
        enemies[:] = list((session.game_state or {}).get('enemies') or [])
    elif prepared.attack_result["hit"]:
        target_new_hp, concentration_log, target_state = await apply_attack_damage_to_target(
            db,
            session_id=str(session.id),
            enemies=enemies,
            target_id=prepared.target_id,
            target_is_enemy=prepared.target_is_enemy,
            damage=prepared.damage,
            session=session,
            is_critical=prepared.attack_result.get("is_crit", False),
            attacker_id=actor_id,
            attacker_is_enemy=False,
            is_melee=not bool(ready_action.get("is_ranged")),
        )
        if concentration_log:
            db.add(concentration_log)

    maneuver_pending = prepared.deferred_hit_effects.get('movement_hit_maneuver')
    maneuver_effect = None
    if maneuver_pending and prepared.target_is_enemy and prepared.attack_result['hit']:
        from services.combat_maneuver_save_service import apply_maneuver_condition
        maneuver_effect = await apply_maneuver_condition(db, session=session, combat=combat,
            pending=maneuver_pending, enemies=enemies, target_state=target_state)
    from services.combat_movement_sweeping_service import start_movement_sweep
    sweeping, sweeping_prompt = await start_movement_sweep(db, session=session, combat=combat, actor=actor,
        pending=maneuver_pending, waiting_primary=bool(reaction_prompt or (incoming_result or {}).get('awaiting_damage')))
    reaction_prompt = sweeping_prompt or reaction_prompt
    from services.combat_movement_pushing_service import start_movement_push
    pushing, pushing_prompt = await start_movement_push(db, session=session, combat=combat, actor=actor,
        pending=maneuver_pending, enemies=enemies,
        waiting_primary=bool(reaction_prompt or (incoming_result or {}).get('awaiting_damage')))
    if pushing:
        maneuver_effect = pushing
        pushed_states = [entry for entry in pushing.get('target_results', []) if entry.get('target_id') == prepared.target_id]
        if pushed_states:
            target_state = {**(target_state or {}), **pushed_states[-1]}
            target_new_hp = target_state.get('hp_current')
            if (incoming_result or {}).get('incoming_attack'):
                incoming_result['incoming_attack']['target_state'] = deepcopy(target_state)
    reaction_prompt = pushing_prompt or reaction_prompt
    from services.combat_movement_maneuvering_service import start_movement_maneuvering
    maneuvering_prompt = await start_movement_maneuvering(db, session=session, combat=combat, actor=actor,
        pending=maneuver_pending, waiting_primary=bool(reaction_prompt or (incoming_result or {}).get('awaiting_damage')))
    reaction_prompt = maneuvering_prompt or reaction_prompt

    # Ready already paid an action when declared. This attack spends only the
    # reaction and must not consume/refresh an attack in the actor's own turn.
    updated_turn_state = {**prepared.turn_state, **get_turn_state(combat, actor_id)}
    # PreparedDirectAttack captured state before the accepted trigger was
    # cleared. Do not reintroduce that private continuation while merging it.
    updated_turn_state.pop('ready_trigger_decision', None)
    updated_turn_state["reaction_used"] = True
    updated_turn_state.pop("ready_action", None)
    updated_turn_state["ready_action_resolved"] = {
        "trigger": READY_TRIGGER_TARGET_MOVES,
        "trigger_match": normalize_ready_trigger_match(ready_action.get("trigger_match")),
        "action_type": "attack",
        "condition_text": ready_action.get("condition_text"),
        "target_id": prepared.target_id,
        "target_name": prepared.target_name,
        "hit": prepared.attack_result["hit"],
        "damage": incoming_result['damage'] if incoming_result else prepared.damage if prepared.attack_result["hit"] else 0,
        **({'awaiting_damage': incoming_result['awaiting_damage']} if incoming_result else {}),
    }
    save_turn_state(combat, actor_id, updated_turn_state)

    damage = incoming_result['damage'] if incoming_result else prepared.damage if prepared.attack_result["hit"] else 0
    outcome = "命中" if prepared.attack_result["hit"] else "未命中"
    narration = (
        f"{prepared.player_name} 的准备动作触发："
        f"{prepared.target_name} 移动时发动攻击，{outcome}"
        f"{f'，造成 {damage} 伤害' if damage else ''}。"
    )
    if incoming_result:
        narration = incoming_result['narration']
        maneuver_effect = maneuver_effect or (incoming_result.get('incoming_attack') or {}).get('maneuver_effect')
    if maneuver_effect:
        narration += ' ' + maneuver_effect['narration']
    enemy_shield = prepared.deferred_hit_effects.get('ready_enemy_shield_effect')
    enemy_defense = enemy_absorb or enemy_shield
    if enemy_shield and enemy_shield.get('hit_blocked'):
        narration += f' {prepared.target_name}的护盾术挡下攻击。'
    elif enemy_shield and enemy_shield.get('counterspelled'):
        narration += f' {prepared.target_name}的护盾术被反制。'
    precision = prepared.attack_result.get('precision_attack')
    if precision:
        narration += f" 精准攻击：{precision['original_total']}＋{precision['roll']}＝{prepared.attack_result['attack_total']}。"
    elif precision_unavailable:
        narration += f' {precision_unavailable}，改为普通攻击。'
    from services.combat_temporary_hp_service import build_character_target_state
    actor_state = {**build_character_target_state(actor), 'class_resources': dict(actor.class_resources or {})}
    dice_result = {
        "type": "ready_action",
        "action_type": "attack",
        "applied": True,
        "trigger": READY_TRIGGER_TARGET_MOVES,
        "trigger_match": normalize_ready_trigger_match(ready_action.get("trigger_match")),
        "condition_text": ready_action.get("condition_text"),
        "actor_id": actor_id,
        "actor_name": prepared.player_name,
        "target_id": prepared.target_id,
        "target_name": prepared.target_name,
        "attack": prepared.attack_result,
        "damage": prepared.damage_roll,
        "total_damage": damage,
        "raw_damage": prepared.raw_damage,
        "damage_components": list(prepared.damage_components),
        **(prepared.damage_evidence if incoming_result is None else {}),
        **({'incoming_attack': incoming_result.get('incoming_attack')} if incoming_result else {}),
        **({'reaction_effect': enemy_defense} if enemy_defense else {}),
        "reaction_used": True,
        "actor_state": actor_state,
        **({'sweeping_attack': sweeping} if sweeping else {}),
        **({'maneuver': maneuver_pending['maneuver'], 'maneuver_damage': prepared.maneuver_damage,
            'maneuver_effect': maneuver_effect} if maneuver_pending else {}),
        **({'precision_unavailable': precision_unavailable} if precision_unavailable else {}),
        **({'awaiting_damage': incoming_result['awaiting_damage']} if incoming_result else {}),
    }
    if target_state is not None:
        dice_result["target_state"] = target_state

    db.add(GameLog(
        session_id=str(session.id),
        role="player",
        content=narration,
        log_type="combat",
        dice_result=dice_result,
    ))

    from services.combat_move_continuation_service import public_move_state
    return {
        "type": "ready_action",
        "action_type": "attack",
        "applied": True,
        "trigger": READY_TRIGGER_TARGET_MOVES,
        "trigger_match": normalize_ready_trigger_match(ready_action.get("trigger_match")),
        "condition_text": ready_action.get("condition_text"),
        "actor_id": actor_id,
        "actor_name": prepared.player_name,
        "target_id": prepared.target_id,
        "target_name": prepared.target_name,
        "attack_result": prepared.attack_result,
        **({'sweeping_attack': sweeping} if sweeping else {}),
        **({'maneuver': maneuver_pending['maneuver'], 'maneuver_damage': prepared.maneuver_damage,
            'maneuver_effect': maneuver_effect} if maneuver_pending else {}),
        "actor_state": actor_state,
        **({'precision_unavailable': precision_unavailable} if precision_unavailable else {}),
        "damage": damage,
        "raw_damage": prepared.raw_damage,
        "damage_components": list(prepared.damage_components),
        **(prepared.damage_evidence if incoming_result is None else {}),
        "damage_roll": prepared.damage_roll,
        "target_new_hp": target_new_hp,
        "target_state": target_state,
        "target_is_enemy": prepared.target_is_enemy,
        "turn_state": public_move_state(updated_turn_state),
        "narration": narration,
        **({'reaction_effect': enemy_defense} if enemy_defense else {}),
        **({'awaiting_damage': incoming_result['awaiting_damage'],
            'incoming_attack': incoming_result.get('incoming_attack'), 'reaction_prompt': reaction_prompt} if incoming_result else {}),
        **({'reaction_prompt': reaction_prompt} if reaction_prompt else {}),
    }


async def _stage_ready_enemy_absorb(db, session, combat, actor, ready, prepared, precision_unavailable):
    from services.combat_attack_service import AttackResult
    from services.combat_movement_hit_maneuver_service import capture_ready_enemy_hit
    from services.ready_enemy_weapon_shield_service import stage_enemy_weapon_absorb

    attack = AttackResult(prepared.attack_result, prepared.raw_damage, prepared.damage_roll, '', prepared.damage_type)
    context = {'target_id': prepared.target_id, 'target_name': prepared.target_name, 'target_is_enemy': True,
        'is_ranged': bool(ready.get('is_ranged')), 'positions': combat.entity_positions or {},
        'ready_precision_unavailable': precision_unavailable}
    frame = capture_ready_enemy_hit(combat, actor, context, attack, ready)
    components = list(prepared.damage_components)
    frame['paid_enemy_damage'] = {'prepared': {**asdict(prepared), 'damage_components': components}}
    return await stage_enemy_weapon_absorb(db, session, combat, actor, frame=frame, damage_components=components)


def _ready_enemy_by_id(enemies: list[dict[str, Any]], actor_id: str) -> dict[str, Any] | None:
    return next((enemy for enemy in enemies if str(enemy.get("id")) == str(actor_id)), None)


def _ready_enemy_actor_state(
    enemy_actor: dict[str, Any],
    actor_id: str,
    *,
    concentration: str | None | object = Ellipsis,
) -> dict[str, Any]:
    resolved_concentration = (
        enemy_actor.get("concentration")
        if concentration is Ellipsis
        else concentration
    )
    return {
        "target_id": str(actor_id),
        "entity_id": str(actor_id),
        "target_name": enemy_actor.get("name") or str(actor_id),
        "concentration": resolved_concentration,
    }


def _clear_enemy_ready_spell_concentration_hold(
    enemy_actor: dict[str, Any],
    actor_id: str,
    ready_action: dict[str, Any],
    *, session=None,
) -> dict[str, Any] | None:
    if (not ready_spell_concentration_matches(ready_action, enemy_actor.get("concentration"))
            or not matches_ready_control_hold(enemy_actor, ready_action)):
        return None
    illusion = bool(ready_action.get('ready_illusion_cast'))
    if illusion:
        from services.combat_ready_illusion_service import matches_enemy_illusion_hold
        if not matches_enemy_illusion_hold(enemy_actor, ready_action):
            return None
    from services.concentration_identity_service import end_concentration_identity
    end_concentration_identity(enemy_actor)
    if (illusion or READY_CONTROL_CAST in ready_action) and session is not None:
        from services.combat_ai_ready_illusion_service import persist_enemy_ready_costs
        persist_enemy_ready_costs(session, enemy_actor)
    return _ready_enemy_actor_state(enemy_actor, actor_id, concentration=None)


def _character_ai_spell_snapshot(character: Character) -> dict[str, Any]:
    derived = dict(character.derived or {})
    return {
        "id": str(character.id),
        "name": character.name,
        "hp_current": character.hp_current,
        "death_saves": dict(character.death_saves or {}),
        "hp_max": derived.get("hp_max"),
        "ac": derived.get("ac"),
        "conditions": list(character.conditions or []),
        "condition_durations": dict(character.condition_durations or {}),
        "derived": derived,
    }


def _ready_action_reaction_already_used_result(
    *,
    db,
    session,
    combat,
    turn_state: dict[str, Any],
    actor_id: str,
    moving_id: str,
    ready_action: dict[str, Any],
    enemies: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    from services.combat_ready_trigger_service import clear_ready_trigger
    clear_ready_trigger(combat, actor_id)
    turn_state = get_turn_state(combat, actor_id)
    action_type = str(ready_action.get("action_type") or "attack")
    actor_name = ready_action.get("actor_name") or str(actor_id)
    target_id = ready_action.get("target_id") or moving_id
    target_name = ready_action.get("target_name") or moving_id
    actor_is_enemy = any(str(enemy.get("id")) == str(actor_id) for enemy in enemies or [])
    from services.combat_disguise_service import subtle_disguise_ready_visibility
    visibility = subtle_disguise_ready_visibility(ready_action, actor_id)
    failure = {
        **visibility,
        "type": "ready_action_failed",
        "action_type": action_type,
        "reason": "reaction_already_used",
        "trigger": READY_TRIGGER_TARGET_MOVES,
        "trigger_match": normalize_ready_trigger_match(ready_action.get("trigger_match")),
        "triggered_by": moving_id,
        "actor_id": actor_id,
        "actor_name": actor_name,
        "target_id": str(target_id),
        "target_name": target_name,
        "condition_text": ready_action.get("condition_text"),
        "reaction_already_used": True,
    }
    if actor_is_enemy:
        failure["actor_is_enemy"] = True
    concentration_transition = {}
    if actor_is_enemy and (ready_action.get('ready_illusion_cast') or READY_CONTROL_CAST in ready_action):
        enemy = _ready_enemy_by_id(enemies, actor_id)
        actor_state = _clear_enemy_ready_spell_concentration_hold(enemy, actor_id, ready_action, session=session)
        if actor_state:
            concentration_transition = {'actor_state':actor_state, 'concentration_ended':True}
            failure.update(concentration_transition)
    if action_type == "spell":
        failure["spell_name"] = ready_action.get("spell_name")
        failure["spell_level"] = ready_action.get("spell_level")
    elif action_type == "move":
        if isinstance(ready_action.get("move_to"), dict):
            failure["move_to"] = dict(ready_action["move_to"])
        if isinstance(ready_action.get("move_from"), dict):
            failure["move_from"] = dict(ready_action["move_from"])

    updated_turn_state = dict(turn_state)
    updated_turn_state.pop("ready_action", None)
    updated_turn_state["ready_action_failed"] = failure
    save_turn_state(combat, actor_id, updated_turn_state)

    dice_result = {
        **failure,
        "type": "ready_action",
        "applied": False,
        "reaction_used": False,
    }
    db.add(GameLog(
        session_id=str(session.id),
        role="system",
        content=f"{actor_name}'s ready action could not trigger because its reaction was already used.",
        log_type="combat",
        dice_result=dice_result,
    ))

    return {
        **visibility,
        "type": "ready_action",
        "action_type": action_type,
        "applied": False,
        "reason": "reaction_already_used",
        "trigger": READY_TRIGGER_TARGET_MOVES,
        "trigger_match": normalize_ready_trigger_match(ready_action.get("trigger_match")),
        "triggered_by": moving_id,
        "condition_text": ready_action.get("condition_text"),
        "actor_id": actor_id,
        "actor_name": actor_name,
        "target_id": str(target_id),
        "target_name": target_name,
        "turn_state": updated_turn_state,
        "reaction_used": False,
        "reaction_already_used": True,
        **concentration_transition,
        **({"actor_is_enemy": True} if actor_is_enemy else {}),
        **({
            "spell_name": ready_action.get("spell_name"),
            "spell_level": ready_action.get("spell_level"),
        } if action_type == "spell" else {}),
    }


def _ready_enemy_attack_action(enemy: dict[str, Any], ready_action: dict[str, Any], *, is_ranged: bool) -> dict[str, Any] | None:
    from services.combat_enemy_weapon_service import available_enemy_actions, _action_is_ranged, unarmed_action
    actions = available_enemy_actions(enemy)
    explicit = ready_action.get("enemy_action")
    if isinstance(explicit, dict):
        # Saved metadata describes an intention, not a second copy of a weapon.
        return next((action for action in actions if
            (explicit.get('id') and action.get('id') == explicit['id']) or
            (not explicit.get('id') and action.get('name') == explicit.get('name'))), None)
    return next((action for action in actions if _action_is_ranged(action) == is_ranged),
        None if is_ranged else unarmed_action(enemy))


def _ready_enemy_attack_derived(enemy: dict[str, Any], ready_action: dict[str, Any], *, is_ranged: bool) -> tuple[dict[str, Any], dict[str, Any] | None]:
    from services.combat_enemy_weapon_service import enemy_action_derived
    action = _ready_enemy_attack_action(enemy, ready_action, is_ranged=is_ranged)
    return (enemy_action_derived(enemy, action), action) if action else ({}, None)


async def _resolve_enemy_ready_attack(
    *,
    db,
    session,
    combat,
    turn_state: dict[str, Any],
    actor_id: str,
    moving_id: str,
    ready_action: dict[str, Any],
    enemy_actor: dict[str, Any],
    enemies: list[dict[str, Any]],
    combat_service,
    old_pos: dict[str, Any] | None = None,
    allow_incoming_reactions: bool = False,
) -> dict[str, Any] | None:
    if int(enemy_actor.get("hp_current") or 0) <= 0:
        return None
    if not can_take_reaction(enemy_actor):
        turn_state.pop("ready_action", None)
        turn_state["ready_action_expired"] = {
            "reason": "reaction_blocked",
            "triggered_by": moving_id,
        }
        save_turn_state(combat, actor_id, turn_state)
        return None

    target = await resolve_attack_target(db, moving_id, enemies, allow_auto_enemy=False, session=session)
    if not target:
        turn_state.pop("ready_action", None)
        turn_state["ready_action_failed"] = {
            "reason": "target_not_found",
            "triggered_by": moving_id,
        }
        save_turn_state(combat, actor_id, turn_state)
        return {
            "type": "ready_action",
            "action_type": "attack",
            "applied": False,
            "actor_id": actor_id,
            "actor_name": enemy_actor.get("name") or actor_id,
            "target_id": moving_id,
            "target_name": ready_action.get("target_name") or moving_id,
            "condition_text": ready_action.get("condition_text"),
            "reason": "target_not_found",
            "actor_is_enemy": True,
        }

    is_ranged = bool(ready_action.get("is_ranged"))
    from services.combat_enemy_weapon_service import initialize_enemy_weapons, persist_enemy_weapons, consume_enemy_weapon, enemy_action_in_range
    if initialize_enemy_weapons(enemy_actor):
        persist_enemy_weapons(session, enemy_actor)
    try:
        attacker_derived, enemy_action = _ready_enemy_attack_derived(enemy_actor, ready_action, is_ranged=is_ranged)
    except CombatAttackRollError:
        attacker_derived, enemy_action = {}, None
    if enemy_action:
        from services.character_roster import CharacterRoster
        from services.combat_enemy_weapon_service import enemy_attack_hands_available
        if not enemy_attack_hands_available(enemy_actor, enemy_action,
                others=[*enemies, *await CharacterRoster(db, session).party()]):
            enemy_action = None
    if enemy_action is None:
        turn_state.pop('ready_action', None)
        turn_state['ready_action_expired'] = {'reason': 'weapon_unavailable', 'triggered_by': moving_id}
        save_turn_state(combat, actor_id, turn_state)
        return None
    from services.combat_enemy_weapon_service import _action_is_ranged
    is_ranged = _action_is_ranged(enemy_action)
    actor_conditions = list(enemy_actor.get("conditions") or [])
    target_conditions = await get_target_conditions(db, target, enemies)
    target_turn_state = get_turn_state(combat, target.id)
    if target_turn_state.get("dodging") and "dodging" not in target_conditions:
        target_conditions.append("dodging")

    # A readied reaction happens after its trigger. Range is checked against
    # the real resulting position; it must never rewind the target like an OA.
    positions = dict(combat.entity_positions or {})
    from services.combat_fear_service import fear_in_sight
    fear_visible = await fear_in_sight(db, enemy_actor, combat=combat, session=session, positions=positions)
    attack_advantage, attack_disadvantage = combat_service.get_attack_modifiers(actor_conditions, enemy_actor,
        target_id=target.id, fear_visible=fear_visible)
    defense_advantage, defense_disadvantage = combat_service.get_defense_modifiers(target_conditions)
    attacker_pos = positions.get(str(actor_id), {})
    target_pos = positions.get(str(target.id), {})
    distance = max(
        abs(int(attacker_pos.get("x", 0) or 0) - int(target_pos.get("x", 0) or 0)),
        abs(int(attacker_pos.get("y", 0) or 0) - int(target_pos.get("y", 0) or 0)),
    )
    if not enemy_action_in_range(enemy_action, distance):
        return None
    protection = None
    if allow_incoming_reactions and not target.is_enemy:
        from services.combat_movement_protection_service import prepare_movement_protection, protection_wait_result
        character = await db.get(Character, target.id)
        prompt, protection = await prepare_movement_protection(db, session, combat, enemy_actor, character,
            source='ready', movement_owner_id=ready_action.get('_movement_owner_id'))
        if prompt:
            return protection_wait_result(enemy_actor, character, prompt, source='ready')
        turn_state = get_turn_state(combat, actor_id)
        attack_disadvantage = attack_disadvantage or bool(protection)
    if 'prone' in target_conditions and distance > 1:
        defense_advantage, defense_disadvantage = combat_service.get_defense_modifiers(
            [condition for condition in target_conditions if condition != 'prone'])
        defense_disadvantage = True
    if turn_state.get('being_helped'):
        attack_advantage = True
        turn_state['being_helped'] = False
    weapon_resource = consume_enemy_weapon(session, enemy_actor, enemy_action)
    from services.armor_proficiency_service import armor_roll_disadvantage
    if armor_roll_disadvantage(enemy_actor, (attacker_derived.get('_weapon_profile') or {}).get('ability')):
        attack_disadvantage = True
    from services.combat_distracting_service import consume_distracting
    if await consume_distracting(db, session=session, combat=combat, target_id=target.id, attacker_id=actor_id, enemies=enemies):
        attack_advantage = True
    attack_result_obj = combat_service.resolve_melee_attack(
        combat=combat,
        attacker_derived=attacker_derived,
        attacker_entity=enemy_actor, target_id=target.id,
        fear_visible=fear_visible,
        target_derived=dict(target.derived or {}),
        advantage=attack_advantage or defense_advantage,
        disadvantage=attack_disadvantage or defense_disadvantage,
        is_ranged=is_ranged,
        attacker_conditions=actor_conditions,
        target_conditions=target_conditions,
        distance=distance,
    )
    attack_result = {
        **attack_result_obj.attack_roll,
        "advantage": (attack_advantage or defense_advantage) and not (attack_disadvantage or defense_disadvantage),
        "disadvantage": (attack_disadvantage or defense_disadvantage) and not (attack_advantage or defense_advantage),
        "roll_state": (
            "cancelled"
            if (attack_advantage or defense_advantage) and (attack_disadvantage or defense_disadvantage)
            else "advantage"
            if (attack_advantage or defense_advantage)
            else "disadvantage"
            if (attack_disadvantage or defense_disadvantage)
            else "normal"
        ),
    }
    from services.combat_movement_protection_service import attach_protection
    attach_protection(attack_result, protection)
    if enemy_action:
        attack_result["enemy_action"] = {key: enemy_action[key] for key in
            ('id', 'name', 'type', 'attack_bonus', 'damage_dice', 'damage_type') if key in enemy_action}
    if weapon_resource:
        attack_result['weapon_resource'] = weapon_resource

    target_new_hp = None
    target_state = None
    concentration_log = None
    incoming_result = None
    reaction_prompt = None
    damage_evidence = {}
    if attack_result.get("hit"):
        from services.eldritch_knight_service import record_eldritch_strike
        record_eldritch_strike(enemy_actor, combat, target.id)
        from services.combat_damage_bonus_service import apply_sustained_damage_effects
        from services.combat_sustained_source_service import capture_sustained_damage_context
        sustained_context = await capture_sustained_damage_context(
            db, attacker=enemy_actor, attacker_id=actor_id, target_id=target.id,
            target_is_enemy=target.is_enemy, enemies=enemies)
        sustained = apply_sustained_damage_effects(damage=attack_result_obj.damage, extra_damage_notes=[],
            attacker_id=actor_id, sustained_context=sustained_context,
            attacker_concentration=enemy_actor.get('concentration'), target_conditions=target_conditions,
            target_id=target.id, target_is_enemy=target.is_enemy, enemies=enemies,
            weapon_damage_type=attack_result_obj.damage_type or enemy_action.get('damage_type', 'bludgeoning'),
            weapon_magical=(attacker_derived.get('_weapon_profile') or {}).get('magical'),
            # Defenses wait until all components of this hit have been grouped.
            apply_damage_with_resistance=lambda amount, *_args: amount,
            is_crit=bool(attack_result.get('is_crit')))
        attack_result_obj.damage = sustained.damage
        if allow_incoming_reactions and not target.is_enemy:
            from services.combat_move_continuation_service import resolve_movement_hit
            character = await db.get(Character, target.id)
            attack_result_obj.attack_roll = attack_result
            entry = await resolve_movement_hit(db, session, combat, character,
                attacker=enemy_actor, result=attack_result_obj, is_ranged=is_ranged, source='ready',
                damage_components=sustained.damage_components,
                movement_owner_id=ready_action.get('_movement_owner_id'))
            incoming_result, reaction_prompt = entry['result'], entry['reaction_prompt']
            if not incoming_result['awaiting_damage']:
                target_new_hp = character.hp_current
                target_state = incoming_result['incoming_attack']['target_state']
            # The shared resolver may have applied retaliation to this attacker.
            enemies[:] = list((session.game_state or {}).get('enemies') or [])
        else:
            defender = (_ready_enemy_by_id(enemies, target.id) if target.is_enemy else await db.get(Character, target.id))
            from services.combat_resistance_service import resolve_typed_damage_resistance, unknown_origin_fields
            resolution = resolve_typed_damage_resistance(defender, sustained.damage_components)
            attack_result_obj.damage = resolution['damage']
            damage_evidence = unknown_origin_fields(resolution)
            target_new_hp, concentration_log, target_state = await apply_attack_damage_to_target(
                db, session_id=str(session.id), enemies=enemies, target_id=target.id,
                target_is_enemy=target.is_enemy, damage=int(attack_result_obj.damage or 0),
                session=session, is_critical=bool(attack_result.get('is_crit')),
                attacker_id=actor_id, attacker_is_enemy=True, is_melee=not is_ranged)
            if concentration_log:
                db.add(concentration_log)

    if not attack_result.get('hit') and allow_incoming_reactions and not target.is_enemy:
        from services.combat_move_continuation_service import resolve_movement_hit
        character = await db.get(Character, target.id)
        attack_result_obj.attack_roll = attack_result
        entry = await resolve_movement_hit(db, session, combat, character,
            attacker=enemy_actor, result=attack_result_obj, is_ranged=is_ranged, source='ready', damage_components=(),
            movement_owner_id=ready_action.get('_movement_owner_id'))
        incoming_result, reaction_prompt = entry['result'], entry['reaction_prompt']
        target_new_hp = character.hp_current

    damage = incoming_result['damage'] if incoming_result else int(attack_result_obj.damage or 0) if attack_result.get('hit') else 0
    updated_turn_state = dict(turn_state)
    updated_turn_state["reaction_used"] = True
    updated_turn_state.pop("ready_action", None)
    updated_turn_state["ready_action_resolved"] = {
        "trigger": READY_TRIGGER_TARGET_MOVES,
        "trigger_match": normalize_ready_trigger_match(ready_action.get("trigger_match")),
        "action_type": "attack",
        "condition_text": ready_action.get("condition_text"),
        "target_id": target.id,
        "target_name": target.name,
        "hit": bool(attack_result.get("hit")),
        "damage": damage,
        "actor_is_enemy": True,
        **({'awaiting_damage': incoming_result['awaiting_damage']} if incoming_result else {}),
    }
    save_turn_state(combat, actor_id, updated_turn_state)

    actor_name = enemy_actor.get("name") or str(actor_id)
    outcome = "hits" if attack_result.get("hit") else "misses"
    narration = incoming_result['narration'] if incoming_result else f"{actor_name}'s ready action triggers as {target.name} moves and {outcome}."
    dice_result = {
        "type": "ready_action",
        "action_type": "attack",
        "applied": True,
        "trigger": READY_TRIGGER_TARGET_MOVES,
        "trigger_match": normalize_ready_trigger_match(ready_action.get("trigger_match")),
        "condition_text": ready_action.get("condition_text"),
        "actor_id": actor_id,
        "actor_name": actor_name,
        "actor_is_enemy": True,
        "target_id": target.id,
        "target_name": target.name,
        "target_is_enemy": target.is_enemy,
        "attack": attack_result,
        "damage": attack_result_obj.damage_roll,
        **damage_evidence,
        **({'incoming_attack': incoming_result.get('incoming_attack')} if incoming_result else {}),
        "total_damage": damage,
        "reaction_used": True,
        **({'awaiting_damage': incoming_result['awaiting_damage']} if incoming_result else {}),
    }
    if target_state is not None:
        dice_result["target_state"] = target_state
    db.add(GameLog(
        session_id=str(session.id),
        role="system",
        content=narration,
        log_type="combat",
        dice_result=dice_result,
    ))

    return {
        "type": "ready_action",
        "action_type": "attack",
        "applied": True,
        "trigger": READY_TRIGGER_TARGET_MOVES,
        "trigger_match": normalize_ready_trigger_match(ready_action.get("trigger_match")),
        "condition_text": ready_action.get("condition_text"),
        "actor_id": actor_id,
        "actor_name": actor_name,
        "actor_is_enemy": True,
        "target_id": target.id,
        "target_name": target.name,
        "target_is_enemy": target.is_enemy,
        "attack_result": attack_result,
        "damage": damage,
        "damage_roll": attack_result_obj.damage_roll,
        **damage_evidence,
        "target_new_hp": target_new_hp,
        "target_state": target_state,
        "turn_state": updated_turn_state,
        "narration": narration,
        **({'awaiting_damage': incoming_result['awaiting_damage'], 'raw_damage': incoming_result['raw_damage'],
            'incoming_attack': incoming_result.get('incoming_attack'), 'reaction_prompt': reaction_prompt} if incoming_result else {}),
    }


def _flatten_opportunity_results(opportunity_results: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    flattened: list[dict[str, Any]] = []
    for opportunity in opportunity_results or []:
        result = dict(opportunity.get("result") or {})
        flattened.append({
            "attacker": opportunity.get("attacker"),
            "target": opportunity.get("target"),
            **result,
        })
    return flattened


async def _resolve_ready_move(
    *,
    db,
    session,
    combat,
    turn_state: dict[str, Any],
    actor_id: str,
    moving_id: str,
    ready_action: dict[str, Any],
    combat_service,
    resolve_opportunity_attacks=None,
    old_pos=None,
    allow_incoming_reactions=False,
) -> dict[str, Any] | None:
    if turn_state.get("reaction_used"):
        return _ready_action_reaction_already_used_result(
            db=db,
            session=session,
            combat=combat,
            turn_state=turn_state,
            actor_id=actor_id,
            moving_id=moving_id,
            ready_action=ready_action,
            enemies=(session.game_state or {}).get("enemies") or [],
        )

    actor = await db.get(Character, actor_id)
    enemy_actor = None
    if actor:
        actor_hp = int(actor.hp_current or 0)
        reaction_actor = actor
    else:
        enemy_actor = _ready_enemy_by_id((session.game_state or {}).get("enemies") or [], actor_id)
        if not enemy_actor:
            return None
        actor_hp = int(enemy_actor.get("hp_current") or 0)
        reaction_actor = enemy_actor
    if actor_hp <= 0:
        return None
    if not can_take_reaction(reaction_actor):
        turn_state.pop("ready_action", None)
        turn_state["ready_action_expired"] = {
            "reason": "reaction_blocked",
            "triggered_by": moving_id,
        }
        save_turn_state(combat, actor_id, turn_state)
        return None

    from services.combat_ready_movement_service import resolve_character_ready_move
    return await resolve_character_ready_move(db, session=session, combat=combat, actor=reaction_actor,
        moving_id=moving_id, ready=ready_action, old_pos=old_pos,
        allow_incoming_reactions=allow_incoming_reactions)


def _ready_spell_trigger_fields(ready):
    trigger = ready.get('trigger') or READY_TRIGGER_TARGET_MOVES
    fields = {'trigger': trigger}
    if trigger == READY_TRIGGER_TARGET_MOVES:
        fields['trigger_match'] = normalize_ready_trigger_match(ready.get('trigger_match'))
    return fields


async def _resolve_enemy_ready_spell(
    *,
    db,
    session,
    combat,
    turn_state: dict[str, Any],
    actor_id: str,
    moving_id: str,
    ready_action: dict[str, Any],
    enemy_actor: dict[str, Any],
    enemies: list[dict[str, Any]],
    combat_service,
    allow_incoming_reactions=False,
) -> dict[str, Any] | None:
    if ready_action.get('spell_target_id') is not None:
        # This adapter supports a saved creature target only. Never reinterpret
        # an explicit object declaration as an attack against its moving trigger.
        raise HTTPException(409, '敌方准备法术暂不支持独立物体目标；原准备保留，未改为攻击触发者。')
    from services.combat_disguise_service import subtle_disguise_ready_visibility
    visibility = subtle_disguise_ready_visibility(ready_action, actor_id)
    actor_name = enemy_actor.get("name") or str(actor_id)
    spell_name = str(ready_action.get("spell_name") or "")
    spell_level = int(ready_action.get("spell_level") or 0)
    concentration_marker = (
        ready_action.get("concentration_spell_name")
        or build_ready_spell_concentration_name(spell_name)
    )

    def fail_ready_spell(
        reason: Any,
        *,
        actor_state: dict[str, Any] | None = None,
        concentration_lost: bool = False,
    ) -> dict[str, Any]:
        actor_state = actor_state or _clear_enemy_ready_spell_concentration_hold(
            enemy_actor, actor_id, ready_action, session=session)
        updated_turn_state = dict(turn_state)
        updated_turn_state.pop("ready_action", None)
        failure = {
            **visibility,
            "type": "ready_action_failed",
            "action_type": "spell",
            "reason": reason,
            "triggered_by": moving_id,
            "actor_id": actor_id,
            "actor_name": actor_name,
            "actor_is_enemy": True,
            "target_id": moving_id,
            "target_name": ready_action.get("target_name") or moving_id,
            "spell_name": spell_name,
            "spell_level": spell_level,
            "concentration_spell_name": concentration_marker,
            "condition_text": ready_action.get("condition_text"),
        }
        if actor_state:
            failure["actor_state"] = actor_state
        if concentration_lost:
            failure["concentration_lost"] = True
        updated_turn_state["ready_action_failed"] = failure
        save_turn_state(combat, actor_id, updated_turn_state)
        dice_result = {
            "type": "ready_action",
            "action_type": "spell",
            "applied": False,
            "reason": reason,
            "trigger": READY_TRIGGER_TARGET_MOVES,
            "actor_id": actor_id,
            "actor_name": actor_name,
            "actor_is_enemy": True,
            "target_id": moving_id,
            "target_name": ready_action.get("target_name") or moving_id,
            "spell_name": spell_name,
            "spell_level": spell_level,
            "concentration_spell_name": concentration_marker,
            "condition_text": ready_action.get("condition_text"),
            "reaction_used": False,
        }
        if actor_state:
            dice_result["actor_state"] = actor_state
        if concentration_lost:
            dice_result["concentration_lost"] = True
        if not visibility:
            db.add(GameLog(session_id=str(session.id), role="system",
                content=f"{actor_name}'s ready spell {spell_name} failed: {reason}",
                log_type="combat", dice_result=dice_result))
        return {
            **visibility,
            "type": "ready_action",
            "action_type": "spell",
            "applied": False,
            "reason": reason,
            "trigger": READY_TRIGGER_TARGET_MOVES,
            "actor_id": actor_id,
            "actor_name": actor_name,
            "actor_is_enemy": True,
            "target_id": moving_id,
            "target_name": ready_action.get("target_name") or moving_id,
            "spell_name": spell_name,
            "spell_level": spell_level,
            "concentration_spell_name": concentration_marker,
            "condition_text": ready_action.get("condition_text"),
            "turn_state": updated_turn_state,
            "reaction_used": False,
            **({"actor_state": actor_state} if actor_state else {}),
            **({"concentration_lost": True} if concentration_lost else {}),
        }

    if int(enemy_actor.get("hp_current") or 0) <= 0:
        return None
    if not can_take_reaction(enemy_actor):
        if ready_action.get('ready_illusion_cast') or READY_CONTROL_CAST in ready_action:
            _clear_enemy_ready_spell_concentration_hold(enemy_actor, actor_id, ready_action, session=session)
        turn_state.pop("ready_action", None)
        turn_state["ready_action_expired"] = {
            "reason": "reaction_blocked",
            "triggered_by": moving_id,
        }
        save_turn_state(combat, actor_id, turn_state)
        return None

    if ready_action.get("requires_concentration", True) and (
            not ready_spell_concentration_matches(ready_action, enemy_actor.get("concentration"))
            or not matches_ready_control_hold(enemy_actor, ready_action)):
        return fail_ready_spell(
            "concentration_lost",
            actor_state=_ready_enemy_actor_state(enemy_actor, actor_id),
            concentration_lost=True,
        )

    from services.combat_spell_reference_service import saved_spell_name
    spell_name = saved_spell_name(ready_action)
    from services.combat_spell_prepare_service import require_single_cast_snapshot
    saved_single = (require_single_cast_snapshot(ready_action.get('single_cast_snapshot'))
        if ready_action.get('single_spell_policy') == 1 else None)
    from services.combat_area_cast_service import supports_ready_area_spell, require_area_cast
    from services.combat_blight_cast_service import saved_blight_cast
    from services.combat_toll_cast_service import saved_toll_cast
    saved_blight = saved_blight_cast(ready_action)
    saved_toll = saved_toll_cast(ready_action)
    saved_area = (require_area_cast(ready_action.get('area_cast_snapshot'))
        if ready_action.get('area_spell_policy') == 1 else None)
    if saved_area:
        from services.combat_burning_hands_target_service import validate_saved_area_aim
        validate_saved_area_aim(ready_action, saved_area, spell_level)
    try:
        original_cast = saved_area or saved_single or saved_blight or saved_toll
        spell = original_cast['spell'] if original_cast else validate_ready_spell(spell_name, spell_level)
        if supports_ready_area_spell(spell) and not saved_area:
            raise HTTPException(400, '旧准备范围法术没有完整原始快照，不能从当前目录补齐。')
    except HTTPException as exc:
        return fail_ready_spell(getattr(exc, "detail", str(exc)))

    effective_spell_level = int(spell_level or spell.get("level", 0) or 0)
    from services.combat_disguise_service import is_disguise_self
    from services.combat_minor_illusion_service import is_minor_illusion
    sensory = is_minor_illusion(spell) or is_disguise_self(spell)
    control_dc = None
    if READY_CONTROL_CAST in ready_action:
        from services.combat_ai_ready_control_service import require_enemy_control_dc
        try:
            control_dc = require_enemy_control_dc(session, combat, actor_id, ready_action)
        except HTTPException as exc:
            return fail_ready_spell(exc.detail)
    grant_paid = bool(ready_action.get('_monster_spell_grant'))
    if effective_spell_level > 0 and not (ready_action.get('slot_already_consumed')
            or grant_paid and (sensory or control_dc is not None)):
        return fail_ready_spell("enemy_ready_spell_slots_not_supported")
    if sensory:
        from services.combat_ai_illusion_service import apply_ai_illusion
        from services.combat_ready_illusion_service import matches_enemy_illusion_hold, require_held_illusion

        try:
            snapshot, _ = require_held_illusion(session, combat, actor_id, ready_action, spell)
        except HTTPException as exc:
            return fail_ready_spell(exc.detail)
        if not matches_enemy_illusion_hold(enemy_actor, ready_action):
            return fail_ready_spell('concentration_lost', actor_state=_ready_enemy_actor_state(enemy_actor, actor_id),
                concentration_lost=True)
        resolution = apply_ai_illusion(session, combat, enemy_actor, name=spell_name, level=effective_spell_level,
            spell=spell, dc=snapshot['dc'], facts={**ready_action, 'ai_illusion_effect_id':snapshot['id'],
                'disguise_save_dc':snapshot['dc']}, target_id=actor_id if is_disguise_self(spell) else None)
        if not resolution.dice_detail.get('illusion_applied'):
            return fail_ready_spell(resolution.mechanical_narration)
        return finish_enemy_ready_spell(db=db, session=session, combat=combat, actor_id=actor_id,
            moving_id=moving_id, ready_action=ready_action, spell=spell, enemy_actor=enemy_actor,
            target_character=None, resolution=resolution, turn_state=turn_state)

    target_character = await db.get(Character, moving_id)
    from services.dnd_rules import get_life_state
    if not target_character or get_life_state(target_character) == 'dead':
        return fail_ready_spell("target_not_found")

    state = session.game_state or {}
    actor_derived = dict(enemy_actor.get("derived") or {})
    if control_dc is not None:
        actor_derived['spell_save_dc'] = control_dc
    from services.character_roster import CharacterRoster
    party = await CharacterRoster(db, session).party()
    if target_character not in party:
        party.append(target_character)
    from services.combat_ready_spell_hit_service import ReadySpellHitPending
    try:
        resolution = await resolve_ai_spell_action(
            db,
            session=session,
            actor_name=actor_name,
            is_enemy=True,
            caster=enemy_actor,
            actor_derived=actor_derived,
            decided_target_id=moving_id,
            decided_reason="enemy ready spell trigger",
            decision={
                "action_type": "spell",
                "action_name": spell_name,
                "spell_level": effective_spell_level,
                "_acid_targets": ready_action.get('_release_target_ids'),
            },
            state=state,
            enemies=enemies,
            enemies_alive=[
                enemy
                for enemy in enemies
                if int(enemy.get("hp_current") or 0) > 0
            ],
            all_characters=[_character_ai_spell_snapshot(character) for character in party],
            spell_service_obj=spell_service,
            combat_service=combat_service,
            positions=dict(combat.entity_positions or {}),
            grid_data=dict(combat.grid_data or {}),
            turn_states=dict(combat.turn_states or {}),
            combat=combat, ready_cast=ready_action, ready_monster_grant_paid=grant_paid and control_dc is not None,
            allow_hit_reactions=allow_incoming_reactions,
        )
    except ReadySpellHitPending as waiting:
        return waiting.result
    if resolution is None:
        return fail_ready_spell("enemy_ready_spell_resolution_failed")

    result = finish_enemy_ready_spell(db=db, session=session, combat=combat, actor_id=actor_id,
        moving_id=moving_id, ready_action=ready_action, spell=spell, enemy_actor=enemy_actor,
        target_character=target_character, resolution=resolution, turn_state=turn_state)
    from services.combat_ready_spell_damage_service import settle_ready_damage
    return await settle_ready_damage(db, session=session, combat=combat, ready=ready_action, spell=spell,
        result=result, contact=getattr(resolution, 'ready_contact', None))


def finish_enemy_ready_spell(*, db, session, combat, actor_id, moving_id, ready_action,
        spell, enemy_actor, target_character, resolution, turn_state):
    actor_name = enemy_actor.get('name') or str(actor_id)
    spell_name = ready_action['spell_name']
    from services.combat_disguise_service import subtle_disguise_ready_visibility
    visibility = subtle_disguise_ready_visibility(ready_action, actor_id)
    effective_spell_level = int(ready_action.get('spell_level') or spell.get('level', 0) or 0)
    concentration_marker = ready_action.get('concentration_spell_name') or build_ready_spell_concentration_name(spell_name)
    actor_state = (
        _ready_enemy_actor_state(enemy_actor, actor_id)
        if spell.get("concentration")
        else _clear_enemy_ready_spell_concentration_hold(enemy_actor, actor_id, ready_action, session=session)
    )
    concentration_transition = {}
    if actor_state:
        if spell.get("concentration") and actor_state["concentration"]:
            concentration_transition = {
                "concentration_started": True,
                "concentration_spell_name": actor_state["concentration"],
            }
        else:
            concentration_transition = {
                "concentration_ended": True,
                "concentration_spell_name": concentration_marker,
            }

    area_complete = getattr(resolution, 'area_spell_complete', False)
    illusion_applied = bool((resolution.dice_detail or {}).get('illusion_applied'))
    independent_target = area_complete or illusion_applied
    target_id = resolution.spell_target if independent_target else resolution.spell_target or moving_id
    target_name = resolution.target_name if independent_target else resolution.target_name or target_character.name
    target_state = resolution.target_state
    target_is_enemy = bool((target_state or {}).get('is_enemy')) if area_complete else illusion_applied and target_id == actor_id
    save_result = resolution.save_result or (target_state or {}).get("save")
    updated_turn_state = dict(turn_state)
    updated_turn_state["reaction_used"] = True
    updated_turn_state.pop("ready_action", None)
    trigger_fields = _ready_spell_trigger_fields(ready_action)
    updated_turn_state["ready_action_resolved"] = {
        **trigger_fields,
        **visibility,
        "action_type": "spell",
        "condition_text": ready_action.get("condition_text"),
        "spell_name": spell_name,
        "spell_level": effective_spell_level,
        "target_id": target_id,
        "target_name": target_name,
        "damage": resolution.damage,
        "heal": resolution.heal,
        "actor_is_enemy": True,
        "target_state": target_state,
        "save_result": save_result,
        'attack': resolution.attack_roll,
        'hit': (resolution.attack_roll or {}).get('hit'),
        **({"actor_state": actor_state} if actor_state else {}),
        **concentration_transition,
    }
    save_turn_state(combat, actor_id, updated_turn_state)

    damage_text = f", dealing {resolution.damage} damage" if resolution.damage else ""
    heal_text = f", healing {resolution.heal} HP" if resolution.heal else ""
    circumstance = ('triggers' if trigger_fields['trigger'] == READY_TRIGGER_TARGET_DODGES
        else f"triggers as {ready_action.get('target_name') or target_name} moves")
    narration = f"{actor_name}'s ready action {circumstance}: {spell_name}{damage_text}{heal_text}."
    if (resolution.dice_detail or {}).get('mechanical_summary'):
        narration += resolution.dice_detail['mechanical_summary']
    dice_result = {
        "type": "ready_action",
        "action_type": "spell",
        "applied": True,
        **trigger_fields,
        "condition_text": ready_action.get("condition_text"),
        "actor_id": actor_id,
        "actor_name": actor_name,
        "actor_is_enemy": True,
        "target_id": target_id,
        "target_name": target_name,
        "target_is_enemy": target_is_enemy,
        "spell_name": spell_name,
        "spell_level": effective_spell_level,
        "dice": resolution.dice_detail,
        "target_results": getattr(resolution, 'target_results', []) or resolution.aoe_results,
        'attack': resolution.attack_roll,
        "damage": resolution.damage,
        "heal": resolution.heal,
        "target_state": target_state,
        "save_result": save_result,
        "reaction_used": True,
        **({"actor_state": actor_state} if actor_state else {}),
        **concentration_transition,
    }
    if not visibility:
        db.add(GameLog(session_id=str(session.id), role="system", content=narration,
            log_type="combat", dice_result=dice_result))

    return {
        "type": "ready_action",
        "action_type": "spell",
        "applied": True,
        **visibility,
        **trigger_fields,
        "condition_text": ready_action.get("condition_text"),
        "actor_id": actor_id,
        "actor_name": actor_name,
        "actor_is_enemy": True,
        "target_id": target_id,
        "target_name": target_name,
        "target_is_enemy": target_is_enemy,
        "spell_name": spell_name,
        "spell_level": effective_spell_level,
        "damage": resolution.damage,
        "heal": resolution.heal,
        "dice_detail": resolution.dice_detail,
        "target_results": getattr(resolution, 'target_results', []) or resolution.aoe_results,
        'attack_result': resolution.attack_roll,
        'hit': (resolution.attack_roll or {}).get('hit'),
        "target_new_hp": resolution.target_new_hp,
        "target_state": target_state,
        "save_result": save_result,
        "turn_state": updated_turn_state,
        "narration": narration,
        **({"actor_state": actor_state} if actor_state else {}),
        **concentration_transition,
    }


async def _resolve_ready_spell(
    *,
    db,
    session,
    combat,
    turn_state: dict[str, Any],
    actor_id: str,
    moving_id: str,
    ready_action: dict[str, Any],
    enemies: list[dict[str, Any]],
    combat_service,
    old_pos=None,
    allow_incoming_reactions=False,
) -> dict[str, Any] | None:
    requires_perception = ready_action.get('ready_illusion_cast') or READY_CONTROL_CAST in ready_action
    if requires_perception and (enemy := _ready_enemy_by_id(enemies, actor_id)):
        from services.combat_ready_illusion_service import perceives_ready_trigger
        if not await perceives_ready_trigger(db, combat, enemy, moving_id, enemies, old_pos, ready_action):
            return None
    if turn_state.get("reaction_used"):
        return _ready_action_reaction_already_used_result(
            db=db,
            session=session,
            combat=combat,
            turn_state=turn_state,
            actor_id=actor_id,
            moving_id=moving_id,
            ready_action=ready_action,
            enemies=enemies,
        )

    actor = await db.get(Character, actor_id)
    if not actor:
        enemy_actor = _ready_enemy_by_id(enemies, actor_id)
        if enemy_actor:
            return await _resolve_enemy_ready_spell(
                db=db,
                session=session,
                combat=combat,
                turn_state=turn_state,
                actor_id=actor_id,
                moving_id=moving_id,
                ready_action=ready_action,
                enemy_actor=enemy_actor,
                enemies=enemies,
                combat_service=combat_service,
                allow_incoming_reactions=allow_incoming_reactions,
            )
        return None
    from services.ready_counterspell_service import require_ready_metamagic_receipt
    from services.combat_ready_spell_targets_service import is_twinned_ready, ready_twinned_hold_matches

    require_ready_metamagic_receipt(session, combat, actor_id, ready_action)
    if int(actor.hp_current or 0) <= 0:
        return None
    if not can_take_reaction(actor):
        turn_state.pop("ready_action", None)
        turn_state["ready_action_expired"] = {
            "reason": "reaction_blocked",
            "triggered_by": moving_id,
        }
        save_turn_state(combat, actor_id, turn_state)
        return None

    from services.combat_disguise_service import subtle_disguise_ready_visibility
    visibility = subtle_disguise_ready_visibility(ready_action, actor_id)
    spell_name = str(ready_action.get("spell_name") or "")
    spell_level = int(ready_action.get("spell_level") or 0)
    concentration_marker = ready_action.get("concentration_spell_name") or build_ready_spell_concentration_name(spell_name)
    if ready_action.get("requires_concentration", True) and (
            not ready_spell_concentration_matches(ready_action, actor.concentration)
            or not ready_twinned_hold_matches(actor, ready_action)):
        from services.combat_ready_trigger_service import clear_ready_trigger
        clear_ready_trigger(combat, actor_id)
        turn_state = get_turn_state(combat, actor_id)
        actor_state = build_ready_spell_actor_state(actor)
        turn_state.pop("ready_action", None)
        turn_state["ready_action_failed"] = {
            **visibility,
            "type": "ready_action_failed",
            "action_type": "spell",
            "reason": "concentration_lost",
            "triggered_by": moving_id,
            "spell_name": spell_name,
            "concentration_spell_name": concentration_marker,
            "condition_text": ready_action.get("condition_text"),
            "actor_state": actor_state,
        }
        save_turn_state(combat, actor_id, turn_state)
        narration = f"{actor.name} 的准备法术 {spell_name} 因专注中断而消散。"
        dice_result = {
            "type": "ready_action",
            "action_type": "spell",
            "applied": False,
            "reason": "concentration_lost",
            "concentration_lost": True,
            "trigger": READY_TRIGGER_TARGET_MOVES,
            "actor_id": actor_id,
            "actor_name": actor.name,
            "target_id": moving_id,
            "target_name": ready_action.get("target_name") or moving_id,
            "spell_name": spell_name,
            "spell_level": spell_level,
            "concentration_spell_name": concentration_marker,
            "condition_text": ready_action.get("condition_text"),
            "actor_state": actor_state,
            "reaction_used": False,
        }
        if not visibility:
            db.add(GameLog(session_id=str(session.id), role="system", content=narration,
                log_type="combat", dice_result=dice_result))
        return {
            **visibility,
            "type": "ready_action",
            "action_type": "spell",
            "applied": False,
            "reason": "concentration_lost",
            "concentration_lost": True,
            "actor_id": actor_id,
            "actor_name": actor.name,
            "target_id": moving_id,
            "target_name": ready_action.get("target_name") or moving_id,
            "spell_name": spell_name,
            "spell_level": spell_level,
            "concentration_spell_name": concentration_marker,
            "condition_text": ready_action.get("condition_text"),
            "actor_state": actor_state,
            "turn_state": turn_state,
            "narration": narration,
            "reaction_used": False,
        }

    from services.combat_ready_spell_hit_service import ReadySpellHitPending
    from services.combat_ready_trigger_service import (
        FRAME as TRIGGER_FRAME, ReadyTriggerPending, clear_ready_trigger, movement_ready_spell,
        ready_action_before_release,
    )
    from services.ready_enemy_spell_shield_counterspell_service import ReadySpellOriginConflict
    from services.combat_spell_reference_service import saved_spell_name
    spell_name = saved_spell_name(ready_action)
    from services.combat_spell_prepare_service import require_single_cast_snapshot
    saved_single = (require_single_cast_snapshot(ready_action.get('single_cast_snapshot'))
        if ready_action.get('single_spell_policy') == 1 else None)
    from services.combat_area_cast_service import supports_ready_area_spell, require_area_cast
    from services.combat_blight_cast_service import saved_blight_cast
    from services.combat_toll_cast_service import saved_toll_cast
    saved_blight = saved_blight_cast(ready_action)
    saved_toll = saved_toll_cast(ready_action)
    saved_area = (require_area_cast(ready_action.get('area_cast_snapshot'))
        if ready_action.get('area_spell_policy') == 1 else None)
    if saved_area:
        from services.combat_burning_hands_target_service import validate_saved_area_aim
        validate_saved_area_aim(ready_action, saved_area, spell_level)
    try:
        original_cast = saved_area or saved_single or saved_blight or saved_toll
        spell = original_cast['spell'] if original_cast else validate_ready_spell(spell_name, spell_level)
        if supports_ready_area_spell(spell) and not saved_area:
            raise HTTPException(400, '旧准备范围法术没有完整原始快照，不能从当前目录补齐。')
        from services.artificer_initiate_service import require_ready_payment
        initiate_payment = require_ready_payment(session, combat, actor, ready_action)
        from services.combat_minor_illusion_service import is_minor_illusion
        from services.combat_disguise_service import is_disguise_self
        minor_illusion = is_minor_illusion(spell)
        disguise_self = is_disguise_self(spell)
        original_illusion = None
        if minor_illusion or disguise_self or is_twinned_ready(ready_action):
            from services.combat_ready_illusion_service import perceives_ready_trigger

            if not await perceives_ready_trigger(db, combat, actor, moving_id, enemies, old_pos, ready_action):
                return None
        if minor_illusion or disguise_self:
            from services.combat_ready_illusion_service import require_held_illusion

            original_illusion = require_held_illusion(session, combat, actor_id, ready_action, spell)
        if allow_incoming_reactions:
            await ready_action_before_release(db, session, combat, actor, moving_id, ready_action, old_pos)
            if movement_ready_spell(combat, ready_action):
                release = get_turn_state(combat, actor_id).get(TRIGGER_FRAME) or {}
                if release.get('decision') == 'ready_spell' and release.get('release_origin'):
                    ready_action['_ready_release_origin'] = deepcopy(release['release_origin'])
                elif not release.get('decision'):
                    from services.character_control_service import is_ai_controlled
                    if is_ai_controlled(session, actor):
                        ready_action['_ready_automatic_release'] = True
        clear_ready_trigger(combat, actor_id)
        turn_state = get_turn_state(combat, actor_id)
        from services.combat_magic_missile_service import is_magic_missile
        from services.combat_core_spell_service import core_spell_kind
        from services.combat_temporary_hp_service import is_armor_of_agathys
        self_ward = is_armor_of_agathys(spell_name, spell)
        if (spell.get('type') == 'damage' or spell_requires_attack_roll(spell_name, spell) or is_magic_missile(spell_name, spell)
                or core_spell_kind(spell_name, spell) == 'banishment' or self_ward or saved_area or original_illusion):
            result = await _resolve_ready_spell_attack(
                db=db,
                session=session,
                combat=combat,
                actor=actor,
                actor_id=actor_id,
                spell_name=spell_name,
                spell_level=spell_level,
                spell=spell,
                target_id=(None if minor_illusion else actor_id if self_ward or disguise_self
                    else ready_action.get('spell_target_id') or moving_id),
                enemies=enemies,
                slot_already_consumed=bool(ready_action.get("slot_already_consumed")),
                character_level=ready_action.get('character_level'),
                ready_action=ready_action, allow_incoming_reactions=allow_incoming_reactions,
                original_illusion=original_illusion,
            )
        else:
            release_targets = [moving_id]
            if is_twinned_ready(ready_action):
                release_targets = ready_action.get('_release_target_ids') or []
                if not release_targets:
                    from services.character_control_service import is_ai_controlled
                    from services.combat_ready_spell_targets_service import auto_ready_twinned_targets
                    if is_ai_controlled(session, actor):
                        release_targets = await auto_ready_twinned_targets(db, session, combat, actor, spell)
                    if not release_targets:
                        return None
            result = await cast_direct_spell(
                db,
                session_id=str(session.id),
                session=session,
                combat_obj=combat,
                caster=actor,
                caster_id=actor_id,
                spell_name=spell_name,
                spell_level=spell_level,
                target_id=release_targets[0],
                target_ids=release_targets,
                skip_turn_state_validation=True,
                skip_turn_state_consumption=True,
                skip_slot_consumption=bool(ready_action.get("slot_already_consumed") or initiate_payment),
                ready_cast=ready_action,
                character_level=ready_action.get('character_level'),
            )
    except (ReadySpellHitPending, ReadyTriggerPending) as waiting:
        return waiting.result
    except ReadySpellOriginConflict:
        raise
    except (CombatDirectSpellError, CombatSpellRollError, CombatSpellResolutionError, HTTPException) as exc:
        detail = getattr(exc, "detail", str(exc))
        if is_twinned_ready(ready_action):
            if isinstance(exc, HTTPException):
                raise
            raise HTTPException(getattr(exc, 'status_code', 400), detail) from exc
        actor_state = clear_ready_spell_concentration_hold(actor, ready_action)
        turn_state.pop("ready_action", None)
        turn_state["ready_action_failed"] = {**visibility, "reason": detail, "triggered_by": moving_id}
        save_turn_state(combat, actor_id, turn_state)
        if not visibility:
            db.add(GameLog(
                session_id=str(session.id),
                role="system",
                content=f"{actor.name} 的准备法术触发失败：{detail}",
                log_type="combat",
                dice_result={
                    "type": "ready_action",
                    "action_type": "spell",
                    "applied": False,
                    "reason": detail,
                    "condition_text": ready_action.get("condition_text"),
                    "actor_id": actor_id,
                    "target_id": moving_id,
                    "spell_name": spell_name,
                },
            ))
        return {
            **visibility,
            "type": "ready_action",
            "action_type": "spell",
            "applied": False,
            "actor_id": actor_id,
            "actor_name": actor.name,
            "target_id": moving_id,
            "target_name": ready_action.get("target_name") or moving_id,
            "spell_name": spell_name,
            "condition_text": ready_action.get("condition_text"),
            "reason": detail,
            "actor_state": actor_state,
        }

    contact = getattr(result, 'ready_contact', None)
    result = finish_character_ready_spell(db=db, session=session, combat=combat, actor=actor,
        actor_id=actor_id, moving_id=moving_id, ready_action=ready_action, spell=spell,
        result=result, turn_state=turn_state, enemies=enemies)
    from services.combat_ready_spell_damage_service import settle_ready_damage
    return await settle_ready_damage(db, session=session, combat=combat, ready=ready_action, spell=spell,
        result=result, contact=contact)


def finish_character_ready_spell(*, db, session, combat, actor, actor_id, moving_id,
        ready_action, spell, result, turn_state, enemies):
    spell_name = ready_action['spell_name']
    from services.combat_ready_spell_hit_service import ENEMY_SHIELD_SOURCE
    shield = (getattr(result, 'log_dice_result', None) or {}).get('reaction_effect') or {}
    enemy_shield = shield if shield.get('source') == ENEMY_SHIELD_SOURCE else None
    from services.combat_temporary_hp_service import is_armor_of_agathys
    from services.combat_disguise_service import is_disguise_self, subtle_disguise_ready_visibility
    visibility = subtle_disguise_ready_visibility(ready_action, actor_id)
    target_name = (actor.name if is_armor_of_agathys(spell_name, spell) or is_disguise_self(spell)
        else ready_action.get('spell_target_name') or ready_action.get('target_name') or moving_id)
    if ready_action.get('metamagic') == 'twinned' and result.target_state:
        target_name = result.target_state.get('target_name') or target_name
    spell_level = int(ready_action.get('spell_level') or 0)
    concentration_marker = ready_action.get('concentration_spell_name') or build_ready_spell_concentration_name(spell_name)
    for concentration_log in result.concentration_logs:
        db.add(concentration_log)
    for wild_magic_log in getattr(result, "wild_magic_logs", []):
        db.add(wild_magic_log)

    actor_state = build_ready_spell_actor_state(actor) if spell.get("concentration") else clear_ready_spell_concentration_hold(actor, ready_action)
    if enemy_shield and not actor_state and actor.concentration is None:
        actor_state = build_ready_spell_actor_state(actor)
    concentration_transition = {}
    if actor_state:
        if spell.get("concentration") and actor.concentration:
            concentration_transition = {
                "concentration_started": True,
                "concentration_spell_name": actor.concentration,
            }
        else:
            concentration_transition = {
                "concentration_ended": True,
                "concentration_spell_name": concentration_marker,
            }

    updated_turn_state = dict(result.turn_state or turn_state)
    updated_turn_state["reaction_used"] = True
    updated_turn_state.pop("ready_action", None)
    attack_roll = (getattr(result, "log_dice_result", None) or {}).get("attack")
    trigger_fields = _ready_spell_trigger_fields(ready_action)
    updated_turn_state["ready_action_resolved"] = {
        **trigger_fields,
        **visibility,
        "action_type": "spell",
        "condition_text": ready_action.get("condition_text"),
        "spell_name": spell_name,
        "target_id": result.target_id or moving_id,
        "target_name": target_name,
        "damage": result.damage,
        "heal": result.heal,
        **({"hit": bool(attack_roll.get("hit")), "attack": attack_roll} if attack_roll else {}),
        **({"actor_state": actor_state} if actor_state else {}),
        **concentration_transition,
        **({
            "slot_already_consumed": True,
            "slot_key": ready_action.get("slot_key"),
            "slots_remaining": ready_action.get("slots_remaining"),
        } if ready_action.get("slot_already_consumed") else {}),
    }
    save_turn_state(combat, actor_id, updated_turn_state)

    damage_text = f"，造成 {result.damage} 伤害" if result.damage else ""
    heal_text = f"，恢复 {result.heal} HP" if result.heal and ready_action.get('metamagic') != 'twinned' else ""
    object_text = ''
    if ready_action.get('spell_target_id'):
        object_text = '，对场景植物施法' if ready_action.get('blight_spell_policy') == 1 else '，攻击物体' + target_name
    circumstance = ('触发后' if trigger_fields['trigger'] == READY_TRIGGER_TARGET_DODGES
        else f"{ready_action.get('target_name') or moving_id} 移动时")
    narration = (
        f"{actor.name} 的准备动作触发："
        f"{circumstance}施放 {spell_name}"
        f"{object_text}"
        f"{damage_text}{heal_text}。"
    )
    target_state = result.target_state
    if (result.dice_detail or {}).get('mechanical_summary'):
        narration += result.dice_detail['mechanical_summary']
    dice_result = {
        "type": "ready_action",
        "action_type": "spell",
        "applied": True,
        **trigger_fields,
        "condition_text": ready_action.get("condition_text"),
        "actor_id": actor_id,
        "actor_name": actor.name,
        "target_id": result.target_id or moving_id,
        "target_name": target_name,
        "spell_name": spell_name,
        "spell_level": spell_level,
        "dice": result.dice_detail,
        "target_results": getattr(result, 'target_results', []) or result.aoe_results,
        "attack": attack_roll,
        "damage": result.damage,
        "heal": result.heal,
        "target_state": target_state,
        "save_result": (target_state or {}).get("save"),
        "aoe": result.aoe_results,
        "reaction_used": True,
        **({'reaction_effect': deepcopy(enemy_shield)} if enemy_shield else {}),
        **({"actor_state": actor_state} if actor_state else {}),
        **concentration_transition,
        **({
            "slot_already_consumed": True,
            "slot_key": ready_action.get("slot_key"),
            "slots_remaining": ready_action.get("slots_remaining"),
        } if ready_action.get("slot_already_consumed") else {}),
    }

    if not visibility:
        db.add(GameLog(session_id=str(session.id), role="player", content=narration,
            log_type="combat", dice_result=dice_result))

    target_is_enemy = any(str(enemy.get("id")) == str(result.target_id or moving_id) for enemy in enemies)
    return {
        "type": "ready_action",
        "action_type": "spell",
        "applied": True,
        **trigger_fields,
        **visibility,
        "condition_text": ready_action.get("condition_text"),
        "actor_id": actor_id,
        "actor_name": actor.name,
        "target_id": result.target_id or moving_id,
        "target_name": target_name,
        "spell_name": spell_name,
        "spell_level": spell_level,
        "damage": result.damage,
        "heal": result.heal,
        "attack_result": attack_roll,
        "hit": attack_roll.get("hit") if attack_roll else None,
        "dice_detail": result.dice_detail,
        "target_results": getattr(result, 'target_results', []) or result.aoe_results,
        "target_new_hp": result.target_new_hp,
        "target_state": target_state,
        "target_is_enemy": target_is_enemy,
        **({'reaction_effect': deepcopy(enemy_shield)} if enemy_shield else {}),
        "turn_state": updated_turn_state,
        "narration": narration,
        **({"actor_state": actor_state} if actor_state else {}),
        **concentration_transition,
        **({
            "slot_already_consumed": True,
            "slot_key": ready_action.get("slot_key"),
            "slots_remaining": ready_action.get("slots_remaining"),
        } if ready_action.get("slot_already_consumed") else {}),
    }


async def _resolve_ready_spell_attack(
    *,
    db,
    session,
    combat,
    actor,
    actor_id: str,
    spell_name: str,
    spell_level: int,
    spell: dict[str, Any],
    target_id: str | None,
    enemies: list[dict[str, Any]],
    slot_already_consumed: bool = False,
    character_level: int | None = None,
    ready_action=None,
    allow_incoming_reactions=False,
    original_illusion=None,
):
    from services.cantrip_source_service import bind_spell, CAST_KEY
    spell = bind_spell(actor, spell, spell_name=spell_name, saved=(ready_action or {}).get(CAST_KEY), paid=True)
    from services.combat_magic_missile_service import is_magic_missile
    from services.combat_ray_spell_service import is_ray_spell
    from services.combat_ready_trigger_service import held_ordinary_ready_area, held_ordinary_ready_single_attack
    from services.combat_acid_splash_service import held_ready_acid_splash
    from services.combat_temporary_hp_service import is_armor_of_agathys
    from services.combat_slow_cast_service import is_slow
    from services.combat_minor_illusion_service import is_minor_illusion
    from services.combat_disguise_service import is_disguise_self
    illusion_snapshot, sensory_choice = original_illusion or (None, None)
    release_targets = ([str(actor_id)] if is_armor_of_agathys(spell_name, spell)
        else ready_action.get('_release_target_ids') or ([target_id] if target_id is not None else []))
    if is_slow(spell) and not ready_action.get('_release_target_ids'):
        from services.combat_ready_spell_targets_service import auto_ready_slow_targets, release_target_prompt

        choice = await release_target_prompt(db, session, combat, actor, ready_action)
        release_targets = auto_ready_slow_targets(session, choice)
        if not release_targets:
            from services.combat_ready_trigger_service import ReadyTriggerPending
            raise ReadyTriggerPending(None)
    if allow_incoming_reactions and (spell.get('name_en') == 'Fire Bolt'
            or is_magic_missile(spell_name, spell) or is_ray_spell(spell)
            or held_ordinary_ready_single_attack(ready_action) or held_ordinary_ready_area(ready_action)
            or held_ready_acid_splash(ready_action)):
        from services.ready_enemy_spell_shield_counterspell_service import require_ready_spell_origin
        require_ready_spell_origin(session, combat, ready_action, target_id)
    from services.combat_toll_cast_service import saved_toll_cast
    prepared = await prepare_spell_roll(
        db,
        combat_obj=combat,
        session=session,
        caster=actor,
        caster_id=actor_id,
        spell_name=spell_name,
        spell_level=spell_level,
        spell=spell,
        target_id=target_id,
        target_ids=release_targets,
        enemies=enemies,
        default_turn_state=DEFAULT_TURN_STATE,
        get_turn_state=get_turn_state,
        consume_slot=spell_service.consume_slot,
        calc_upcast_dice=spell_service.calc_upcast_dice,
        skip_turn_state_validation=True,
        skip_slot_validation=slot_already_consumed or illusion_snapshot is not None,
        store_pending_spell_result=False,
        release_readied_spell=True,
        ray_targeting=(ready_action or {}).get('ray_targeting'),
        magic_missile_policy=(ready_action or {}).get('magic_missile_policy'),
        chromatic_orb_plan=(ready_action or {}).get('chromatic_orb_plan'),
        single_spell_policy=(ready_action or {}).get('single_spell_policy'),
        single_cast_snapshot=(ready_action or {}).get('single_cast_snapshot'),
        area_spell_policy=(ready_action or {}).get('area_spell_policy'),
        area_cast_snapshot=(ready_action or {}).get('area_cast_snapshot'),
        blight_spell_policy=(ready_action or {}).get('blight_spell_policy'),
        blight_cast_snapshot=(ready_action or {}).get('blight_cast_snapshot'),
        blight_plant_target=bool((ready_action or {}).get('blight_spell_policy') == 1
            and (ready_action or {}).get('spell_target_id')),
        saved_toll=saved_toll_cast(ready_action),
        aoe_center=(ready_action or {}).get('aoe_center'),
        aoe_direction=(ready_action or {}).get('aoe_direction'),
        area_include_origin=(ready_action or {}).get('area_include_origin'),
        area_face_offset_ft=(ready_action or {}).get('area_face_offset_ft'),
        illusion_placement=sensory_choice if is_minor_illusion(spell) else None,
        disguise_cast=sensory_choice if is_disguise_self(spell) else None,
    )
    pending_spell = dict(prepared.pending_spell)
    # Resolve/validate with today's catalog, but continue the paid declaration's
    # original label in effects, concentration and defensive continuations.
    pending_spell['spell_name'] = ready_action['spell_name']
    pending_spell['action_cost'] = 'none'  # Ready paid its action at declaration; release is a reaction.
    pending_spell['cast_costs_paid'] = True
    if illusion_snapshot:
        pending_spell.update(pending_spell_id=illusion_snapshot['id'], ready_illusion_cast=illusion_snapshot)
        if is_disguise_self(spell):
            pending_spell['disguise_save_dc'] = illusion_snapshot['dc']
    if ready_action.get('wild_magic_declared'):
        pending_spell['wild_magic_declared'] = True
        pending_spell['wild_magic_deferred_resolution'] = deepcopy(ready_action.get('wild_magic_deferred_resolution'))
    if character_level is not None:
        pending_spell['character_level'] = character_level
    if slot_already_consumed:
        pending_spell["slot_already_consumed"] = True
    confirmed = await confirm_pending_spell(
        db,
        session_id=str(session.id),
        combat_obj=combat,
        caster=actor,
        caster_entity_id=actor_id,
        pending=pending_spell,
        spell=spell,
        state=session.game_state or {},
        enemies=enemies,
        damage_values=None,
        session=session,
        spell_service_obj=spell_service,
        check_combat_outcome_func=None,  # The parent movement completes its remaining triggers first.
        save_origin={'source': 'ready_spell', 'caster_id': actor_id, 'ready_action': ready_action,
            'allow_hit_reactions': allow_incoming_reactions},
    )
    if original_illusion and confirmed.cancelled:
        raise HTTPException(409, confirmed.narration)
    return confirmed


def ready_grid_distance(a: dict[str, Any] | None, b: dict[str, Any] | None, *,
        include_elevation: bool = False) -> float | None:
    if not a or not b:
        return None
    try:
        elevation = abs(float(a.get("z") or 0) - float(b.get("z") or 0)) / 5 if include_elevation else 0
        return max(
            abs(int(a.get("x", 0)) - int(b.get("x", 0))),
            abs(int(a.get("y", 0)) - int(b.get("y", 0))),
            elevation,
        )
    except (TypeError, ValueError):
        return None


def at_ready_square(position, square):
    from services.combat_area_target_service import sphere_board_position

    return (sphere_board_position(position) and sphere_board_position(square)
        and position['x'] == square['x'] and position['y'] == square['y']
        and position.get('z', 0) == square.get('z', 0))


def _ready_action_matches_movement(
    ready_action: dict[str, Any],
    actor_id: str,
    moving_id: str,
    *,
    old_pos: dict[str, Any] | None = None,
    new_pos: dict[str, Any] | None = None,
    positions: dict[str, Any] | None = None,
    include_elevation: bool = False,
) -> bool:
    if not ready_action or ready_action.get("action_type") not in {"attack", "spell", "move"}:
        return False
    if ready_action.get("trigger") != READY_TRIGGER_TARGET_MOVES:
        return False
    if str(actor_id) == str(moving_id):
        return False
    target_id = ready_action.get("target_id")
    if target_id is None or str(target_id) != str(moving_id):
        return False

    trigger_match = normalize_ready_trigger_match(ready_action.get("trigger_match"))
    if trigger_match == READY_TRIGGER_MATCH_ANY:
        return True
    if trigger_match == READY_TRIGGER_MATCH_ENTERS_SQUARE:
        from services.combat_area_target_service import sphere_board_position
        square = ready_action.get('trigger_square')
        return sphere_board_position(old_pos) and not at_ready_square(old_pos, square) and at_ready_square(new_pos, square)

    actor_pos = (positions or {}).get(str(actor_id))
    measures_height = include_elevation or bool(ready_action.get('ready_illusion_cast'))
    old_distance = ready_grid_distance(actor_pos, old_pos, include_elevation=measures_height)
    new_distance = ready_grid_distance(actor_pos, new_pos, include_elevation=measures_height)
    if old_distance is None or new_distance is None:
        return False

    if trigger_match == READY_TRIGGER_MATCH_ENTERS_REACH:
        return old_distance > 1 and new_distance <= 1
    if trigger_match == READY_TRIGGER_MATCH_LEAVES_REACH:
        return old_distance <= 1 and new_distance > 1
    return True


def matching_ready_action_actor_ids_for_movement(
    combat,
    *,
    moving_id: str,
    old_pos: dict[str, Any] | None,
    new_pos: dict[str, Any] | None,
    include_elevation: bool = False,
) -> set[str]:
    if not old_pos or not new_pos or old_pos == new_pos:
        return set()
    states = dict(getattr(combat, "turn_states", None) or {})
    if not states:
        return set()
    positions = dict(getattr(combat, "entity_positions", None) or {})
    return {
        str(actor_id)
        for actor_id, raw_turn_state in states.items()
        if _ready_action_matches_movement(
            (raw_turn_state or {}).get("ready_action") or {},
            str(actor_id),
            str(moving_id),
            old_pos=old_pos,
            new_pos=new_pos,
            positions=positions,
            include_elevation=include_elevation,
        )
    }
