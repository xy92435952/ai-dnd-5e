from __future__ import annotations

import random
from math import ceil
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.orm.attributes import flag_modified

from models import Character
from schemas.physical_damage import TouchPosition
from services.armor_proficiency_service import armor_roll_context
from services.combat_attack_damage_service import apply_attack_damage_to_target
from services.combat_concentration_effect_service import discard_condition_sources
from services.combat_grid_service import chebyshev_distance
from services.combat_resistance_service import resolve_typed_damage_resistance, unknown_origin_fields
from services.combat_service import CombatService
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.dnd_rules import normalize_conditions, roll_saving_throw


svc = CombatService()
CONFUSION_DIRECTIONS: tuple[tuple[int, int, str], ...] = (
    (0, -1, "north"),
    (1, -1, "north_east"),
    (1, 0, "east"),
    (1, 1, "south_east"),
    (0, 1, "south"),
    (-1, 1, "south_west"),
    (-1, 0, "west"),
    (-1, -1, "north_west"),
)


def is_confused(actor: dict | object | None) -> bool:
    return "confused" in _actor_conditions(actor)


def apply_confusion_turn_start(
    combat,
    entity_id: str,
    actor: dict | object | None,
    *,
    session=None,
    d10_value: int | None = None,
    direction_index: int | None = None,
    rng: random.Random | None = None,
    defer_movement: bool = False,
) -> dict[str, Any] | None:
    """Roll and apply the start-of-turn Confusion table to a combat actor."""
    from services.combat_banishment_service import is_banished
    if is_banished(actor) or not is_confused(actor):
        return None

    rng = rng or random
    metadata = _confusion_metadata(actor)
    if d10_value is None:
        d10_value = metadata.get("next_roll") or metadata.get("roll")
    if direction_index is None:
        direction_index = metadata.get("direction_index")
    entity_id = str(entity_id)
    turn_state = get_turn_state(combat, entity_id)
    turn_token = _turn_token(combat, entity_id)
    existing = turn_state.get("confusion_turn")
    if isinstance(existing, dict) and existing.get("turn_token") == turn_token:
        return existing

    roll = _coerce_roll(d10_value, rng)
    outcome = _outcome_for_roll(roll)
    result: dict[str, Any] = {
        "type": "confusion_turn_start",
        "condition": "confused",
        "roll": roll,
        "outcome": outcome,
        "turn_token": turn_token,
        "reaction_blocked": True,
    }

    turn_state["reaction_blocked"] = True
    turn_state["reaction_blocked_reason"] = "confused"
    turn_state["confusion_turn"] = result

    if outcome == "random_move" and defer_movement:
        result["movement"] = {"direction_index": _direction_index(direction_index, rng)}
        turn_state["action_used"] = True
        turn_state["bonus_action_used"] = True
    elif outcome == "random_move":
        movement = _apply_random_movement(
            combat,
            entity_id,
            actor,
            turn_state,
            session=session,
            direction_index=direction_index,
            rng=rng,
        )
        result["movement"] = movement
        _spend_turn_control(turn_state)
    elif outcome == "no_action":
        result["action_blocked"] = True
        result["movement_blocked"] = True
        _spend_turn_control(turn_state)
    elif outcome == "random_melee_attack":
        result["action_blocked"] = True
        result["movement_blocked"] = True
        result["forced_action"] = "random_melee_attack"
        forced_target_id = metadata.get("target_id")
        if forced_target_id:
            result["forced_target_id"] = str(forced_target_id)
        target_index = metadata.get("target_index")
        if target_index is not None:
            result["target_index"] = target_index
        _spend_turn_control(turn_state)
    else:
        result["action_blocked"] = False
        result["movement_blocked"] = False

    turn_state["confusion_turn"] = result
    save_turn_state(combat, entity_id, turn_state)
    return result


async def resolve_confusion_random_melee_attack(
    db,
    *,
    session,
    combat,
    entity_id: str,
    actor: dict | object | None,
    enemies: list[dict[str, Any]],
    confusion_turn: dict[str, Any],
    rng: random.Random | None = None,
    combat_service: CombatService = svc,
    shield_parent: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Resolve the Confusion roll 7-8 random melee attack, if applicable."""
    if not confusion_turn or confusion_turn.get("outcome") != "random_melee_attack":
        return None
    if confusion_turn.get("attack"):
        return confusion_turn.get("attack")

    rng = rng or random
    entity_id = str(entity_id)
    candidates = await _reachable_target_candidates(db, session, combat, entity_id, actor, enemies)
    confusion_turn['adjacent_target_ids'] = [candidate['id'] for candidate in candidates]
    state = get_turn_state(combat, entity_id)
    state['confusion_turn'] = confusion_turn
    save_turn_state(combat, entity_id, state)
    if not candidates:
        attack_summary = {
            "type": "confusion_random_melee_attack",
            "applied": False,
            "reason": "no_adjacent_target",
            "actor_id": entity_id,
            "actor_name": _actor_name(actor, entity_id),
        }
        _store_confusion_attack(combat, entity_id, confusion_turn, attack_summary)
        return attack_summary

    target = _choose_confusion_target(candidates, confusion_turn, rng)
    metadata = _confusion_metadata(actor)
    actor_derived = _actor_derived(actor)
    target_derived = dict(target["derived"] or {})
    actor_name = _actor_name(actor, entity_id)
    target_name = target["name"]
    actor_derived.setdefault("name", actor_name)
    target_derived.setdefault("name", target_name)
    if target['cover_bonus']:
        target_derived['ac'] = target_derived.get('ac', 10) + target['cover_bonus']
    d20_roller = _fixed_d20_roller(metadata.get("attack_d20"))
    attack_kwargs = {
        "d20_roller": d20_roller,
    } if d20_roller else {}
    if target['enemy_action'] is not None:
        attack_kwargs['enemy_action'] = target['enemy_action']
    from services.combat_fear_service import fear_in_sight
    from services.combat_distracting_service import consume_distracting
    if await consume_distracting(db, session=session, combat=combat, target_id=target['id'], attacker_id=entity_id, enemies=enemies):
        attack_kwargs['advantage'] = True
    attack_result = combat_service.resolve_melee_attack(
        combat=combat,
        attacker_derived=actor_derived,
        attacker_entity=actor, target_id=target['id'],
        fear_visible=await fear_in_sight(db, actor, combat=combat, session=session),
        target_derived=target_derived,
        attacker_conditions=_actor_conditions(actor),
        target_conditions=target["conditions"],
        distance=target['distance'],
        is_ranged=False,
        **({'defer_damage': True} if shield_parent is not None else {}),
        **attack_kwargs,
    )
    if shield_parent is not None:
        from services.combat_attack_service import resolve_rolled_attack_damage
        from services.combat_confusion_shield_service import confusion_hit_frame, offer_confusion_absorb, offer_confusion_shield

        frame = confusion_hit_frame(combat, entity_id, target, actor_name, attack_result, shield_parent)
        if frame['attack_roll'].get('hit'):
            prompt = await offer_confusion_shield(db, session, combat, frame)
            if prompt:
                return {'reaction_prompt': prompt}
        attack_result = resolve_rolled_attack_damage(*frame['damage_profile'], frame['attack_roll'])
    roll = attack_result.attack_roll
    rolled_damage = roll_confusion_damage(actor, combat, attack_result)
    if shield_parent is not None:
        if rolled_damage:
            prompt = await offer_confusion_absorb(db, session, combat, frame, roll, rolled_damage)
            if prompt:
                return {'reaction_prompt': prompt}
        enemies = list((session.game_state or {}).get('enemies', []))
    return await settle_confusion_attack(db, session=session, combat=combat, entity_id=entity_id,
        actor=actor, actor_name=actor_name, target=target, enemies=enemies,
        confusion_turn=confusion_turn, attack_roll=roll, rolled_damage=rolled_damage)


def roll_confusion_damage(actor, combat, attack):
    # Save raw weapon and rider dice together once the hit is confirmed.
    if not attack.attack_roll.get('hit'):
        return None
    rolled = {'component': {'damage': attack.damage or 0, 'damage_type': attack.damage_type,
        'magical': attack.damage_magical}, 'roll': attack.damage_roll}

    from services.combat_absorb_elements_service import eligible_absorb_rider
    instance = eligible_absorb_rider(actor, combat)
    if not instance:
        return rolled

    from services.combat_damage_bonus_service import roll_extra_damage_dice
    from services.dnd_rules import roll_dice

    kind = instance['damage_type']
    dice = instance['damage_dice']
    is_crit = bool(attack.attack_roll.get('is_crit'))
    rider_rolls = []

    def capture(notation):
        result = roll_dice(notation)
        rider_rolls.append({**result, 'notation': notation, 'source': 'absorb_elements',
            'damage_type': kind, 'label': '吸收元素附加伤害'})
        return result

    rider = roll_extra_damage_dice(dice, is_crit=is_crit, roll_dice_func=capture)
    rolled['absorb'] = {'instance': instance,
        'component': {'damage': rider.total, 'damage_type': kind, 'magical': True}}
    rolled['roll'] = {**(attack.damage_roll or {}), 'hit_rider_rolls': rider_rolls,
        'absorb_elements': {'damage': rider.total, 'damage_type': kind, 'damage_dice': dice, 'is_crit': is_crit}}
    return rolled


def confusion_damage_components(rolled):
    components = [rolled['component']]
    if rolled.get('absorb'):
        components.append(rolled['absorb']['component'])
    return components


async def settle_confusion_attack(db, *, session, combat, entity_id, actor, actor_name,
        target, enemies, confusion_turn, attack_roll, rolled_damage):
    target_name = target['name']
    target_new_hp = target.get("hp_current")
    target_state = None
    concentration_log = None
    damage = 0
    origin_details = {}
    if attack_roll.get("hit"):
        from services.combat_incoming_attack_service import incoming_damage_source

        defender = await incoming_damage_source(db, session, target['id'])
        defended = resolve_typed_damage_resistance(defender, confusion_damage_components(rolled_damage))
        damage = defended['damage']
        origin_details = unknown_origin_fields(defended)
        if rolled_damage.get('absorb'):
            origin_details['damage_resolution_components'] = defended['components']
            if defender is not None:
                from services.combat_absorb_elements_service import consume_absorb_rider, consume_enemy_absorb_rider

                expected = rolled_damage['absorb']['instance']
                if isinstance(actor, dict):
                    live_attacker = await incoming_damage_source(db, session, entity_id)
                    if isinstance(live_attacker, dict):
                        consume_enemy_absorb_rider(session, combat, live_attacker, expected)
                elif actor is not None:
                    consume_absorb_rider(actor, expected)
        target_new_hp, concentration_log, target_state = await apply_attack_damage_to_target(
            db,
            session_id=str(session.id),
            enemies=enemies,
            target_id=target["id"],
            target_is_enemy=bool(target["is_enemy"]),
            damage=damage,
            session=session,
            is_critical=bool(attack_roll.get("is_crit")),
            attacker_id=entity_id,
            attacker_is_enemy=_actor_is_enemy(actor, enemies, entity_id),
            is_melee=True,
        )
        if target["is_enemy"]:
            state = session.game_state or {}
            state["enemies"] = enemies
            session.game_state = dict(state)
            _flag_modified(session, "game_state")

    attack_summary = {
        "type": "confusion_random_melee_attack",
        "applied": True,
        "actor_id": entity_id,
        "actor_name": actor_name,
        "target_id": target["id"],
        "target_name": target_name,
        "target_is_enemy": bool(target["is_enemy"]),
        "attack": attack_roll,
        "damage": damage,
        **origin_details,
        "damage_roll": rolled_damage['roll'] if attack_roll.get("hit") else None,
        "hit": bool(attack_roll.get("hit")),
        "target_new_hp": target_new_hp,
        "target_state": target_state,
        "concentration_check": concentration_log.dice_result if concentration_log else None,
    }
    if concentration_log:
        db.add(concentration_log)
    _store_confusion_attack(combat, entity_id, confusion_turn, attack_summary)
    return attack_summary


def resolve_confusion_end_of_turn_save(
    actor: dict | object | None,
    *,
    entity_id: str | None = None,
    actor_name: str | None = None,
    d20_value: int | None = None,
    spell_save_dc: int | None = None,
    save_ability: str | None = None,
    combat=None,
    spell_sources=None,
    defer_effects: bool = False,
    auto_use_indomitable: bool = False,
) -> dict[str, Any] | None:
    """Resolve Confusion's end-of-turn Wisdom save and clear the condition on success."""
    if not is_confused(actor):
        return None

    metadata = _confusion_metadata(actor)
    from services.condition_save_source_service import bind_condition_save, REFERENCE_KEY
    reference = bind_condition_save(actor, 'confused', metadata)
    if reference['kind'] == 'unresolved':
        return None
    d20_override = d20_value if d20_value is not None else metadata.get("end_save_d20")
    resolved_ability = str(save_ability or metadata.get("save_ability") or "wis").strip().lower()
    resolved_dc = _read_int(
        spell_save_dc
        if spell_save_dc is not None
        else metadata.get("save_dc", metadata.get("dc", 13)),
        13,
    )
    from services.eldritch_knight_service import consume_repeat_save_strike
    strike = consume_repeat_save_strike(spell_sources, metadata, combat, entity_id or _actor_id(actor))
    save_detail = roll_saving_throw(
        _saving_throw_actor(actor),
        resolved_ability or "wis",
        resolved_dc,
        d20_roller=_fixed_d20_roller(d20_override),
        **({'disadvantage': True} if strike else {}),
    )
    if strike:
        save_detail['eldritch_strike'] = True
    if auto_use_indomitable:
        from services.indomitable_service import can_reroll_save, reroll_failed_save
        if can_reroll_save(actor, save_detail):
            save_detail = reroll_failed_save(actor, save_detail)
    ended = bool(save_detail.get("success"))

    result = {
        "type": "confusion_end_save",
        "condition": "confused",
        REFERENCE_KEY: reference,
        "actor_id": str(entity_id) if entity_id is not None else _actor_id(actor),
        "actor_name": actor_name or _actor_name(actor, str(entity_id or "actor")),
        "save": save_detail,
        "ended": ended,
        "removed_conditions": ["confused"] if ended else [],
        "conditions": _actor_conditions(actor),
        "condition_durations": _condition_durations(actor),
        "target_state": {
            "target_id": str(entity_id) if entity_id is not None else _actor_id(actor),
            "target_name": actor_name or _actor_name(actor, str(entity_id or "actor")),
            "conditions": _actor_conditions(actor),
            "condition_durations": _condition_durations(actor),
            "save": save_detail,
        },
    }
    from services.combat_repeat_save_service import apply_end_save_result
    from copy import deepcopy
    return deepcopy(result) if defer_effects else apply_end_save_result(actor, result)


def build_confusion_turn_log(actor_name: str, result: dict[str, Any] | None) -> str:
    if not result:
        return ""
    roll = result.get("roll")
    outcome = result.get("outcome")
    if outcome == "random_move":
        movement = result.get("movement") or {}
        direction = movement.get("direction_label") or "random"
        steps = int(movement.get("steps") or 0)
        return f"{actor_name} is confused (d10={roll}) and moves {steps} cells {direction}."
    if outcome == "no_action":
        return f"{actor_name} is confused (d10={roll}) and cannot move or act this turn."
    if outcome == "random_melee_attack":
        if (result.get('attack') or {}).get('applied') is False:
            return f"{actor_name} is confused (d10={roll}) but has no legal creature within melee reach."
        return f"{actor_name} is confused (d10={roll}) and loses control to a random melee impulse."
    return f"{actor_name} is confused (d10={roll}) but can act normally this turn."


def build_confusion_attack_log(actor_name: str, result: dict[str, Any] | None) -> str:
    if not result:
        return ""
    if not result.get("applied"):
        return f"{actor_name}'s confused melee impulse has no legal target within reach."
    target_name = result.get("target_name") or "target"
    attack = result.get("attack") or {}
    if result.get("hit"):
        return f"{actor_name}'s confused melee impulse hits {target_name} for {result.get('damage', 0)} damage."
    return f"{actor_name}'s confused melee impulse misses {target_name} ({attack.get('attack_total')} vs AC {attack.get('target_ac')})."


def build_confusion_end_save_log(actor_name: str, result: dict[str, Any] | None) -> str:
    if not result:
        return ""
    if result.get('source_status') == 'unavailable':
        return f"{actor_name}'s original Confusion source is no longer identifiable; current effects are unchanged."
    save = result.get("save") or {}
    total = save.get("total")
    dc = save.get("dc")
    ability = str(save.get("ability") or "wis").upper()
    outcome = "succeeds" if result.get("ended") else "fails"
    suffix = "and is no longer confused" if result.get("ended") else "and remains confused"
    if result.get('ended') and 'confused' in result.get('conditions', []):
        suffix = "but remains confused from another source"
    return f"{actor_name} {outcome} the Confusion end-of-turn {ability} save ({total} vs DC {dc}) {suffix}."


def _actor_conditions(actor: dict | object | None) -> list[str]:
    if not actor:
        return []
    if isinstance(actor, dict):
        return normalize_conditions(actor.get("conditions") or [])
    return normalize_conditions(getattr(actor, "conditions", None) or [])


def _actor_id(actor: dict | object | None) -> str | None:
    if not actor:
        return None
    if isinstance(actor, dict):
        value = actor.get("id") or actor.get("character_id")
    else:
        value = getattr(actor, "id", None)
    return str(value) if value is not None else None


def _actor_derived(actor: dict | object | None) -> dict[str, Any]:
    if not actor:
        return {}
    if isinstance(actor, dict):
        return dict(actor.get("derived") or {})
    return dict(getattr(actor, "derived", None) or {})


def _actor_name(actor: dict | object | None, fallback: str) -> str:
    if isinstance(actor, dict):
        return str(actor.get("name") or fallback)
    return str(getattr(actor, "name", None) or fallback)


def _actor_is_enemy(actor: dict | object | None, enemies: list[dict[str, Any]], entity_id: str) -> bool:
    if isinstance(actor, dict):
        if actor.get("is_enemy") is True:
            return True
        return any(str(enemy.get("id")) == str(entity_id) for enemy in enemies)
    return False


def _condition_durations(actor: dict | object | None) -> dict[str, Any]:
    if not actor:
        return {}
    if isinstance(actor, dict):
        return dict(actor.get("condition_durations") or {})
    return dict(getattr(actor, "condition_durations", None) or {})


def _set_actor_conditions(actor: dict | object | None, conditions: list[str]) -> None:
    if not actor:
        return
    if isinstance(actor, dict):
        actor["conditions"] = conditions
        return
    actor.conditions = conditions
    _flag_modified(actor, "conditions")


def _set_condition_durations(actor: dict | object | None, durations: dict[str, Any]) -> None:
    if not actor:
        return
    if isinstance(actor, dict):
        actor["condition_durations"] = durations
        return
    actor.condition_durations = durations
    _flag_modified(actor, "condition_durations")


def _saving_throw_actor(actor: dict | object | None) -> dict[str, Any]:
    if isinstance(actor, dict):
        return dict(actor)
    return {
        **armor_roll_context(actor),
        "derived": dict(getattr(actor, "derived", None) or {}),
        "ability_scores": dict(getattr(actor, "ability_scores", None) or {}),
        "conditions": list(getattr(actor, "conditions", None) or []),
        "condition_durations": dict(getattr(actor, "condition_durations", None) or {}),
    }


def _remove_confused_condition(actor: dict | object | None) -> None:
    conditions = [condition for condition in _actor_conditions(actor) if condition != "confused"]
    durations = _condition_durations(actor)
    durations.pop("confused", None)
    for key in (
        "confusion_next_roll",
        "confusion_roll",
        "confusion_direction_index",
        "confusion_target_id",
        "confusion_target_index",
        "confusion_attack_d20",
        "confusion_save_dc",
        "confusion_save_ability",
        "confusion_end_save_d20",
    ):
        durations.pop(key, None)
    _set_actor_conditions(actor, conditions)
    _set_condition_durations(actor, durations)
    discard_condition_sources(actor, "confused")


def _confusion_metadata(actor: dict | object | None) -> dict[str, Any]:
    durations = _condition_durations(actor)
    metadata: dict[str, Any] = {}
    nested = durations.get("confused")
    if isinstance(nested, dict):
        metadata.update(nested)
    from services.combat_repeat_save_service import _has_bound_source_projection
    bound_source = _has_bound_source_projection(actor, 'confused', metadata)
    for source_key, target_key in (
        ("confusion_next_roll", "next_roll"),
        ("confusion_roll", "roll"),
        ("confusion_direction_index", "direction_index"),
        ("confusion_target_id", "target_id"),
        ("confusion_target_index", "target_index"),
        ("confusion_attack_d20", "attack_d20"),
        ("confusion_save_dc", "save_dc"),
        ("confusion_save_ability", "save_ability"),
        ("confusion_end_save_d20", "end_save_d20"),
    ):
        if bound_source and target_key in {'save_dc', 'save_ability'}:
            continue
        if source_key in durations:
            metadata[target_key] = durations[source_key]
    return metadata


def _fixed_d20_roller(value: Any):
    if value is None:
        return None
    try:
        d20 = min(20, max(1, int(value)))
    except (TypeError, ValueError):
        return None

    def roller(_dice: str) -> dict[str, Any]:
        return {"rolls": [d20], "total": d20}

    return roller


def _coerce_roll(d10_value: int | None, rng: random.Random) -> int:
    if d10_value is None:
        return rng.randint(1, 10)
    try:
        return min(10, max(1, int(d10_value)))
    except (TypeError, ValueError):
        return rng.randint(1, 10)


def _outcome_for_roll(roll: int) -> str:
    if roll == 1:
        return "random_move"
    if 2 <= roll <= 6:
        return "no_action"
    if 7 <= roll <= 8:
        return "random_melee_attack"
    return "act_normally"


def _turn_token(combat, entity_id: str) -> str:
    return f"{getattr(combat, 'round_number', 1) or 1}:{getattr(combat, 'current_turn_index', 0) or 0}:{entity_id}"


def _spend_turn_control(turn_state: dict[str, Any]) -> None:
    movement_max = _read_int(turn_state.get("movement_max"), 0)
    turn_state["action_used"] = True
    turn_state["bonus_action_used"] = True
    turn_state["movement_used"] = max(_read_int(turn_state.get("movement_used"), 0), movement_max)


def _apply_random_movement(
    combat,
    entity_id: str,
    actor,
    turn_state: dict[str, Any],
    *,
    session=None,
    direction_index: int | None,
    rng: random.Random,
) -> dict[str, Any]:
    positions = dict(getattr(combat, "entity_positions", None) or {})
    movement = _plan_random_movement(combat, entity_id, actor, positions, turn_state,
        direction_index=_direction_index(direction_index, rng))
    if movement["applied"]:
        old = combat.entity_positions
        positions[entity_id] = movement["to"]
        from services.mending_contact_events_service import forget_displaced_contacts
        forget_displaced_contacts(session, old, positions)
        combat.entity_positions = positions
        _flag_modified(combat, "entity_positions")
    return movement


def _plan_random_movement(combat, entity_id, actor, positions, state, *, direction_index, step_limit=None):
    from services.combat_reaction_movement_service import _terrain_error
    from services.dnd_rules import has_speed_zero_condition

    start = positions.get(entity_id)
    try:
        parsed = TouchPosition.model_validate(start).model_dump()
    except ValidationError:
        return {"applied": False, "reason": "missing_position", "steps": 0, "movement_cost": 0}

    origin = parsed if "z" in start else {"x": parsed["x"], "y": parsed["y"]}
    dx, dy, label = CONFUSION_DIRECTIONS[direction_index]
    remaining = max(0, _read_int(state.get("movement_max"), 0) - _read_int(state.get("movement_used"), 0))
    if has_speed_zero_condition(actor) or state.get("sentinel_stop_turn_token") == _turn_token(combat, entity_id):
        remaining = 0
    grid = getattr(combat, "grid_data", None) or {}
    occupied = {
        (_read_int(pos.get("x"), -1), _read_int(pos.get("y"), -1))
        for other_id, pos in positions.items()
        if str(other_id) != entity_id and isinstance(pos, dict)
    }
    destination = origin
    path, spent = [], 0
    while remaining and (step_limit is None or len(path) < step_limit):
        next_point = {**destination, "x": destination["x"] + dx, "y": destination["y"] + dy}
        if ((next_point["x"], next_point["y"]) in occupied
                or _terrain_error(grid, destination, next_point)):
            break
        cost = _confusion_step_cost(grid, actor, state, destination, next_point)
        if cost > remaining:
            break
        remaining -= cost
        spent += cost
        path.append(next_point)
        destination = next_point

    return {
        "applied": bool(path), "direction_index": direction_index, "direction_label": label,
        "from": origin, "to": destination, "steps": len(path), "path": path,
        "movement_cost": spent,
    }


def _confusion_step_cost(grid, actor, state, origin, destination):
    from services.combat_movement_cost_service import build_movement_cost_breakdown

    step = build_movement_cost_breakdown(grid, origin, destination,
        ignore_difficult_terrain=bool(state.get("mobile_ignores_difficult_terrain")))
    return step["movement_cost"] + int("prone" in _actor_conditions(actor))


def _direction_index(direction_index: int | None, rng: random.Random) -> int:
    if direction_index is None:
        return rng.randrange(len(CONFUSION_DIRECTIONS))
    try:
        return int(direction_index) % len(CONFUSION_DIRECTIONS)
    except (TypeError, ValueError):
        return rng.randrange(len(CONFUSION_DIRECTIONS))


async def _reachable_target_candidates(db, session, combat, entity_id, actor, enemies):
    from services.banishment_world_service import present_in_scene
    from services.combat_ammunition_service import character_melee_reach
    from services.combat_charmed_service import is_charmed_by_target
    from services.combat_core_spell_service import field, sight_blocked
    from services.combat_enemy_weapon_service import choose_enemy_action, enemy_action_reach
    from services.combat_tactical_service import get_cover_bonus
    from services.dnd_rules import get_life_state
    from services.session_access_service import assert_character_in_session

    positions = combat.entity_positions or {}
    grid = getattr(combat, 'grid_data', None) or {}
    try:
        origin = TouchPosition.model_validate(positions.get(entity_id)).model_dump()
    except ValidationError:
        return []
    if actor is None or not present_in_scene(actor, session):
        return []

    enemies_by_id = {str(enemy['id']): enemy for enemy in enemies if enemy.get('id')}
    actor_conditions, actor_durations = _actor_conditions(actor), _condition_durations(actor)
    character_reach = None if isinstance(actor, dict) else character_melee_reach(actor)
    candidates = []
    for other_id, position in positions.items():
        other_id = str(other_id)
        if other_id == entity_id or is_charmed_by_target(actor_conditions, actor_durations, other_id):
            continue
        try:
            destination = TouchPosition.model_validate(position).model_dump()
        except ValidationError:
            continue
        feet = max(chebyshev_distance(origin, destination) * 5, abs(origin['z'] - destination['z']))
        distance = ceil(feet / 5)
        enemy_action = None
        if character_reach is None:
            enemy_action = choose_enemy_action(actor, distance=distance, melee_only=True)
            reach = enemy_action_reach(enemy_action)
        else:
            reach = character_reach
        if feet > reach or sight_blocked(grid, origin, destination):
            continue

        target = enemies_by_id.get(other_id)
        is_enemy = target is not None
        if is_enemy:
            if int(target.get('hp_current') or 0) <= 0:
                continue
        else:
            target = await db.get(Character, other_id)
            if target is None or get_life_state(target) == 'dead':
                continue
            try:
                await assert_character_in_session(target, session, db)
            except HTTPException as exc:
                if exc.status_code != 403:
                    raise
                continue
        if not present_in_scene(target, session):
            continue
        candidates.append({
            'id': other_id, 'name': field(target, 'name') or other_id, 'is_enemy': is_enemy,
            'hp_current': field(target, 'hp_current'), 'derived': dict(field(target, 'derived') or {}),
            'conditions': _actor_conditions(target), 'distance': distance,
            'enemy_action': enemy_action, 'cover_bonus': get_cover_bonus(grid, origin, destination),
        })

    candidates.sort(key=lambda item: (item['name'], item['id']))
    return candidates


def _choose_confusion_target(
    candidates: list[dict[str, Any]],
    confusion_turn: dict[str, Any],
    rng: random.Random,
) -> dict[str, Any]:
    forced_target_id = str(confusion_turn.get("forced_target_id") or "")
    if forced_target_id:
        forced = next((candidate for candidate in candidates if candidate["id"] == forced_target_id), None)
        if forced:
            return forced
    try:
        raw_index = confusion_turn.get("target_index")
        if raw_index is None:
            return candidates[rng.randrange(len(candidates))]
        index = int(raw_index)
    except (TypeError, ValueError):
        index = rng.randrange(len(candidates))
    return candidates[index % len(candidates)]


def _store_confusion_attack(
    combat,
    entity_id: str,
    confusion_turn: dict[str, Any],
    attack_summary: dict[str, Any],
) -> None:
    turn_state = get_turn_state(combat, entity_id)
    stored = dict(turn_state.get("confusion_turn") or confusion_turn or {})
    stored["attack"] = attack_summary
    turn_state["confusion_turn"] = stored
    save_turn_state(combat, entity_id, turn_state)
    confusion_turn["attack"] = attack_summary


def _read_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _flag_modified(model: Any, key: str) -> None:
    try:
        flag_modified(model, key)
    except Exception:
        pass
