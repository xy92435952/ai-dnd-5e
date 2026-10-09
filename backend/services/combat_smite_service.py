"""Identity and eligibility for the optional damage rider on a confirmed melee hit."""
from hashlib import sha256
from uuid import uuid4

from services.dnd_rules import _normalize_class

SLOT_KEYS = ("1st", "2nd", "3rd", "4th", "5th", "6th", "7th", "8th", "9th")


def smite_turn_token(combat):
    index = combat.current_turn_index or 0
    order = combat.turn_order or []
    actor = order[index].get("character_id", "") if index < len(order) else ""
    return f"{combat.round_number or 1}:{index}:{actor}"


def pending_smite_id(combat, actor_id, pending):
    if pending.get("pending_smite_id"):
        return pending["pending_smite_id"]
    # Old saves have a confirmed hit but no UUID. Project a stable identity without
    # writing on GET; only this existing hit can be adopted by a command.
    raw = f"{combat.id}:{actor_id}:{smite_turn_token(combat)}:{pending.get('target_id')}:{pending.get('source')}"
    return "legacy-" + sha256(raw.encode()).hexdigest()


def project_pending_smites(combat):
    states = {actor: dict(state or {}) for actor, state in (combat.turn_states or {}).items()}
    for actor, state in states.items():
        pending = state.get("pending_smite")
        if isinstance(pending, dict) and not pending.get("used"):
            state["pending_smite"] = {**pending,
                "pending_smite_id": pending_smite_id(combat, actor, pending),
                "combat_id": pending.get("combat_id", str(combat.id)),
                "turn_token": pending.get("turn_token", smite_turn_token(combat))}
    return states


def build_pending_smite(combat, **hit):
    return {**hit, "used": False, "pending_smite_id": str(uuid4()),
        "combat_id": str(combat.id), "turn_token": smite_turn_token(combat)}


def can_offer_smite(player, *, is_ranged, target, combat_over):
    return bool(not combat_over and not is_ranged and target
        and int(target.get("hp_current", 0) or 0) > 0
        and _normalize_class(player.char_class) == "Paladin" and player.level >= 2
        and any(int((player.spell_slots or {}).get(key, 0) or 0) > 0 for key in SLOT_KEYS))
