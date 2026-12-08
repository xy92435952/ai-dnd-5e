from typing import Any

from models import CombatState, Session
from services.dnd_rules import get_effective_derived, get_effective_hp_max


def build_combat_parser_state(
    *,
    characters: list[Any],
    enemies: list[dict[str, Any]],
    grid_data=None,
) -> dict[str, list[dict[str, Any]]]:
    """Build the compact battlefield state consumed by the combat action parser."""
    from services.combat_banishment_service import is_banished
    from services.combat_prop_service import public_combat_props
    from services.world_entity_reconciliation import enemy_is_combatant
    return {
        "interactive_props": public_combat_props(grid_data),
        "characters": [
            {
                "id": character.id,
                "name": character.name,
                "hp_current": character.hp_current,
                "hp_max": get_effective_hp_max(character),
                "is_player": character.is_player,
            }
            for character in characters
            if character.hp_current > 0
        ],
        "enemies": [
            {
                "id": enemy["id"],
                "name": enemy.get("name", "?"),
                "hp_current": enemy.get("hp_current", 0),
                "hp_max": enemy.get("hp_max", 0),
            }
            for enemy in enemies
            if enemy_is_combatant(enemy) and not is_banished(enemy)
        ],
    }


def build_player_parser_data(*, player) -> dict[str, Any]:
    derived = get_effective_derived(player)
    return {
        "name": player.name,
        "hp_current": player.hp_current,
        "hp_max": derived.get("hp_max", player.hp_current),
        "ac": derived.get("ac", 10),
    }


def resolve_combat_end_state(
    *,
    session: Session,
    enemies: list[dict[str, Any]],
) -> tuple[bool, str | None]:
    from services.combat_damage_service import check_combat_over
    over, outcome = check_combat_over(enemies, 1)
    if over:
        session.combat_active = False
    return over, outcome


def build_combat_update(combat_state: CombatState) -> dict[str, Any]:
    return {
        "entity_positions": dict(combat_state.entity_positions or {}),
        "turn_states": dict(combat_state.turn_states or {}),
        "current_turn_index": combat_state.current_turn_index,
        "round_number": combat_state.round_number,
    }
