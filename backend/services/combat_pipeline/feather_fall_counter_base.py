"""Shared base primitives for Feather Fall counterspell parent adapters.

Eliminates duplicated window header validation, cancellation flag payloads, and
backup enemy-caster retry loops across the 10 *_feather_fall_counterspell_service
modules.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any, Awaitable, Callable


def party_feather_fall_header_matches(
    combat: Any,
    window: Any,
    *,
    parent_kind: str,
    check_turn_token: bool = False,
    turn_token_fn: Callable[[Any], Any] | None = None,
) -> bool:
    """Validate the common header invariants of a party-cast Feather Fall counterspell window."""
    if combat is None or window.engine != "defense":
        return False
    cast = window.cast_state or {}
    if cast.get("parent_kind") != parent_kind or window.combat_id != str(combat.id):
        return False
    if check_turn_token and turn_token_fn is not None and window.turn_token != turn_token_fn(combat):
        return False
    payload = (cast.get("origin") or {}).get("payload") or {}
    if payload.get("reaction_type") != "feather_fall" or payload.get("character_id") != window.caster_id:
        return False
    if not window.stack:
        return False
    root_spell = window.stack[0]
    payment = cast.get("payment") or {}
    return (
        root_spell.caster_id == window.caster_id
        and root_spell.side == "party"
        and root_spell.spell_name == "羽落术"
        and root_spell.spell_level == payment.get("slot_level_number")
    )


def cancelled_feather_fall_flags(
    *,
    include_movement: bool = True,
    include_save: bool = True,
    include_concentration: bool = True,
    closing_combat: bool = False,
    reaction_effect: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the standardized terminal flags when a Feather Fall counterspell window cancels."""
    flags: dict[str, Any] = {
        "reaction_prompt": None,
        "pending_damage": False,
        "pending_counterspell": False,
        "pending_defense": False,
        "cancelled": True,
    }
    if include_movement:
        flags["pending_movement"] = False
    if include_save:
        flags["pending_save"] = False
    if include_concentration:
        flags["pending_concentration"] = False
    if closing_combat:
        flags["combat_over"] = True
    if reaction_effect is not None:
        flags["reaction_effect"] = reaction_effect
    return flags


async def stage_enemy_fall_with_backup_casters(
    *,
    begin_window: Callable[[tuple[str, ...]], Awaitable[Any]],
    open_counter: Callable[[Any], Awaitable[tuple[dict[str, Any], Any]]],
    is_countered: Callable[[dict[str, Any]], bool],
    on_window_opened: Callable[[Any, tuple[str, ...]], None] | None = None,
    countered_casters: tuple[str, ...] = (),
) -> tuple[dict[str, Any] | None, Any]:
    """Run the standard hostile Feather Fall + backup-ally retry loop when countered."""
    previous_effect: dict[str, Any] | None = None
    seen = tuple(countered_casters)
    while True:
        window = await begin_window(seen)
        if window is None:
            return previous_effect, None
        if on_window_opened is not None:
            on_window_opened(window, seen)
        effect, prompt = await open_counter(window)
        if prompt or not is_countered(effect):
            return effect, prompt
        previous_effect = deepcopy(effect)
        seen = (*seen, window.caster_id)
