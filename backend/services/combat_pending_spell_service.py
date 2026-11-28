from typing import Any
import uuid

from services.combat_turn_state_service import get_turn_state, save_turn_state


def build_pending_spell(
    *,
    caster_id: str,
    spell_name: str,
    spell_level: int,
    target_ids: list[str],
    is_cantrip: bool,
    is_aoe: bool,
    aoe_center: dict[str, Any] | None = None,
    spell_type: str,
    action_cost: str = "action",
    attack_roll: dict[str, Any] | None = None,
    resource_source: str | None = None,
    resource_key: str | None = None,
) -> dict[str, Any]:
    pending = {
        "pending_spell_id": str(uuid.uuid4()),
        "caster_id": caster_id,
        "spell_name": spell_name,
        "spell_level": spell_level,
        "target_ids": target_ids,
        "is_cantrip": is_cantrip,
        "is_aoe": is_aoe,
        "spell_type": spell_type,
        "action_cost": action_cost,
    }
    from services.combat_spell_reference_service import execution_identity_fields
    pending.update(execution_identity_fields(spell_name))
    if aoe_center is not None:
        pending["aoe_center"] = aoe_center
    if attack_roll is not None:
        pending["attack_roll"] = attack_roll
        pending["hit"] = bool(attack_roll.get("hit"))
        pending["is_crit"] = bool(attack_roll.get("is_crit"))
    if resource_source:
        pending["resource_source"] = resource_source
    if resource_key:
        pending["resource_key"] = resource_key
    return pending


def find_pending_spell(turn_states: dict[str, Any], pending_spell_id: str):
    for entity_id, entity_turn_state in (turn_states or {}).items():
        pending_spell = entity_turn_state.get("pending_spell")
        if pending_spell and pending_spell.get("pending_spell_id") == pending_spell_id:
            return entity_id, pending_spell
    return None, None


def spell_proposal_id(pending):
    return (pending.get('_slow_spell_proposal') or {}).get('id') or pending.get('pending_spell_id')


def spell_proposal_turn_token(pending):
    return (pending.get('_slow_spell_proposal') or {}).get('turn_token') or pending.get('turn_token')


def store_pending_spell(combat, caster_id: str, turn_state: dict[str, Any], pending_spell: dict[str, Any]) -> dict[str, Any]:
    turn_state["pending_spell"] = pending_spell
    save_turn_state(combat, caster_id, turn_state)
    return turn_state


def complete_pending_spell(
    combat,
    caster_entity_id: str,
    *,
    is_cantrip: bool,
    action_cost: str = "action",
) -> dict[str, Any]:
    turn_state = get_turn_state(combat, caster_entity_id)
    turn_state.pop("pending_spell", None)
    if action_cost == "bonus":
        turn_state["bonus_action_used"] = True
        turn_state['bonus_spell_cast'] = True
    elif action_cost == "action":
        turn_state["action_used"] = True
        if not is_cantrip:
            turn_state['leveled_action_spell_cast'] = True
    save_turn_state(combat, caster_entity_id, turn_state)
    return turn_state
