"""Durable scene presence survives the combat which caused the absence."""
from copy import deepcopy

from sqlalchemy.orm.attributes import flag_modified

from services.combat_core_spell_service import field
from services.gameplay_domain import read_gameplay_state, write_gameplay_state

LEDGER = '_banishment_world'
AWAY = {'active', 'return_pending', 'departed'}
PRESENCE_FIELDS = ('present', 'departed', 'current_plane', 'banishment_status')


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


def sync_presence(session, combat, cast_id, target, record):
    """Stage world and character changes in the caller's original transaction."""
    from services.world_state_service import current_location_id
    from services.world_entity_reconciliation import npc_for_enemy
    from services.weapon_bond_service import plane_of
    key = f'{combat.id}:{cast_id}:{field(target, "id")}'
    saved = deepcopy((session.game_state or {}).get(LEDGER) or {})
    entry = saved.get(key)
    state = read_gameplay_state(session)
    npc = npc_for_enemy(state, target, (session.game_state or {}).get('enemies', [])) if isinstance(target, dict) else None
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
    status = record['status']
    entry.update(status=status, current_plane=plane_of(target, session))
    if status in AWAY:
        resources['current_location_id'] = None
    else:
        resources.pop('current_location_id', None)
        resources.update(entry['previous_character_location'])
        resources.pop('world_presence', None)
    _write(target, 'class_resources', resources)
    if npc:
        values = dict(npc.state)
        if status in AWAY:
            npc.location_id = None
            values.update(present=False, departed=status == 'departed', current_plane=entry['current_plane'], banishment_status=status)
        else:
            npc.location_id = entry['previous_world_location']
            for name in PRESENCE_FIELDS:
                values.pop(name, None)
            values.update(entry['previous_world_state'])
        npc.state = values
        write_gameplay_state(session, state)
    saved[key] = entry
    session.game_state = {**(session.game_state or {}), LEDGER: saved}
    if hasattr(session, '_sa_instance_state'):
        flag_modified(session, 'game_state')
    from services.state_revision_service import mark_session_revision_changed
    mark_session_revision_changed(session)


def archive_departed_marker(entity, combat, cast_id):
    resources = dict(field(entity, 'class_resources', {}) or {})
    marker = resources.get('banishment') or {}
    if marker.get('combat_id') != str(combat.id) or marker.get('cast_id') != cast_id or marker.get('status') != 'departed':
        return
    resources.pop('banishment')
    resources['world_presence'] = {'status': 'departed', 'reason': 'banishment'}
    _write(entity, 'class_resources', resources)
