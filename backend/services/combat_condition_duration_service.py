from typing import Any

from services.combat_concentration_effect_service import (
    _conditions, _durations, _set_conditions, _set_durations, expire_timed_condition_sources,
)


# The project's ruling for the encounter exit is pending.
SHIELD_POST_COMBAT_POLICY = None


def advance_magical_sleep_time(target, *, elapsed_rounds, period, shared_time):
    durations = _durations(target)
    sleep = durations.get('magical_sleep')
    remaining = durations.get('unconscious')
    if not isinstance(sleep, dict) or not sleep or type(remaining) is not int or 'unconscious' not in _conditions(target):
        return False
    if not shared_time:
        # Older saves without a named source used the creature's turn counter.
        # Their existing period bookmark still prevents a second decrement.
        return bool(sleep.get('spell_name'))

    from services.condition_period_service import previous_period, remember_period
    if period and previous_period(target, 'unconscious', remaining, []) == period:
        return True
    if remaining <= elapsed_rounds:
        from services.combat_core_spell_service import wake_magical_sleep
        wake_magical_sleep(target)
    else:
        durations['unconscious'] = remaining - elapsed_rounds
        _set_durations(target, durations)
        if period:
            remember_period(target, 'unconscious', durations['unconscious'], period)
    return True


def tick_character_conditions(char, *, elapsed_rounds: int = 1, turn_end: bool = True, period=None, shared_time=False) -> list[str]:
    """Decrease active character condition durations and remove expired conditions."""
    if elapsed_rounds <= 0:
        return []
    before = list(char.conditions or [])
    sleep_at_zero = bool((char.condition_durations or {}).get('magical_sleep')) and int(getattr(char, 'hp_current', 1)) <= 0
    from services.condition_source_clock_service import tick_source_clocks
    handled = tick_source_clocks(char, elapsed_rounds=elapsed_rounds, turn_end=turn_end, period=period, shared_time=shared_time)
    if 'unconscious' not in handled and advance_magical_sleep_time(char,
            elapsed_rounds=elapsed_rounds, period=period, shared_time=shared_time):
        handled.add('unconscious')
    if sleep_at_zero and 'unconscious' in before and 'unconscious' not in (char.conditions or []):
        char.conditions = [*(char.conditions or []), 'unconscious']
    if elapsed_rounds >= 2 or not turn_end:
        from services.combat_absorb_elements_service import advance_absorb_elements
        advance_absorb_elements(char, phase='clear')
        from services.combat_source_maneuver_service import tick_source_maneuvers
        tick_source_maneuvers(char, combat_id=None, clear=True)
    from services.wild_shape_service import tick_form
    tick_form(char, elapsed_rounds)
    durations = dict(char.condition_durations or {})
    for condition in handled:
        if condition not in durations:
            _cleanup_duration_metadata(durations, condition)
    from services.eldritch_knight_service import tick_eldritch_strikes
    tick_eldritch_strikes(durations, elapsed_rounds)
    conditions = list(char.conditions or [])
    removed = [condition for condition in before if condition not in conditions]

    active_conditions = set(conditions)
    for condition in list(durations.keys()):
        if condition in handled:
            continue
        if condition not in active_conditions:
            continue
        if condition == 'stoneskin' and isinstance(durations[condition], dict) and durations[condition].get('clock') == 'caster_turn':
            continue  # This projection is advanced once on its caster, not its target.
        # End-of-turn ticks must not expire effects whose boundary is turn start.
        # Larger elapsed-time ticks (travel/rest) still expire these normally.
        if turn_end and elapsed_rounds == 1 and _expires_at_turn_start(condition, durations[condition]):
            continue
        remaining = _decrement_duration_value(durations[condition], elapsed_rounds=elapsed_rounds)
        if remaining is None:
            continue
        if _duration_expired(remaining):
            keep_unconscious = condition == 'unconscious' and durations.get('magical_sleep') and int(getattr(char, 'hp_current', 1)) <= 0
            independent_source = expire_timed_condition_sources(char, condition)
            durations.pop(condition)
            _cleanup_duration_metadata(durations, condition)
            conditions = [current for current in conditions if current != condition or keep_unconscious or independent_source]
            if not keep_unconscious and not independent_source:
                removed.append(condition)
        else:
            durations[condition] = remaining
        if period:
            from services.condition_period_service import remember_period
            remember_period(char, condition, durations.get(condition), period)

    char.condition_durations = durations
    char.conditions = conditions
    return removed


def _expires_at_turn_start(condition: str, value: Any) -> bool:
    return condition == "shield_spell" or (isinstance(value, dict) and value.get("expires_on") == "turn_start")


def expire_turn_start_conditions(char, *, turn_token: str) -> list[str]:
    """Expire prior-turn effects, preserving one just cast in this same turn.

    Numeric Shield durations from old saves use the same boundary. Other legacy
    conditions retain their existing end-of-turn behavior.
    """
    durations = dict(char.condition_durations or {})
    conditions = list(char.conditions or [])
    removed = []
    expired = False
    for condition in conditions:
        value = durations.get(condition)
        if not _expires_at_turn_start(condition, value):
            continue
        if isinstance(value, dict) and value.get("applied_turn_token") == turn_token:
            continue
        expired = True
        durations.pop(condition, None)
        if not expire_timed_condition_sources(char, condition):
            removed.append(condition)
    if expired:
        char.conditions = [condition for condition in conditions if condition not in removed]
        char.condition_durations = durations
    return removed


def tick_enemy_conditions(enemy: dict[str, Any], *, period=None) -> list[str]:
    """Decrease active enemy condition durations and remove expired conditions."""
    before = list(enemy.get('conditions', []))
    sleep_at_zero = bool((enemy.get('condition_durations') or {}).get('magical_sleep')) and int(enemy.get('hp_current', 1)) <= 0
    from services.condition_source_clock_service import tick_source_clocks
    handled = tick_source_clocks(enemy, elapsed_rounds=1, turn_end=False, period=period)
    if 'unconscious' not in handled and advance_magical_sleep_time(enemy,
            elapsed_rounds=1, period=period, shared_time=False):
        handled.add('unconscious')
    if sleep_at_zero and 'unconscious' in before and 'unconscious' not in enemy.get('conditions', []):
        enemy['conditions'] = [*enemy.get('conditions', []), 'unconscious']
    durations = dict(enemy.get("condition_durations", {}))
    for condition in handled:
        if condition not in durations:
            _cleanup_duration_metadata(durations, condition)
    from services.eldritch_knight_service import tick_eldritch_strikes
    tick_eldritch_strikes(durations)
    conditions = list(enemy.get("conditions", []))
    removed = [condition for condition in before if condition not in conditions]

    active_conditions = set(conditions)
    for condition in list(durations.keys()):
        if condition in handled or condition == 'shield_spell':
            continue
        if condition not in active_conditions:
            continue
        if condition == 'stoneskin' and isinstance(durations[condition], dict) and durations[condition].get('clock') == 'caster_turn':
            continue  # This projection is advanced once on its caster, not its target.
        remaining = _decrement_duration_value(durations[condition])
        if remaining is None:
            continue
        if _duration_expired(remaining):
            keep_unconscious = condition == 'unconscious' and durations.get('magical_sleep') and int(enemy.get('hp_current', 1)) <= 0
            independent_source = expire_timed_condition_sources(enemy, condition)
            durations.pop(condition)
            _cleanup_duration_metadata(durations, condition)
            conditions = [current for current in conditions if current != condition or keep_unconscious or independent_source]
            if not keep_unconscious and not independent_source:
                removed.append(condition)
        else:
            durations[condition] = remaining
        if period:
            from services.condition_period_service import remember_period
            remember_period(enemy, condition, durations.get(condition), period)

    enemy["condition_durations"] = durations
    enemy["conditions"] = conditions
    return removed


def shield_handoff_deadline(target) -> int | None:
    duration = _durations(target).get('shield_spell')
    if isinstance(duration, dict) and 'shield_spell' in _conditions(target):
        deadline = duration.get('shield_world_expires_at_tick')
        if type(deadline) is int and deadline >= 0:
            return deadline
    return None


def handoff_combat_shield(target, *, expire: bool, current_tick: int) -> bool:
    """End Shield or retain its deadline across encounters."""
    condition = 'shield_spell'
    conditions = _conditions(target)
    if condition not in conditions:
        return False
    durations = _durations(target)
    deadline = shield_handoff_deadline(target)
    if expire or (deadline is not None and deadline <= current_tick):
        durations.pop(condition, None)
        if not expire_timed_condition_sources(target, condition):
            _set_conditions(target, [active for active in conditions if active != condition])
    else:
        current = durations.get(condition)
        saved = dict(current) if isinstance(current, dict) else {'rounds': 1, 'expires_on': 'turn_start'}
        saved.update(applied_turn_token=None,
            shield_world_expires_at_tick=current_tick + 1 if deadline is None else deadline)
        if saved == current:
            return False
        durations[condition] = saved
    _set_durations(target, durations)
    return True


def tick_enemy_world_shield(enemy: dict[str, Any], *, elapsed_rounds: int) -> None:
    """Age an enemy's turn-start Shield when real time passes in exploration."""
    conditions = list(enemy.get('conditions') or [])
    if 'shield_spell' not in conditions or elapsed_rounds <= 0:
        return
    durations = dict(enemy.get('condition_durations') or {})
    remaining = _decrement_duration_value(durations.get('shield_spell'), elapsed_rounds=elapsed_rounds)
    if remaining is None:
        return
    if _duration_expired(remaining):
        durations.pop('shield_spell')
        if not expire_timed_condition_sources(enemy, 'shield_spell'):
            enemy['conditions'] = [condition for condition in conditions if condition != 'shield_spell']
    else:
        durations['shield_spell'] = remaining
    enemy['condition_durations'] = durations


def _decrement_duration_value(value: Any, *, elapsed_rounds: int = 1) -> Any | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value - elapsed_rounds
    if isinstance(value, float):
        return value - elapsed_rounds
    if isinstance(value, dict):
        for key in ("duration", "duration_rounds", "durationRounds", "rounds", "turns"):
            if key not in value or isinstance(value.get(key), bool):
                continue
            try:
                updated = dict(value)
                updated[key] = int(value[key]) - elapsed_rounds
                return updated
            except (TypeError, ValueError):
                continue
    return None


def _duration_expired(value: Any) -> bool:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value <= 0
    if isinstance(value, dict):
        for key in ("duration", "duration_rounds", "durationRounds", "rounds", "turns"):
            if key not in value:
                continue
            try:
                return int(value[key]) <= 0
            except (TypeError, ValueError):
                return False
    return False


def _cleanup_duration_metadata(durations: dict[str, Any], condition: str) -> None:
    if condition == 'unconscious':
        durations.pop('magical_sleep', None)
    if condition != "confused":
        return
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
