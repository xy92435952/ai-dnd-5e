from services.dnd_rules import get_effective_derived
import re
from typing import Any

from models import Character
from services.combat_service import CombatService
from services.dnd_rules import _normalize_class, get_exhaustion_level, has_speed_zero_condition
from services.feat_effect_service import get_feat_list_effect_value

svc = CombatService()


async def calculate_entity_turn_limits(db, session, entity_id: str) -> tuple[int, int]:
    """计算实体的每回合攻击次数和移动格数。返回 (attacks_max, movement_max)。"""
    from services.combat_action_rules_service import is_slowed
    char = await db.get(Character, entity_id)
    if char:
        derived = get_effective_derived(char)
        normalized_class = _normalize_class(char.char_class)
        level = char.level or 1
        attacks_max = svc.get_attack_count(derived, level, normalized_class)
        return 1 if is_slowed(char) else attacks_max, entity_movement_squares(char)

    state = session.game_state or {}
    for enemy in state.get("enemies", []):
        if str(enemy.get("id")) == str(entity_id):
            attacks_max = _parse_attacks_max(enemy)
            return 1 if is_slowed(enemy) else attacks_max, entity_movement_squares(enemy)

    return 1, 6


def entity_speed(entity):
    from services.ray_of_frost_service import speed_reduction
    speed = _parse_speed(entity.get('speed', 30)) if isinstance(entity, dict) else _character_base_speed(entity)
    speed = max(0, speed - speed_reduction(entity))
    from services.dnd_rules import normalize_conditions
    conditions = entity.get('conditions') if isinstance(entity, dict) else getattr(entity, 'conditions', None)
    return speed // 2 if 'slowed' in normalize_conditions(conditions) else speed


def entity_movement_squares(entity):
    return _movement_squares_for_speed(entity_speed(entity),
        exhaustion_level=get_exhaustion_level(entity), speed_zero=has_speed_zero_condition(entity))


def reconcile_speed_budget(turn_state, movement):
    previous = int(turn_state.get('base_movement_max', movement))
    total = int(turn_state.get('movement_max', previous))
    # New turns record every speed allowance. Old saves retain their saved Dash
    # amount as an opaque allowance; do not invent how many past Dashes occurred.
    allowances = turn_state.get('speed_allowances')
    if type(allowances) is int and allowances >= 1:
        total += (movement - previous) * allowances
    else:
        total += movement - previous
    if not turn_state.get('sentinel_stop_turn_token'):
        turn_state['movement_max'] = max(0, total)
        turn_state['base_movement_max'] = movement
    return turn_state


async def refresh_form_turn_limits(db, session, combat, entity_id, turn_state):
    char = await db.get(Character, entity_id)
    if not char:
        return turn_state
    resources = char.class_resources or {}
    form = resources.get('wild_shape_active')
    from services.ray_of_frost_service import speed_reduction
    from services.dnd_rules import normalize_conditions
    slowed = 'slowed' in normalize_conditions(char.conditions)
    if not (form or turn_state.get('wild_shape_form') or speed_reduction(char)
            or turn_state.get('ray_frost_speed_reduction') or slowed or turn_state.get('slowed_movement')):
        return turn_state
    if slowed:
        turn_state['slowed_movement'] = True
    else:
        turn_state.pop('slowed_movement', None)
    attacks, movement = await calculate_entity_turn_limits(db, session, entity_id)
    # Preserve already-spent movement and any Dash allowance; never refund distance.
    reconcile_speed_budget(turn_state, movement)
    if speed_reduction(char):
        turn_state['ray_frost_speed_reduction'] = 10
    else:
        turn_state.pop('ray_frost_speed_reduction', None)
    turn_state['attacks_max'] = attacks
    turn_state['wild_shape_form'] = form
    return turn_state


def _character_base_speed(char: Character | Any) -> int:
    derived = get_effective_derived(char)
    speed = _parse_speed(derived.get("base_speed", 30))
    mobile_bonus = _parse_int(
        get_feat_list_effect_value(
            getattr(char, "feats", None) or [],
            "Mobile",
            "speed_bonus",
            0,
        ),
        0,
    )
    return speed + mobile_bonus * 5


def _parse_speed(raw_speed: Any) -> int:
    if isinstance(raw_speed, str):
        match = re.search(r"(\d+)", raw_speed)
        return int(match.group(1)) if match else 30
    return int(raw_speed if raw_speed is not None else 30)


def _parse_int(raw_value: Any, default: int = 0) -> int:
    try:
        return int(raw_value if raw_value is not None else default)
    except (TypeError, ValueError):
        return default


def _parse_attacks_max(enemy: dict[str, Any]) -> int:
    for key in ("attacks_max", "multiattack"):
        raw_value = enemy.get(key)
        if raw_value is None:
            continue
        try:
            return max(1, int(raw_value))
        except (TypeError, ValueError):
            continue
    return 1


def _movement_squares_for_speed(speed: int, *, exhaustion_level: int = 0, speed_zero: bool = False) -> int:
    if speed_zero:
        return 0
    if exhaustion_level >= 5:
        return 0
    if exhaustion_level >= 2:
        speed = speed // 2
    return max(0, speed // 5)
