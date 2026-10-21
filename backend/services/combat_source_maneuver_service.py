"""Maneuver effects whose lifetime belongs to their source's turn."""
from copy import deepcopy

from sqlalchemy.orm.attributes import flag_modified

GOADING = 'goading_attack'
INDEX = '_source_maneuvers'


def _get(entity, key, default=None):
    return entity.get(key, default) if isinstance(entity, dict) else getattr(entity, key, default)


def _write(entity, key, value):
    if isinstance(entity, dict):
        entity[key] = value
    else:
        setattr(entity, key, value)
        if hasattr(entity, '_sa_instance_state'):
            flag_modified(entity, key)


def apply_goading(target, *, source_id, combat):
    durations = deepcopy(_get(target, 'condition_durations', {}) or {})
    old = durations.get(GOADING) or {}
    sources = dict(old.get('sources', {})) if old.get('combat_id') == str(combat.id) else {}
    order = [identity for identity in old.get('source_order', []) if identity in sources and identity != str(source_id)]
    # Identical game effects do not compound. Keep each lifetime so the most
    # recent active instance applies and an older unexpired one can resume.
    sources.pop(str(source_id), None)
    active = str(combat.turn_order[combat.current_turn_index or 0]['character_id'])
    sources[str(source_id)] = {'turn_ends': 2 if str(source_id) == active else 1}
    durations[GOADING] = {'combat_id': str(combat.id), 'sources': sources, 'source_order': [*order, str(source_id)]}
    _write(target, 'condition_durations', durations)
    conditions = list(_get(target, 'conditions', []) or [])
    if 'goaded' not in conditions:
        _write(target, 'conditions', [*conditions, 'goaded'])
    from services.combat_turn_state_service import save_turn_state
    target_ids = list(((combat.turn_states or {}).get(INDEX) or {}).get('target_ids', []))
    identity = str(_get(target, 'id'))
    if identity not in target_ids:
        save_turn_state(combat, INDEX, {'target_ids': [*target_ids, identity]})


def goading_disadvantage(actor, target_id):
    if actor is None or target_id is None:
        return False
    mark = (_get(actor, 'condition_durations', {}) or {}).get(GOADING) or {}
    sources = [identity for identity in mark.get('source_order', []) if mark.get('sources', {}).get(identity, {}).get('turn_ends', 0) > 0]
    return bool(sources and str(target_id) != str(sources[-1]))


def tick_source_maneuvers(target, *, combat_id, source_id=None, clear=False):
    durations = deepcopy(_get(target, 'condition_durations', {}) or {})
    mark = durations.get(GOADING)
    if not mark or (combat_id is not None and mark.get('combat_id') != str(combat_id)):
        return False
    sources = {} if clear else dict(mark.get('sources', {}))
    if not clear:
        current = sources.get(str(source_id))
        if not current:
            return False
        remaining = int(current['turn_ends']) - 1
        if remaining > 0:
            sources[str(source_id)] = {**current, 'turn_ends': remaining}
        else:
            sources.pop(str(source_id))
    if sources:
        durations[GOADING] = {**mark, 'sources': sources, 'source_order': [identity for identity in mark.get('source_order', []) if identity in sources]}
    else:
        durations.pop(GOADING, None)
        _write(target, 'conditions', [c for c in (_get(target, 'conditions', []) or []) if c != 'goaded'])
    _write(target, 'condition_durations', durations)
    return True


async def expire_source_maneuvers(db, session, combat, *, source_id=None, clear=False):
    from models import Character
    from services.combat_turn_state_service import save_turn_state
    identities = ((getattr(combat, 'turn_states', None) or {}).get(INDEX) or {}).get('target_ids', [])
    if not identities:
        return
    enemies = list((session.game_state or {}).get('enemies', []))
    enemy_changed = False
    remaining = []
    for identity in identities:
        enemy = next((entry for entry in enemies if str(entry.get('id')) == str(identity)), None)
        target = enemy if enemy is not None else await db.get(Character, identity)
        if target is None:
            continue
        changed = tick_source_maneuvers(target, combat_id=str(combat.id),
            source_id=source_id, clear=clear)
        enemy_changed |= changed and enemy is not None
        if (_get(target, 'condition_durations', {}) or {}).get(GOADING):
            remaining.append(identity)
    if remaining:
        save_turn_state(combat, INDEX, {'target_ids': remaining})
    else:
        combat.turn_states = {key: value for key, value in (combat.turn_states or {}).items() if key != INDEX}
        flag_modified(combat, 'turn_states')
    if enemy_changed:
        session.game_state = {**session.game_state, 'enemies': enemies}
        flag_modified(session, 'game_state')


async def refresh_goading_snapshots(db, session, *snapshots):
    """Reconcile post-damage snapshots after turn/combat-end expiry."""
    from models import Character
    for snapshot in snapshots:
        if isinstance(snapshot, list):
            await refresh_goading_snapshots(db, session, *snapshot)
            continue
        if not isinstance(snapshot, dict):
            continue
        await refresh_goading_snapshots(db, session, snapshot.get('target_state'))
        if 'goaded' not in (snapshot.get('conditions') or []):
            continue
        identity = snapshot.get('target_id') or snapshot.get('id')
        if not identity:
            continue
        entity = next((e for e in (session.game_state or {}).get('enemies', []) if str(e.get('id')) == str(identity)), None)
        if entity is None:
            entity = await db.get(Character, identity)
        if entity is None:
            continue
        durations = dict(snapshot.get('condition_durations') or {})
        mark = (_get(entity, 'condition_durations', {}) or {}).get(GOADING)
        if mark:
            durations[GOADING] = deepcopy(mark)
        else:
            durations.pop(GOADING, None)
            snapshot['conditions'] = [c for c in snapshot['conditions'] if c != 'goaded']
        snapshot['condition_durations'] = durations
