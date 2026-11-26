"""2014 Banishment lifecycle behind the combat spell admission policy.

Callers must authorize/validate the cast and finish saves first. They own the lock, payment,
receipt, turn hooks, log publication and commit; reads never advance this clock.
"""
from copy import deepcopy
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from models import Character
from services.banishment_return_geometry_service import blocked_cell, occupancy_copy, occupancy_position
from services.combat_core_spell_service import field
from services.combat_grapple_rules_service import grapple_sources, with_grapple_sources
from services.combat_spell_cover_service import parse_grid_position
from services.weapon_bond_service import plane_of

LEDGER_KEY = '_banishment_lifecycle'
RESOURCE_KEY = 'banishment'
SOURCE_TYPE = 'banishment'
SPELL_NAMES = {'banishment', '驱逐术', '放逐术'}
AWAY_STATUSES = {'active', 'return_pending', 'departed'}


def has_banishment_concentration(caster):
    from services.spell_effect_identity_service import concentration_metadata, same_effect_spell
    metadata = concentration_metadata(caster)
    return same_effect_spell(metadata, {'spell_name': 'Banishment'}) or str(metadata['spell_name'] or '').casefold() in SPELL_NAMES


def _bind_concentration(caster):
    from services.concentration_identity_service import bind_concentration_check, CHECK_KEY
    binding = {}
    bind_concentration_check(caster, binding)
    return binding[CHECK_KEY]


def _adopt_cast_concentrations(casts, actors):
    """Pin legacy records on a command; do not infer unavailable old history."""
    changed = False
    for cast in casts.values():
        caster = actors.get(cast['caster_id'])
        if ('concentration_instance_id' not in cast and caster is not None
                and has_banishment_concentration(caster)
                and any(row['status'] == 'active' for row in cast['targets'].values())):
            cast['concentration_instance_id'] = _bind_concentration(caster)
            changed = True
    return changed


def _cast_concentration_intact(caster, cast):
    from services.concentration_identity_service import INSTANCE_KEY
    if caster is None or not has_banishment_concentration(caster):
        return False
    instance = (field(caster, 'class_resources', {}) or {}).get(INSTANCE_KEY) or {}
    return (instance.get('spell_name') == field(caster, 'concentration')
        and bool(cast.get('concentration_instance_id'))
        and instance.get('id') == cast['concentration_instance_id'])


def _write(entity, key, value):
    if isinstance(entity, dict):
        entity[key] = value
    else:
        setattr(entity, key, value)
        if hasattr(entity, '_sa_instance_state') and isinstance(value, (dict, list)):
            flag_modified(entity, key)


def _ledger(combat):
    raw = (combat.grid_data or {}).get(LEDGER_KEY)
    if raw is None:
        return {'version': 1, 'casts': {}}
    if not isinstance(raw, dict) or raw.get('version') != 1 or not isinstance(raw.get('casts'), dict):
        raise HTTPException(409, '放逐状态版本无效，不能丢弃返场信息。')
    for cast in raw['casts'].values():
        if 'concentration_instance_id' in cast and (
                not isinstance(cast['concentration_instance_id'], str) or not cast['concentration_instance_id'].strip()):
            raise HTTPException(409, '放逐专注来源无效，不能重新认领或丢弃返场信息。')
    return deepcopy(raw)


def _save_ledger(combat, ledger):
    _write(combat, 'grid_data', {**(combat.grid_data or {}), LEDGER_KEY: deepcopy(ledger)})


def _sync_enemies(session, enemies):
    _write(session, 'game_state', {**(session.game_state or {}), 'enemies': enemies})


async def _participants(db, session, combat):
    _assert_session(session, combat)
    enemies = list((session.game_state or {}).get('enemies') or [])
    from services.stoneskin_presence_service import retained_entities
    actors = {str(e['id']): e for e in [*retained_entities(session, enemies), *enemies] if e.get('id')}
    from services.character_roster import CharacterRoster
    for character in await CharacterRoster(db, session).party():
        actors[str(character.id)] = character
    for turn in combat.turn_order or []:
        entity_id = str(turn.get('character_id') or turn.get('id') or '')
        if entity_id and entity_id not in actors:
            character = await db.get(Character, entity_id)
            if character is not None and str(character.session_id) == str(session.id):
                actors[entity_id] = character
    return actors, enemies


def _assert_session(session, combat):
    if str(combat.session_id) != str(session.id):
        raise HTTPException(409, '放逐状态与当前战役不一致。')


def is_banished(entity):
    marker = (field(entity, 'class_resources', {}) or {}).get(RESOURCE_KEY) or {}
    world = (field(entity, 'class_resources', {}) or {}).get('world_presence') or {}
    return bool(marker.get('combat_id') and marker.get('cast_id') and marker.get('status') in AWAY_STATUSES
        or world.get('status') == 'departed' and world.get('reason') == 'banishment')


def permanently_banished(entity):
    marker = (field(entity, 'class_resources', {}) or {}).get(RESOURCE_KEY) or {}
    return is_banished(entity) and (marker.get('status') == 'departed'
        or ((field(entity, 'class_resources', {}) or {}).get('world_presence') or {}).get('status') == 'departed')


def _owns_marker(entity, combat, cast_id):
    marker = (field(entity, 'class_resources', {}) or {}).get(RESOURCE_KEY) or {}
    return marker.get('combat_id') == str(combat.id) and marker.get('cast_id') == cast_id


def _source_for_cast(combat, cast_id, cast):
    """Re-entered effects still own their original marker and condition source."""
    return (SimpleNamespace(id=cast.get('source_combat_id', str(combat.id))),
        cast.get('source_cast_id', cast_id))


def _clock(combat):
    order = combat.turn_order or []
    index = combat.current_turn_index or 0
    if not order or not 0 <= index < len(order) or not combat.id:
        raise HTTPException(409, '放逐需要有效的战斗回合。')
    return {'round': int(combat.round_number or 1),
        'anchor_id': str(order[index].get('character_id') or order[index].get('id') or '')}


def _due(combat, cast):
    clock = _clock(combat)
    expiry = cast['start']['round'] + 10
    if clock['round'] != expiry:
        return clock['round'] > expiry
    ids = [str(t.get('character_id') or t.get('id') or '') for t in combat.turn_order]
    anchor_index = ids.index(cast['start']['anchor_id']) if cast['start']['anchor_id'] in ids else 0
    return (combat.current_turn_index or 0) >= anchor_index


def _return_origin(value):
    try:
        point = parse_grid_position(value)
    except OverflowError:
        return None
    if point is None or not isinstance(value, dict) or 'z' not in value:
        return point
    point['z'] = value['z']
    return occupancy_copy(point) if occupancy_position(point) else None


def nearest_return_position(origin, positions, grid, *, width=20, height=12):
    """Find the closest available board column and retain the original height."""
    origin = _return_origin(origin)
    if origin is None:
        raise HTTPException(409, '缺少放逐前位置，不能猜测返场地点。')
    occupied = {(point['x'], point['y']) for value in positions.values()
        if (point := parse_grid_position(value)) is not None}
    candidates = []
    for y in range(height):
        for x in range(width):
            cell = (grid or {}).get(f'{x}_{y}')
            if (x, y) in occupied or blocked_cell(cell):
                continue
            candidates.append((max(abs(x - origin['x']), abs(y - origin['y'])), y, x))
    if not candidates:
        return None
    _, y, x = min(candidates)
    return {**origin, 'x': x, 'y': y}


def _release_physical_links(actors, departing):
    from services.dnd_rules import normalize_condition
    for entity_id, entity in actors.items():
        durations = field(entity, 'condition_durations', {}) or {}
        sources = grapple_sources(durations)
        kept = [] if entity_id in departing else [s for s in sources if s not in departing]
        departing_grappled = entity_id in departing and any(normalize_condition(c) == 'grappled'
            for c in field(entity, 'conditions', []) or [])
        if kept != sources or departing_grappled:
            _write(entity, 'condition_durations', with_grapple_sources(durations, kept))
            if not kept:
                _write(entity, 'conditions', [c for c in field(entity, 'conditions', []) or []
                    if normalize_condition(c) != 'grappled'])
        resources = dict(field(entity, 'class_resources', {}) or {})
        for key in ('assisted_by', 'rescue_target'):
            if entity_id in departing or str(resources.get(key) or '') in departing:
                resources.pop(key, None)
        _write(entity, 'class_resources', resources)


def _summary(cast_id, cast):
    # Does not expose home planes, private return coordinates or condition ownership.
    return {'cast_id': cast_id, 'caster_id': cast['caster_id'], 'spell_level': cast['spell_level'],
        'targets': [{'target_id': target_id, 'status': record['status'],
            'native_plane_assumed': record['native_plane_assumed']}
            for target_id, record in cast['targets'].items()]}


async def begin_banishment(db, *, session, combat, caster_id, target_ids, spell_level, cast_id):
    """Apply only FINAL failed saves. The public spell gate stays closed until joint acceptance."""
    _assert_session(session, combat)
    caster_id, target_ids = str(caster_id), [str(key) for key in target_ids]
    if not cast_id or not isinstance(cast_id, str) or type(spell_level) is not int or not 4 <= spell_level <= 9:
        raise HTTPException(400, '放逐需要持久施法编号及有效的实际环级。')
    if len(target_ids) != len(set(target_ids)) or len(target_ids) > spell_level - 3:
        raise HTTPException(400, '放逐目标必须各不相同，数量不能超过实际环级允许值。')
    signature = {'caster_id': caster_id, 'target_ids': target_ids, 'spell_level': spell_level}
    ledger = _ledger(combat)
    previous = ledger['casts'].get(cast_id)
    if previous:
        if previous['signature'] != signature:
            raise HTTPException(409, '同一放逐编号不能改变目标或环级。')
        return _summary(cast_id, previous)
    start = _clock(combat)
    actors, enemies = await _participants(db, session, combat)
    caster = actors.get(caster_id)
    if caster is None or not has_banishment_concentration(caster):
        raise HTTPException(409, '放逐效果需要已经建立的施法者专注。')
    if is_banished(caster) or caster_id not in (combat.entity_positions or {}):
        raise HTTPException(409, '放逐施法者必须仍在当前战场。')
    if any(c['caster_id'] == caster_id and any(r['status'] == 'active' for r in c['targets'].values())
            for c in ledger['casts'].values()):
        raise HTTPException(409, '请先结束该施法者上一次放逐的专注。')
    cast = {**signature, 'signature': signature, 'start': start, 'targets': {}}
    positions = deepcopy(combat.entity_positions or {})
    for target_id in target_ids:
        target = actors.get(target_id)
        origin = _return_origin(positions.get(target_id))
        if target is None or origin is None or is_banished(target):
            raise HTTPException(409, '放逐目标不在当前战场，不能覆盖其原位置。')
        current_plane = plane_of(target, session)
        if current_plane.casefold() != plane_of(caster, session).casefold():
            raise HTTPException(400, '放逐目标必须与施法者位于同一位面。')
        resources = field(target, 'class_resources', {}) or {}
        native_plane = str(resources.get('native_plane') or '').strip()
        is_native = not native_plane or native_plane.casefold() == current_plane.casefold()
        cast['targets'][target_id] = {'status': 'active', 'origin': origin,
            'native_to_current': is_native, 'native_plane_assumed': not bool(native_plane),
            'previous_plane_present': 'current_plane' in resources,
            'previous_plane': resources.get('current_plane'), 'origin_plane': current_plane,
            'destination_plane': f'banishment:{combat.id}:{cast_id}' if is_native else native_plane}
    # All input checks finish before the first effect is applied.
    cast['concentration_instance_id'] = _bind_concentration(caster)
    ledger['casts'][cast_id] = cast
    _save_ledger(combat, ledger)
    break_concentration = []
    from services.combat_concentration_effect_service import track_concentration_condition
    from services.combat_condition_immunity_service import is_condition_immune
    for target_id, record in cast['targets'].items():
        target = actors[target_id]
        if record['native_to_current'] and not is_condition_immune(target, 'incapacitated'):
            conditions = list(field(target, 'conditions', []) or [])
            durations = field(target, 'condition_durations', {}) or {}
            track_concentration_condition(target, 'incapacitated', caster_id=caster_id,
                spell_name=cast_id, source_type=SOURCE_TYPE, spell_level=spell_level,
                condition_preexisting='incapacitated' in conditions,
                had_previous_duration='incapacitated' in durations, previous_duration=durations.get('incapacitated'))
            if 'incapacitated' not in conditions:
                _write(target, 'conditions', [*conditions, 'incapacitated'])
            if field(target, 'concentration'):
                break_concentration.append((target_id, field(target, 'concentration')))
        resources = dict(field(target, 'class_resources', {}) or {})
        resources.update(current_plane=record['destination_plane'],
            banishment={'combat_id': str(combat.id), 'cast_id': cast_id, 'status': 'active'})
        _write(target, 'class_resources', resources)
        positions.pop(target_id)
        from services.banishment_world_service import sync_presence
        sync_presence(session, combat, cast_id, target, record)
    from services.mending_contact_events_service import forget_displaced_contacts
    forget_displaced_contacts(session, combat.entity_positions, positions)
    _write(combat, 'entity_positions', positions)
    _release_physical_links(actors, set(target_ids))
    _sync_enemies(session, enemies)
    from services.combat_concentration_effect_service import clear_concentration_effects_for_caster
    from services.concentration_identity_service import end_concentration_identity
    for target_id, previous_spell in break_concentration:
        end_concentration_identity(actors[target_id])
        await clear_concentration_effects_for_caster(db, session, target_id, spell_name=previous_spell,
            characters=[a for a in actors.values() if not isinstance(a, dict)], enemies=enemies)
        # A native caster's incapacitation can also return targets of their own Banishment.
        await end_banishments_for_caster(db, session=session, combat=combat,
            caster_id=target_id, reason='concentration_lost')
    _sync_enemies(session, enemies)
    return _summary(cast_id, _ledger(combat)['casts'][cast_id])


def _finish_target(target, record, *, session, combat, cast_id, cast, caster_id, positions, mature, actors):
    from services.combat_concentration_effect_service import clear_concentration_sources_from_target
    source, source_cast_id = _source_for_cast(combat, cast_id, cast)
    if not _owns_marker(target, source, source_cast_id):
        raise HTTPException(409, '放逐目标的离场来源不一致，请先恢复原状态。')
    if str(field(target, 'id')) in positions:
        raise HTTPException(409, '离场目标意外出现战场坐标，不能覆盖当前位置。')
    clear_concentration_sources_from_target(target, caster_id=caster_id,
        spell_name=source_cast_id, source_type=SOURCE_TYPE)
    resources = dict(field(target, 'class_resources', {}) or {})
    if not record['native_to_current'] and mature:
        record['status'] = 'departed'
        resources[RESOURCE_KEY] = {'combat_id': str(source.id), 'cast_id': source_cast_id, 'status': 'departed'}
        _write(target, 'class_resources', resources)
        from services.banishment_world_service import sync_presence
        sync_presence(session, source, source_cast_id, target, record)
        return
    from services.banishment_reentry_geometry_service import combat_return_frame
    frame = combat_return_frame(session, combat, cast)
    from services.banishment_reentry_occupancy_service import return_positions
    occupied = return_positions(session, combat, cast, actors, positions)
    point = nearest_return_position(record['origin'], occupied, frame['grid_data'],
        width=frame['width'], height=frame['height']) if occupied is not None else None
    if point is None:
        record['status'] = 'return_pending'
        resources[RESOURCE_KEY] = {'combat_id': str(source.id), 'cast_id': source_cast_id, 'status': 'return_pending'}
    else:
        record.update(status='returned', returned_position=point)
        positions[str(field(target, 'id'))] = point
        resources.pop(RESOURCE_KEY, None)
        if record['previous_plane_present']:
            resources['current_plane'] = record['previous_plane']
        else:
            resources.pop('current_plane', None)
    _write(target, 'class_resources', resources)
    from services.banishment_world_service import sync_presence
    sync_presence(session, source, source_cast_id, target, record)
    return record['status'] == 'returned'


async def end_banishments_for_caster(db, *, session, combat, caster_id, reason='concentration_lost',
        at_turn_start=False, cast_ids=None):
    """End that caster's active instances; never turn a late retry into a new cast."""
    _assert_session(session, combat)
    ledger = _ledger(combat)
    selected = {key: cast for key, cast in ledger['casts'].items()
        if not cast.get('world_record_id') and cast['caster_id'] == str(caster_id) and (cast_ids is None or key in cast_ids)
        and any(r['status'] == 'active' for r in cast['targets'].values())}
    if not selected:
        return []
    actors, enemies = await _participants(db, session, combat)
    # Check ownership first; the caller must roll back any raised error.
    for key, cast in selected.items():
        source, source_cast_id = _source_for_cast(combat, key, cast)
        for target_id, record in cast['targets'].items():
            if record['status'] == 'active' and (target_id not in actors or not _owns_marker(actors[target_id], source, source_cast_id)):
                raise HTTPException(409, '放逐目标已缺失，必须保留返场账本。')
    positions = deepcopy(combat.entity_positions or {})
    results = []
    returned = []
    caster = actors.get(str(caster_id))
    _adopt_cast_concentrations(selected, actors)
    end_current_concentration = False
    for cast_id, cast in selected.items():
        # A missing/lost caster cannot prove an uninterrupted minute retrospectively.
        concentration_intact = _cast_concentration_intact(caster, cast)
        end_current_concentration |= concentration_intact
        mature = concentration_intact and reason != 'concentration_lost' and _due(combat, cast)
        for target_id, record in cast['targets'].items():
            if record['status'] != 'active':
                continue
            record.update(ended_reason=reason, full_duration=mature)
            if _finish_target(actors[target_id], record, session=session, combat=combat, cast_id=cast_id, cast=cast,
                    caster_id=str(caster_id), positions=positions, mature=mature, actors=actors):
                returned.append((cast_id, target_id))
        results.append(_summary(cast_id, cast))
    if end_current_concentration:
        from services.concentration_identity_service import end_concentration_identity
        end_concentration_identity(caster)
    from services.mending_contact_events_service import forget_displaced_contacts
    forget_displaced_contacts(session, combat.entity_positions, positions)
    _write(combat, 'entity_positions', positions)
    from services.combat_banishment_return_event_service import capture_return_events
    capture_return_events(combat, session=session, ledger=ledger, actors=actors, returned=returned,
        at_turn_start=at_turn_start)
    _save_ledger(combat, ledger)
    _sync_enemies(session, enemies)
    from services.banishment_reentry_service import sync_combat_owned_banishments
    sync_combat_owned_banishments(session, combat, ledger, actors)
    return results


async def advance_banishments(db, *, session, combat, at_turn_start=True):
    """For a committed turn transition, not GET. Repeated calls are idempotent."""
    _assert_session(session, combat)
    ledger = _ledger(combat)
    if not ledger['casts']:
        return []
    actors, enemies = await _participants(db, session, combat)
    if _adopt_cast_concentrations(ledger['casts'], actors):
        _save_ledger(combat, ledger)
        _sync_enemies(session, enemies)
    ending = []
    for cast_id, cast in ledger['casts'].items():
        if cast.get('world_record_id'):
            continue
        if not any(r['status'] == 'active' for r in cast['targets'].values()):
            continue
        caster = actors.get(cast['caster_id'])
        if not _cast_concentration_intact(caster, cast):
            ending.append((cast_id, cast['caster_id'], 'concentration_lost'))
        elif _due(combat, cast):
            ending.append((cast_id, cast['caster_id'], 'duration'))
    results = []
    for cast_id, caster_id, reason in ending:
        results.extend(await end_banishments_for_caster(db, session=session, combat=combat,
            caster_id=caster_id, reason=reason, at_turn_start=at_turn_start, cast_ids={cast_id}))
    return results


async def retry_banishment_returns(db, *, session, combat, at_turn_start=False):
    """Retry a saved placement failure; its expired spell cannot become permanent."""
    _assert_session(session, combat)
    ledger = _ledger(combat)
    if not any(r['status'] == 'return_pending' for c in ledger['casts'].values() for r in c['targets'].values()):
        return []
    actors, enemies = await _participants(db, session, combat)
    positions = deepcopy(combat.entity_positions or {})
    results = []
    returned = []
    for cast_id, cast in ledger['casts'].items():
        if cast.get('world_record_id'):
            continue
        changed = False
        for target_id, record in cast['targets'].items():
            if record['status'] != 'return_pending':
                continue
            if target_id not in actors:
                raise HTTPException(409, '待返场目标已缺失，必须保留返场账本。')
            if _finish_target(actors[target_id], record, session=session, combat=combat, cast_id=cast_id, cast=cast,
                    caster_id=cast['caster_id'], positions=positions, mature=False, actors=actors):
                returned.append((cast_id, target_id))
                changed = True
        if changed:
            results.append(_summary(cast_id, cast))
    from services.mending_contact_events_service import forget_displaced_contacts
    forget_displaced_contacts(session, combat.entity_positions, positions)
    _write(combat, 'entity_positions', positions)
    from services.combat_banishment_return_event_service import capture_return_events
    capture_return_events(combat, session=session, ledger=ledger, actors=actors, returned=returned,
        at_turn_start=at_turn_start)
    _save_ledger(combat, ledger)
    _sync_enemies(session, enemies)
    from services.banishment_reentry_service import sync_combat_owned_banishments
    sync_combat_owned_banishments(session, combat, ledger, actors)
    return results


async def finish_combat_banishments(db, *, session, combat):
    """Settle effects already ended, without treating encounter exit as dispel.

    Live casts are handed to the world by leave_combat_clock. A pending combat
    placement/consequence still keeps its original battlefield and command.
    Call this BEFORE closing/deleting a combat, in the same transaction.
    """
    _assert_session(session, combat)
    ledger = _ledger(combat)
    if not ledger['casts']:
        return True
    await advance_banishments(db, session=session, combat=combat, at_turn_start=False)
    await retry_banishment_returns(db, session=session, combat=combat)
    ledger = _ledger(combat)
    finished = not any(r['status'] == 'return_pending'
        for c in ledger['casts'].values() if not c.get('world_record_id') for r in c['targets'].values())
    if finished:
        from services.banishment_world_service import archive_departed_marker, sync_presence
        actors, enemies = await _participants(db, session, combat)
        for cast_id, cast in ledger['casts'].items():
            if cast.get('world_record_id'):
                continue
            source, source_cast_id = _source_for_cast(combat, cast_id, cast)
            for target_id, record in cast['targets'].items():
                if record['status'] == 'departed' and target_id in actors:
                    if _owns_marker(actors[target_id], source, source_cast_id):
                        # Upgrade an older combat's completed departure before
                        # removing the only marker that still identifies it.
                        sync_presence(session, source, source_cast_id, actors[target_id], record)
                    archive_departed_marker(actors[target_id], source, source_cast_id)
        from services.banishment_reentry_service import sync_combat_owned_banishments
        sync_combat_owned_banishments(session, combat, ledger, actors)
        _sync_enemies(session, enemies)
    return finished
