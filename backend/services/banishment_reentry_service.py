"""Transfer world Banishment back into a real encounter without recasting it.

The caller owns the campaign lock, encounter setup, transaction and receipt.
An original marker/source remains immutable even when the effect changes owner.
"""
from copy import deepcopy
from hashlib import sha256

from fastapi import HTTPException

from services.banishment_continuation_service import (
    LIVE, records, scope, same_scope, _world_actors, _save, _source,
)
from services.combat_banishment_service import (
    _ledger, _save_ledger, _owns_marker, _write, _participants,
)


def pending_here(session):
    current = scope(session)
    return {key: row for key, row in records(session)['casts'].items()
        if row['phase'] in LIVE and same_scope(row['scope'], current)}


async def reentry_participants(db, session, characters, enemies):
    """Add absent recipients to initiative only, with no occupied board cells.

    Re-entered NPCs use the saved individual, never a newly generated same-name
    or template actor. Sources elsewhere remain offboard and keep concentrating.
    """
    ledger = records(session)
    selected = pending_here(session)
    if not selected:
        return characters, enemies
    actors, _ = await _world_actors(db, session, ledger)
    characters, enemies = list(characters), list(enemies)
    seen = {str(c.id) for c in characters} | {str(e['id']) for e in enemies}
    for row in selected.values():
        source, cast_id = _source(row)
        for target_id, target in row['cast']['targets'].items():
            if target['status'] not in LIVE:
                continue
            actor = actors.get(target_id)
            if actor is None or not _owns_marker(actor, source, cast_id):
                raise HTTPException(409, '待返场者的原身份缺失，不能重建遭遇。')
            if target_id in seen:
                continue
            seen.add(target_id)
            if isinstance(actor, dict):
                enemies.append(actor)
            else:
                characters.append(actor)
    return characters, enemies


async def resume_world_banishments(db, session, combat, *, sites=None):
    """The newly saved battlefield takes sole timing/return ownership once."""
    ledger = records(session)
    current = scope(session)
    selected = {key: row for key, row in ledger['casts'].items()
        if row['phase'] in LIVE and same_scope(row['scope'], current)}
    if not selected:
        return []
    combat_ledger = _ledger(combat)
    actors, enemies = await _participants(db, session, combat)
    from services.banishment_reentry_occupancy_service import prepare_reentry_sites, canonical_positions, aliases, UNKNOWN
    if sites is None:
        sites = await prepare_reentry_sites(db, session,
            [actor for identity, actor in actors.items() if not isinstance(actor, dict) and identity in (combat.entity_positions or {})], enemies)
    from services.long_casting_clock_service import world_tick
    current_tick = world_tick(session)
    order = combat.turn_order or []
    if not order:
        raise HTTPException(409, '新遭遇缺少先攻，不能接管放逐计时。')
    anchor = str(order[0].get('character_id') or order[0].get('id') or '')
    positions = deepcopy(combat.entity_positions or {})
    moved = []
    for key, row in selected.items():
        source, original_cast_id = _source(row)
        cast_id = 'world:' + sha256(key.encode('utf-8')).hexdigest()
        if cast_id in combat_ledger['casts']:
            raise HTTPException(409, '新遭遇已有该放逐记录，不能重复接管。')
        if row['clock']['last_world_tick'] != current_tick:
            raise HTTPException(409, '进入新遭遇前需要结算实际世界时间。')
        cast = deepcopy(row['cast'])
        cast.pop('world_record_id', None)
        cast.update(source_combat_id=str(source.id), source_cast_id=original_cast_id,
            world_origin_record_id=key,
            start={'round': int(combat.round_number or 1) - (10 - row['clock']['remaining_rounds']),
                'anchor_id': anchor})
        for target_id, target in cast['targets'].items():
            if target['status'] not in LIVE:
                continue
            if target_id not in actors or not _owns_marker(actors[target_id], source, original_cast_id):
                raise HTTPException(409, '新遭遇缺少原放逐目标，不能丢弃待返场者。')
            positions.pop(target_id, None)
        combat_ledger['casts'][cast_id] = cast
        site = sites[key]
        if {(point['x'], point['y']) for point in positions.values()}.intersection(
                (point['x'], point['y']) for point in site['positions'].values()):
            raise HTTPException(409, UNKNOWN)
        row['arena'] = {**row['arena'], 'valid': True, 'grid_data': site['grid_data'],
            'positions': {**site['positions'], **canonical_positions(positions, aliases(session, ledger, enemies))},
            'outside': site['outside']}
        row.update(phase='combat_owned', combat_owner=str(combat.id), combat_cast_id=cast_id)
        moved.append(key)
    _write(combat, 'entity_positions', positions)
    _save_ledger(combat, combat_ledger)
    _write(session, 'game_state', {**(session.game_state or {}), 'enemies': enemies})
    _save(session, ledger)
    return moved


def sync_combat_owned_banishments(session, combat, combat_ledger, actors):
    """Retire or update the canonical record after a combat lifecycle command."""
    imported = {key: cast for key, cast in combat_ledger['casts'].items()
        if cast.get('world_origin_record_id') and not cast.get('world_record_id')}
    if not imported:
        return
    ledger = records(session)
    for cast_id, cast in imported.items():
        row = ledger['casts'].get(cast['world_origin_record_id'])
        if not row or row.get('combat_owner') != str(combat.id) or row.get('combat_cast_id') != cast_id:
            raise HTTPException(409, '放逐的战斗归属已改变，请恢复原命令。')
        row['cast'] = deepcopy(cast)
        row['phase'] = 'combat_owned' if any(t['status'] in LIVE for t in cast['targets'].values()) else 'finished'
        for actor_id in {cast['caster_id'], *cast['targets']}:
            actor = actors.get(actor_id)
            if isinstance(actor, dict) and actor_id in ledger['actors']:
                ledger['actors'][actor_id]['actor'] = deepcopy(actor)
    _save(session, ledger)
