"""Reconcile narrative NPC references with authored IDs and combat results."""
from sqlalchemy.orm.attributes import flag_modified

from services.gameplay_domain import read_gameplay_state, write_gameplay_state


def enemy_life_state(enemy):
    if enemy.get("dead") is True:
        return "dead"
    if enemy.get("surrendered") is True or enemy.get("life_state") == "surrendered":
        return "surrendered"
    if (enemy.get("hp_current", 1) or 0) > 0:
        return "alive"
    # Existing enemy endpoints resolve HP <= 0 as lethal. The legacy default
    # dead=False alone is not evidence of a nonlethal outcome.
    return enemy.get("life_state") if enemy.get("life_state") in {"unconscious", "stable"} else "dead"


def enemy_is_combatant(enemy):
    return (enemy.get('hp_current', 0) or 0) > 0 and enemy_life_state(enemy) == 'alive'


def record_subdued_encounter(session, combat, enemies):
    """Preserve surviving opponents and their outcome when the encounter closes."""
    from schemas.gameplay import WorldEntity

    if combat is None:
        return
    raw = session.game_state or {}
    if (raw.get('last_encounter_result') or {}).get('combat_id') == str(combat.id):
        return
    captives = [enemy for enemy in enemies if enemy_life_state(enemy) == 'unconscious']
    surrendered = [enemy for enemy in enemies if enemy_life_state(enemy) == 'surrendered']
    if not (captives or surrendered):
        return
    gameplay = read_gameplay_state(session)
    location_id = (raw.get('location_graph') or {}).get('current_location_id')
    for enemy in [*captives, *surrendered]:
        npc = npc_for_enemy(gameplay, enemy, enemies)
        if npc is None:
            identity = unique_enemy_source_id(enemy, enemies) or str(enemy['id'])
            if identity in gameplay.world.entities:
                continue
            gameplay.world.entities[identity] = WorldEntity(id=identity, kind='npc',
                name=str(enemy.get('name') or '敌人')[:100], location_id=location_id,
                state=enemy_world_health(enemy))
        else:
            npc.state = {**npc.state, **enemy_world_health(enemy)}
    write_gameplay_state(session, gameplay)
    captive_names = [str(enemy.get('name') or '敌人') for enemy in captives]
    surrendered_names = [str(enemy.get('name') or '敌人') for enemy in surrendered]
    summary = '。'.join(text for names, text in (
        (captive_names, '俘虏：' + '、'.join(captive_names)),
        (surrendered_names, '投降停火：' + '、'.join(surrendered_names)),
    ) if names) + '。'
    result = {
        'combat_id': str(combat.id), 'title': '遭遇结束', 'status': 'succeeded', 'outcome': 'victory',
        'reason': 'mixed_subdue' if captives and surrendered else 'parley' if surrendered else 'non_lethal_capture',
        'summary': summary, 'captive_names': captive_names, 'surrendered_names': surrendered_names,
    }
    session.game_state = {**(session.game_state or {}), 'last_encounter_result': result,
        'previous_encounter': {**result, 'enemies': [
            {'id': enemy['id'], 'name': enemy.get('name'), **enemy_world_health(enemy)} for enemy in enemies
        ]}}
    flag_modified(session, 'game_state')


def enemy_world_health(enemy):
    if 'hp_current' not in enemy:
        return {}
    life = enemy_life_state(enemy)
    return {'hp': enemy['hp_current'], 'hp_current': enemy['hp_current'],
        'dead': life == 'dead', 'life_state': life}


def unique_enemy_source_id(enemy, enemies):
    source = enemy.get('source_monster_id') or enemy.get('entity_id')
    if source and sum((e.get('source_monster_id') or e.get('entity_id')) == source for e in enemies) == 1:
        return str(source)
    return None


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


def npc_for_enemy(state, enemy, enemies):
    source = enemy.get('source_monster_id') or enemy.get('entity_id')
    if source:
        if not unique_enemy_source_id(enemy, enemies):
            return None
        entity = state.world.entities.get(source)
        return entity if entity and entity.kind == 'npc' else None
    if sum(e.get('name') == enemy.get('name') for e in enemies) != 1:
        return None
    matches = [e for e in state.world.entities.values() if e.kind == 'npc' and e.name == enemy.get('name')]
    return matches[0] if len(matches) == 1 else None


def sync_npc_combat_state(session, enemies=None):
    enemies = enemies if enemies is not None else (session.game_state or {}).get("enemies", [])
    enemies = [e for e in enemies or [] if isinstance(e, dict)]
    if not enemies:
        return
    from services.banishment_world_service import sync_banished_enemy_health, reconcile_world_presence
    sync_banished_enemy_health(session, enemies)
    state = read_gameplay_state(session)
    changed = False
    for enemy in enemies:
        entity = npc_for_enemy(state, enemy, enemies)
        if entity is None or entity.kind != "npc" or "hp_current" not in enemy:
            continue
        values = {**entity.state, **enemy_world_health(enemy)}
        if values != entity.state:
            entity.state = values
            changed = True
    presence_changed = reconcile_world_presence(session, state)
    if changed or presence_changed:
        write_gameplay_state(session, state)
