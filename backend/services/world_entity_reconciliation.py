"""Reconcile narrative NPC references with authored IDs and combat results."""
from collections import Counter

from services.gameplay_domain import read_gameplay_state, write_gameplay_state


def enemy_life_state(enemy):
    if enemy.get("dead") is True:
        return "dead"
    if enemy.get("hp_current", 1) > 0:
        return "alive"
    # Existing enemy endpoints resolve HP <= 0 as lethal. The legacy default
    # dead=False alone is not evidence of a nonlethal outcome.
    return enemy.get("life_state") if enemy.get("life_state") in {"unconscious", "stable"} else "dead"


def canonicalize_npc_patch(session, patch, characters, module_content):
    known = {entity.id: entity.name for entity in read_gameplay_state(session).world.entities.values()
             if entity.kind == "npc"}
    for npc in module_content.get("npcs", []):
        if isinstance(npc, dict) and (npc.get("entity_id") or npc.get("id")) and npc.get("name"):
            known[str(npc.get("entity_id") or npc["id"])] = npc["name"]
    party_ids = {str(c.id) for c in characters}
    party_names = {c.name for c in characters}
    aliases = {}
    kept = []
    for entity in patch.entities:
        if entity.kind != "npc":
            kept.append(entity)
            continue
        if entity.id in party_ids:
            continue
        canonical = entity.id if entity.id in known else None
        matches = [key for key, name in known.items() if name == entity.name]
        if canonical is None and len(matches) == 1:
            canonical = matches[0]
        # Authored NPCs can legitimately share a name with a player.
        if canonical is None and entity.name in party_names:
            continue
        if canonical:
            aliases[entity.id] = canonical
            entity.id, entity.name = canonical, known[canonical]
        kept.append(entity)
    patch.entities = kept
    for fact in patch.facts:
        fact.subject_id = aliases.get(fact.subject_id, fact.subject_id)
    return patch


def sync_npc_combat_state(session, enemies=None):
    enemies = enemies if enemies is not None else (session.game_state or {}).get("enemies", [])
    enemies = [e for e in enemies or [] if isinstance(e, dict)]
    if not enemies:
        return
    state = read_gameplay_state(session)
    counts = Counter(e.get("name") for e in enemies)
    sources = Counter(e.get("source_monster_id") or e.get("entity_id") for e in enemies)
    changed = False
    for enemy in enemies:
        source = enemy.get("source_monster_id") or enemy.get("entity_id")
        if source and sources[source] > 1:
            continue  # A monster template shared by several combatants is not one NPC.
        entity = state.world.entities.get(source)
        if entity is None and not source and counts[enemy.get("name")] == 1:
            matches = [e for e in state.world.entities.values() if e.kind == "npc" and e.name == enemy.get("name")]
            entity = matches[0] if len(matches) == 1 else None
        if entity is None or entity.kind != "npc" or "hp_current" not in enemy:
            continue
        values = {**entity.state, "hp": enemy["hp_current"], "hp_current": enemy["hp_current"]}
        life = enemy_life_state(enemy)
        values.update(dead=life == "dead", life_state=life)
        if values != entity.state:
            entity.state = values
            changed = True
    if changed:
        write_gameplay_state(session, state)
