"""Hit Dice and elapsed condition time shared by rests and exploration."""
from services.combat_condition_duration_service import tick_character_conditions
from services.dnd_rules import (
    HIT_DICE, _normalize_class, apply_character_healing, can_receive_ordinary_healing,
    get_effective_hp_base, get_effective_hp_max, roll_dice,
)


def advance_character_time(character, minutes: int) -> list[str]:
    if minutes <= 0:
        return []
    # Existing condition duration values are remaining combat rounds (6 seconds).
    # No duration means permanent/until explicitly removed; time never cures it.
    return tick_character_conditions(character, elapsed_rounds=minutes * 10)


async def advance_character_time_in_session(db, session, character, minutes):
    removed = advance_character_time(character, minutes)
    from services.stoneskin_service import advance_stoneskin_clock
    changes = await advance_stoneskin_clock(db, session, character, elapsed_rounds=max(0, minutes) * 10)
    for change in changes:
        if change.get('target_id') == str(character.id):
            removed.extend(change.get('removed_conditions', []))
    return list(dict.fromkeys(removed))


def spend_hit_dice(character, count: int, *, roller=None) -> dict:
    roller = roller or roll_dice
    derived = character.derived or {}
    old_hp = character.hp_current
    hp_max = get_effective_hp_max(character, get_effective_hp_base(character, derived))
    available = character.level if character.hit_dice_remaining is None else character.hit_dice_remaining
    hit_die = derived.get("hit_die", HIT_DICE.get(_normalize_class(character.char_class), 8))
    con_mod = derived.get("ability_modifiers", {}).get("con", 0)
    blocked = not can_receive_ordinary_healing(character)
    rolls = []
    for _ in range(min(count, available)):
        if blocked or character.hp_current >= hp_max:
            break
        rolled = roller(f"1d{hit_die}")
        rolls.append(rolled["rolls"][0])
        apply_character_healing(character, max(0, rolled["total"] + con_mod))
    character.hit_dice_remaining = available - len(rolls)
    return {
        "character_id": character.id, "name": character.name,
        "hp_current": character.hp_current, "hp_max": hp_max, "hp_recovered": character.hp_current - old_hp,
        "hit_die_roll": rolls[-1] if rolls else None, "hit_die_rolls": rolls, "con_mod": con_mod,
        "hit_dice_remaining": character.hit_dice_remaining, "hit_dice_total": character.level,
        "hit_dice_spent": len(rolls), "ordinary_healing_blocked": blocked,
        "no_hit_dice": available <= 0, "no_healing_needed": old_hp >= hp_max,
    }
