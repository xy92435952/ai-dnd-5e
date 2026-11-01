"""Durable scene presence survives the combat which caused the absence."""
from copy import deepcopy

from sqlalchemy.orm.attributes import flag_modified

from services.combat_core_spell_service import field
from services.gameplay_domain import read_gameplay_state, write_gameplay_state

LEDGER = '_banishment_world'
AWAY = {'active', 'return_pending', 'departed'}
PRESENCE_FIELDS = ('present', 'departed', 'current_plane', 'banishment_status')
HEALTH_FIELDS = ('hp', 'hp_current', 'dead', 'life_state')


def presence_status(entity):
    resources = field(entity, 'class_resources', {}) or {}
    return (resources.get('banishment') or resources.get('world_presence') or {}).get('status')


def present_in_scene(entity, session=None):
    if presence_status(entity) in AWAY:
        return False
    if session is None:
        return True
    from services.weapon_bond_service import plane_of
    from services.world_state_service import current_location_id
    resources = field(entity, 'class_resources', {}) or {}
    location = current_location_id(session)
    return (plane_of(entity, session) == plane_of(None, session)
        and resources.get('current_location_id', location) == location)


def public_presence(entity, session=None):
    status = presence_status(entity)
    present = present_in_scene(entity, session)
    return {'status': status if status in AWAY else 'present' if present else 'elsewhere',
        'present': present, 'reason': 'banishment' if status in AWAY else None}


def _write(entity, key, value):
    if isinstance(entity, dict):
        entity[key] = value
    else:
        setattr(entity, key, value)
        if hasattr(entity, '_sa_instance_state'):
            flag_modified(entity, key)


def _save_ledger(session, saved):
    session.game_state = {**(session.game_state or {}), LEDGER: saved}
    if hasattr(session, '_sa_instance_state'):
        flag_modified(session, 'game_state')
    from services.state_revision_service import mark_session_revision_changed
    mark_session_revision_changed(session)


def _bind_discovered_npc(entry, npc):
    # A late description cannot move the original return point to its claimed
    # location: the combat's scene/plane were known when the creature left.
    entry['world_entity_id'] = npc.id
    entry['previous_world_location'] = entry['origin_location_id']
    entry['previous_world_state'] = {'present': True, 'current_plane': entry['origin_plane']}


def _apply_world_record(npc, entry):
    before = npc.model_dump()
    values = {**npc.state, **entry.get('world_health', {})}
    if entry['status'] in AWAY:
        npc.location_id = None
        values.update(present=False, departed=entry['status'] == 'departed',
            current_plane=entry['current_plane'], banishment_status=entry['status'])
    else:
        npc.location_id = entry['previous_world_location']
        for name in PRESENCE_FIELDS:
            values.pop(name, None)
        values.update(entry['previous_world_state'])
    npc.state = values
    if npc.statistics and 'hp_current' in entry.get('world_health', {}):
        npc.statistics.hp_current = entry['world_health']['hp_current']
    return npc.model_dump() != before


def reconcile_world_presence(session, state):
    """Apply saved departures to existing or newly discovered NPC identities.

    Never manufacture an NPC or associate a new ID by a shared name. A template
    candidate only binds once a world NPC with that exact ID actually exists.
    Later casts supersede earlier records, including a later completed return.
    """
    saved = deepcopy((session.game_state or {}).get(LEDGER) or {})
    latest = {}
    for entry in saved.values():
        identity = entry.get('world_entity_id') or entry.get('candidate_world_entity_id')
        if identity:
            latest[identity] = entry
    changed = False
    for identity, entry in latest.items():
        npc = state.world.entities.get(identity)
        if entry['status'] not in AWAY or not npc or npc.kind != 'npc':
            continue
        if not entry.get('world_entity_id'):
            _bind_discovered_npc(entry, npc)
            changed = True
        changed = _apply_world_record(npc, entry) or changed
    if changed:
        _save_ledger(session, saved)
    return changed


def sync_banished_enemy_health(session, enemies):
    """Keep paid combat damage authoritative while its target is away."""
    from services.world_entity_reconciliation import enemy_world_health
    saved = deepcopy((session.game_state or {}).get(LEDGER) or {})
    changed = False
    for enemy in enemies:
        marker = (enemy.get('class_resources') or {}).get('banishment') or {}
        key = f'{marker.get("combat_id")}:{marker.get("cast_id")}:{enemy.get("id")}'
        entry = saved.get(key)
        health = enemy_world_health(enemy)
        if entry and entry['status'] in AWAY and health and entry.get('world_health') != health:
            entry['world_health'] = health
            changed = True
    if changed:
        _save_ledger(session, saved)


def sync_presence(session, combat, cast_id, target, record, *, restore_origin=False):
    """Stage world and character changes in the caller's original transaction."""
    from services.world_state_service import current_location_id
    from services.world_entity_reconciliation import npc_for_enemy, unique_enemy_source_id, enemy_world_health
    from services.weapon_bond_service import plane_of
    key = f'{combat.id}:{cast_id}:{field(target, "id")}'
    saved = deepcopy((session.game_state or {}).get(LEDGER) or {})
    entry = saved.get(key)
    state = read_gameplay_state(session)
    enemies = (session.game_state or {}).get('enemies', [])
    npc = npc_for_enemy(state, target, enemies) if isinstance(target, dict) else None
    resources = dict(field(target, 'class_resources', {}) or {})
    if entry is None:
        entry = {'combat_id': str(combat.id), 'cast_id': cast_id, 'target_id': str(field(target, 'id')),
            'origin_location_id': current_location_id(session), 'origin_scene': getattr(session, 'current_scene', None),
            'origin_plane': record['origin_plane'], 'destination_plane': record['destination_plane'],
            'previous_character_location': {k: deepcopy(resources[k]) for k in ('current_location_id',) if k in resources},
            'world_entity_id': npc.id if npc else None,
            'previous_world_location': npc.location_id if npc else None,
            'previous_world_state': {k: deepcopy(npc.state[k]) for k in PRESENCE_FIELDS if npc and k in npc.state}}
    else:
        npc = state.world.entities.get(entry.get('world_entity_id'))
    entry.setdefault('candidate_world_entity_id', unique_enemy_source_id(target, enemies) if isinstance(target, dict) else None)
    if isinstance(target, dict) and 'hp_current' in target:
        entry['world_health'] = enemy_world_health(target)
    if npc is None and entry.get('candidate_world_entity_id'):
        candidate = state.world.entities.get(entry['candidate_world_entity_id'])
        if candidate and candidate.kind == 'npc':
            npc = candidate
            _bind_discovered_npc(entry, npc)
    status = record['status']
    entry.update(status=status, current_plane=plane_of(target, session))
    if status in AWAY:
        resources['current_location_id'] = None
    else:
        resources.pop('current_location_id', None)
        resources.update(entry['previous_character_location'])
        if (restore_origin and 'current_location_id' not in entry['previous_character_location']
                and current_location_id(session) != entry['origin_location_id']):
            resources['current_location_id'] = entry['origin_location_id']
        resources.pop('world_presence', None)
    _write(target, 'class_resources', resources)
    if npc:
        _apply_world_record(npc, entry)
        write_gameplay_state(session, state)
    saved[key] = entry
    _save_ledger(session, saved)


def archive_departed_marker(entity, combat, cast_id):
    resources = dict(field(entity, 'class_resources', {}) or {})
    marker = resources.get('banishment') or {}
    if marker.get('combat_id') != str(combat.id) or marker.get('cast_id') != cast_id or marker.get('status') != 'departed':
        return
    resources.pop('banishment')
    resources['world_presence'] = {'status': 'departed', 'reason': 'banishment'}
    _write(entity, 'class_resources', resources)
