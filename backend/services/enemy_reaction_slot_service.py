"""Persist paid reaction spell slots for explicitly identified world NPCs."""
from services.combat_reaction_service import SLOT_LEVELS
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.stoneskin_presence_service import explicit_world_npc_id


LEGACY_SHIELD_SLOTS = '_shield_paid_slot_levels'


def record_enemy_reaction_slot(session, enemy, slot):
    state = read_gameplay_state(session)
    roster = (session.game_state or {}).get('enemies') or []
    if identity := explicit_world_npc_id(state, enemy, roster):
        state.adjudication.npc_spell_slots.setdefault(identity, {})[slot] = enemy['spell_slots'][slot]
        write_gameplay_state(session, state)


def restore_enemy_reaction_slots(session, enemies):
    """Carry tracked balances across roster replacements and migrate old Shield saves."""
    state = read_gameplay_state(session)
    tracked = state.adjudication.npc_spell_slots
    previous = (session.game_state or {}).get('enemies') or []
    updated = False
    for enemy in previous:
        legacy = enemy.get(LEGACY_SHIELD_SLOTS) or ()
        identity = explicit_world_npc_id(state, enemy, previous)
        if not identity or (identity not in tracked and not legacy):
            continue
        balances = tracked.get(identity, {})
        live = enemy.get('spell_slots') or {}
        saved = {**balances, **{slot: live[slot] for slot in SLOT_LEVELS
            if (slot in balances or slot in legacy) and type(live.get(slot)) is int and live[slot] >= 0}}
        if saved != balances:
            tracked[identity] = saved
            updated = True
    for enemy in enemies:
        identity = explicit_world_npc_id(state, enemy, enemies)
        slots = enemy.get('spell_slots') or {}
        if identity in tracked:
            enemy['spell_slots'] = {slot: min(remaining, tracked[identity][slot])
                if slot in tracked[identity] and type(remaining) is int else remaining
                for slot, remaining in slots.items()}
        enemy.pop(LEGACY_SHIELD_SLOTS, None)
    if updated:
        write_gameplay_state(session, state)
