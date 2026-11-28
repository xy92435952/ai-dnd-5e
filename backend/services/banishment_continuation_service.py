"""World-owned Banishment records, independent of a deleted CombatState.

The caller owns permission, the campaign lock, elapsed world time and commit.
Handoff is explicit: keeping a private snapshot is not permission to delete an
unfinished return consequence or to invent a new encounter/placement.
"""
from copy import deepcopy
import json
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from services.combat_core_spell_service import field
from services.combat_banishment_service import (
    LEDGER_KEY, SOURCE_TYPE, _ledger as combat_ledger, _save_ledger as save_combat_ledger,
    _participants, _owns_marker, _adopt_cast_concentrations, _cast_concentration_intact,
    _write, _summary, nearest_return_position, _source_for_cast,
)

LEDGER = '_banishment_continuations'
LIVE = {'active', 'return_pending'}


def records(session):
    raw = (session.game_state or {}).get(LEDGER)
    if raw is None:
        return {'version': 1, 'casts': {}, 'actors': {}}
    if (not isinstance(raw, dict) or raw.get('version') != 1
            or not isinstance(raw.get('casts'), dict) or not isinstance(raw.get('actors'), dict)):
        raise HTTPException(409, '世界放逐记录版本无效，请保留原存档以恢复返场。')
    for row in raw['casts'].values():
        clock = row.get('clock') or {}
        if (type(clock.get('remaining_rounds')) is not int or not 0 <= clock['remaining_rounds'] <= 10
                or type(clock.get('last_world_tick')) is not int or clock['last_world_tick'] < 0
                or row.get('phase') not in {'active', 'return_pending', 'return_consequences', 'combat_owned', 'finished'}):
            raise HTTPException(409, '世界放逐时钟无效，不能重算持续时间。')
        if row['phase'] == 'combat_owned' and any(not isinstance(row.get(key), str) or not row[key].strip()
                for key in ('combat_owner', 'combat_cast_id')):
            raise HTTPException(409, '放逐的新遭遇归属无效，请保留原记录恢复。')
    return deepcopy(raw)


def _save(session, ledger):
    if (session.game_state or {}).get(LEDGER) == ledger:
        return
    session.game_state = {**(session.game_state or {}), LEDGER: deepcopy(ledger)}
    if hasattr(session, '_sa_instance_state'):
        flag_modified(session, 'game_state')
    from services.state_revision_service import mark_session_revision_changed
    mark_session_revision_changed(session)


def scope(session):
    from services.world_state_service import current_location_id
    from services.weapon_bond_service import plane_of
    return {'scene': getattr(session, 'current_scene', None),
        'location_id': current_location_id(session), 'plane': plane_of(None, session)}


def same_scope(left, right):
    """Stable location IDs survive display corrections; legacy scopes stay exact."""
    if not isinstance(left, dict) or not isinstance(right, dict) or left.get('plane') != right.get('plane'):
        return False
    if all(isinstance(value.get('location_id'), str) and value['location_id'].strip() for value in (left, right)):
        return left['location_id'] == right['location_id']
    return left == right


def _source(row):
    return SimpleNamespace(id=row['combat_id']), row['cast_id']


async def handoff_banishments(db, session, combat, *, final_round_elapsed):
    """Transfer once after the actual final clock interval, before deletion.

    The final partial-round policy is the same as leave_combat_clock. This
    function does not advance time or close concentration itself. The original
    combat keeps an ownership pointer for late internal idempotent lookups.
    """
    if type(final_round_elapsed) is not int or final_round_elapsed not in (0, 1):
        raise ValueError('final_round_elapsed must be the actual zero/one interval')
    from services.combat_banishment_return_hazard_service import has_unfinished_returns
    if has_unfinished_returns(combat):
        raise HTTPException(409, '请先完成原战斗的返场后果，再移交放逐状态。')
    original = combat_ledger(combat)
    selected = {key: cast for key, cast in original['casts'].items()
        if not cast.get('world_record_id') and any(r['status'] in LIVE for r in cast['targets'].values())}
    if not selected:
        return []
    ledger = records(session)
    actors, enemies = await _participants(db, session, combat)
    _adopt_cast_concentrations(selected, actors)
    from services.long_casting_clock_service import world_tick
    from services.banishment_world_service import sync_presence, LEDGER as PRESENCE_LEDGER
    from services.stoneskin_presence_service import explicit_world_npc_id
    from services.gameplay_domain import read_gameplay_state
    world = read_gameplay_state(session)
    moved = []
    captured = set()
    for cast_id, cast in selected.items():
        source, source_cast_id = _source_for_cast(combat, cast_id, cast)
        key = cast.get('world_origin_record_id') or json.dumps([str(source.id), source_cast_id], separators=(',', ':'))
        previous = ledger['casts'].get(key)
        if previous and (previous['phase'] != 'combat_owned' or previous.get('combat_owner') != str(combat.id)):
            raise HTTPException(409, '放逐记录已有世界所有者，不能重复移交或重置时钟。')
        for target_id, target in cast['targets'].items():
            if target['status'] in LIVE:
                if target_id not in actors or not _owns_marker(actors[target_id], source, source_cast_id):
                    raise HTTPException(409, '放逐目标的原身份缺失，不能删除战斗。')
                sync_presence(session, source, source_cast_id, actors[target_id], target)
        origin = next(((session.game_state or {}).get(PRESENCE_LEDGER, {}).get(
            f'{source.id}:{source_cast_id}:{target_id}') for target_id in cast['targets']), None)
        if origin is None:
            raise HTTPException(409, '放逐原地点缺失，不能猜测世界返场位置。')
        order = [str(turn.get('character_id') or turn.get('id') or '') for turn in combat.turn_order or []]
        anchor = order.index(cast['start']['anchor_id']) if cast['start']['anchor_id'] in order else 0
        rounds = int(combat.round_number or 1) - cast['start']['round']
        # Ready releases anchor to the trigger turn, which may follow the first
        # initiative slot. A round wrap alone does not complete that interval.
        completed = max(0, rounds - int((combat.current_turn_index or 0) < anchor))
        elapsed = completed + final_round_elapsed
        remaining = max(0, cast.get('duration_rounds', 10) - elapsed)
        targets_live = any(target['status'] == 'active' for target in cast['targets'].values())
        saved_cast = deepcopy(cast)
        saved_cast.pop('world_origin_record_id', None)
        from services.banishment_reentry_geometry_service import handoff_arena
        ledger['casts'][key] = {
            'combat_id': str(source.id), 'cast_id': source_cast_id, 'cast': saved_cast,
            'phase': 'active' if targets_live else 'return_pending',
            'scope': {'scene': origin['origin_scene'], 'location_id': origin['origin_location_id'],
                'plane': origin['origin_plane']},
            'clock': {'last_world_tick': world_tick(session), 'remaining_rounds': remaining},
            'arena': handoff_arena(combat, previous, session=session, actors=actors, key=key)}
        for actor_id in {cast['caster_id'], *cast['targets']}:
            actor = actors.get(actor_id)
            if isinstance(actor, dict):
                captured.add(actor_id)
                ledger['actors'][actor_id] = {'actor': deepcopy(actor),
                    'world_entity_id': explicit_world_npc_id(world, actor, enemies)}
        cast['world_record_id'] = key
        moved.append(key)
    save_combat_ledger(combat, original)
    _save(session, ledger)
    from services.stoneskin_presence_service import save_retained, LEDGER as ACTORS_LEDGER
    retained = deepcopy((session.game_state or {}).get(ACTORS_LEDGER) or {})
    retained.update({key: deepcopy(ledger['actors'][key]) for key in captured})
    save_retained(session, retained)
    # Adoption can also create a legacy NPC concentration identity.
    _write(session, 'game_state', {**session.game_state, 'enemies': enemies})
    return moved


async def _world_actors(db, session, ledger, *, readonly=False):
    from services.character_roster import CharacterRoster
    from services.stoneskin_presence_service import retained_entities, sync_explicit_npc_health
    from services.gameplay_domain import read_gameplay_state
    actors = {key: row['actor'] for key, row in ledger['actors'].items()}
    world = read_gameplay_state(session)
    enemies = list((session.game_state or {}).get('enemies') or [])
    actors.update({str(e['id']): e for e in [*retained_entities(session, enemies), *enemies]})
    if readonly:
        actors = deepcopy(actors)
    live_ids = {str(enemy['id']) for enemy in enemies}
    for key, row in ledger['actors'].items():
        npc = world.world.entities.get(row.get('world_entity_id'))
        if key not in live_ids and npc:
            sync_explicit_npc_health(actors[key], npc)
    for character in await CharacterRoster(db, session).party():
        if character.session_id is None or str(character.session_id) == str(session.id):
            actors[str(character.id)] = character
    return actors, enemies


def _save_actors(session, ledger, actors, enemies):
    for actor_id, row in ledger['actors'].items():
        if isinstance(actors.get(actor_id), dict):
            row['actor'] = deepcopy(actors[actor_id])
    _write(session, 'game_state', {**(session.game_state or {}), 'enemies': enemies})
    _save(session, ledger)


def invalidate_banishment_geometry(session, *, changed_locations=None):
    """Call alongside unknown scene movement; the immutable origin is retained."""
    ledger = records(session)
    changed = False
    current = scope(session)
    for row in ledger['casts'].values():
        affected = same_scope(row['scope'], current) if changed_locations is None else row['scope']['location_id'] in changed_locations
        if row['phase'] != 'finished' and affected:
            if row['arena'].get('valid'):
                row['arena']['valid'] = False
                changed = True
            if row['phase'] in {'active', 'return_pending'}:
                for target in row['cast']['targets'].values():
                    if target['status'] == 'return_pending' and target.get('world_return_reason') != 'unknown_geometry':
                        target['world_return_reason'] = 'unknown_geometry'
                        changed = True
    if changed:
        _save(session, ledger)


def _geometry(session, row, *, ledger=None, actors=None):
    from services.gameplay_domain import read_gameplay_state
    from services.banishment_return_geometry_service import (
        merge_return_terrain, planar_frame, complete_scene_occupancy,
    )
    physical = read_gameplay_state(session).world.physical_scene
    if session.combat_active and same_scope(scope(session), row['scope']):
        # A new battlefield must explicitly take ownership before placement.
        return {**row['arena'], 'valid': False}, None
    if physical and same_scope({'scene': physical.scene, 'location_id': physical.location_id, 'plane': physical.plane}, row['scope']):
        geometry = {'valid': bool(physical.width and physical.height), 'width': physical.width,
            'height': physical.height, 'positions': {key: point.model_dump() for key, point in physical.positions.items()},
            'grid_data': merge_return_terrain(row['arena']['grid_data'], physical.grid_data)}
        geometry['valid'] = (geometry['valid'] and planar_frame(geometry, row)
            and all(geometry[name] == row['arena'].get(name) for name in ('width', 'height'))
            and ledger is not None and actors is not None
            and complete_scene_occupancy(session, row, geometry, ledger, actors))
        return geometry, physical
    geometry = deepcopy(row['arena'])
    geometry['valid'] = bool(geometry.get('valid') and planar_frame(geometry, row))
    return geometry, None


def _physical_drop_scene(session, geometry, ledger):
    from schemas.physical_damage import PhysicalScene, TouchPosition
    from services.banishment_return_geometry_service import blocked_cell
    from services.combat_tactical_service import terrain_kind

    positions = {}
    for identity, point in geometry['positions'].items():
        world_id = (ledger['actors'].get(identity) or {}).get('world_entity_id') or identity
        positions[world_id] = TouchPosition.model_validate(point)
    terrain = {tile: 'wall' if blocked_cell(cell) else terrain_kind(cell)
        for tile, cell in geometry['grid_data'].items() if tile != '_authored_fall_cells'}
    return PhysicalScene(**scope(session), width=geometry['width'], height=geometry['height'],
        positions=positions, grid_data=terrain)


def _finish_world_target(session, ledger, row, actors, target_id, target, *, mature, allow_hazard=False):
    from services.combat_concentration_effect_service import clear_concentration_sources_from_target
    from services.banishment_world_service import sync_presence, archive_departed_marker
    actor = actors.get(target_id)
    source, cast_id = _source(row)
    if actor is None or not _owns_marker(actor, source, cast_id):
        raise HTTPException(409, '世界放逐目标的原身份缺失，返场记录已保留。')
    clear_concentration_sources_from_target(actor, caster_id=row['cast']['caster_id'],
        spell_name=cast_id, source_type=SOURCE_TYPE)
    resources = dict(field(actor, 'class_resources', {}) or {})
    if mature and not target['native_to_current']:
        target['status'] = 'departed'
        resources['banishment'] = {'combat_id': str(source.id), 'cast_id': cast_id, 'status': 'departed'}
        _write(actor, 'class_resources', resources)
        sync_presence(session, source, cast_id, actor, target)
        archive_departed_marker(actor, source, cast_id)
        return
    geometry, physical = _geometry(session, row, ledger=ledger, actors=actors)
    point, drop = None, None
    reason = 'unknown_geometry'
    if geometry.get('valid'):
        if target_id in geometry['positions']:
            raise HTTPException(409, '世界离场目标意外占有位置，不能覆盖其坐标。')
        point = nearest_return_position(target['origin'], geometry['positions'], geometry['grid_data'],
            width=geometry['width'], height=geometry['height'])
        reason = 'no_space'
        if point is not None:
            from services.combat_hazard_service import describe_movement_hazard
            from services.banishment_return_geometry_service import authored_return_drop, complete_scene_occupancy
            local = same_scope(row['scope'], scope(session))
            drop = authored_return_drop(geometry['grid_data'], point)
            if local and not complete_scene_occupancy(session, row, geometry, ledger, actors):
                reason, point = 'unknown_geometry', None
            elif point.get('z', 0) > 0 and (drop is None or not local):
                reason, point = 'unknown_geometry', None
            elif not allow_hazard and (drop or describe_movement_hazard(geometry['grid_data'], point)):
                # The next integration layer must drain the original hazard via
                # a durable command; never silently waive it in a clock helper.
                reason, point = 'return_consequences', None
    if point is None:
        target.update(status='return_pending', world_return_reason=reason)
        resources['banishment'] = {'combat_id': str(source.id), 'cast_id': cast_id, 'status': 'return_pending'}
    else:
        target.update(status='returned', returned_position=point)
        target.pop('world_return_reason', None)
        resources.pop('banishment', None)
        if target['previous_plane_present']:
            resources['current_plane'] = target['previous_plane']
        else:
            from services.weapon_bond_service import plane_of
            if plane_of(None, session) != target['origin_plane']:
                resources['current_plane'] = target['origin_plane']
            else:
                resources.pop('current_plane', None)
        geometry['positions'][target_id] = point
        row['arena'] = deepcopy(geometry)
        for other in ledger['casts'].values():
            if other is not row and same_scope(other['scope'], row['scope']) and other['arena'].get('valid'):
                other['arena']['positions'][target_id] = deepcopy(point)
        if physical or drop:
            from schemas.physical_damage import TouchPosition
            from services.gameplay_domain import read_gameplay_state, write_gameplay_state
            state = read_gameplay_state(session)
            if physical is None:
                state.world.physical_scene = _physical_drop_scene(session, geometry, ledger)
            world_id = (ledger['actors'].get(target_id) or {}).get('world_entity_id') or target_id
            state.world.physical_scene.positions[world_id] = TouchPosition.model_validate(point)
            write_gameplay_state(session, state)
    _write(actor, 'class_resources', resources)
    sync_presence(session, source, cast_id, actor, target, restore_origin=True)


async def advance_world_banishments(db, session, *, end_caster_id=None):
    """Use the authoritative absolute world clock, never wall time or GET.

    Repeating this in the same six-second interval cannot age a cast twice.
    Pending returns preserve their original mature/early-end decision.
    """
    ledger = records(session)
    if not any(row['phase'] in LIVE for row in ledger['casts'].values()):
        return []
    from services.long_casting_clock_service import world_tick
    tick = world_tick(session)
    actors, enemies = await _world_actors(db, session, ledger)
    events = []
    for row in ledger['casts'].values():
        if row['phase'] not in LIVE:
            continue
        if end_caster_id is not None and row['cast']['caster_id'] != str(end_caster_id):
            continue
        caster = actors.get(row['cast']['caster_id'])
        elapsed = tick - row['clock']['last_world_tick']
        if elapsed < 0:
            raise HTTPException(409, '世界放逐时钟不能倒退，请恢复原存档。')
        bound = _cast_concentration_intact(caster, row['cast'])
        from services.dnd_rules import get_incapacitating_reasons
        intact = bound and not field(caster, 'dead', False) and not get_incapacitating_reasons(caster)
        before = deepcopy(row['cast']['targets'])
        row['clock']['last_world_tick'] = tick
        row['clock']['remaining_rounds'] = max(0, row['clock']['remaining_rounds'] - elapsed)
        ended = end_caster_id is not None or not intact or row['clock']['remaining_rounds'] == 0
        for target_id, target in row['cast']['targets'].items():
            if target['status'] == 'active' and ended:
                mature = intact and end_caster_id is None and row['clock']['remaining_rounds'] == 0
                target.update(ended_reason='duration' if mature else 'concentration_lost', full_duration=mature)
                _finish_world_target(session, ledger, row, actors, target_id, target, mature=mature)
            elif target['status'] == 'return_pending':
                _finish_world_target(session, ledger, row, actors, target_id, target, mature=False)
        if ended and bound and row['phase'] == 'active':
            from services.concentration_identity_service import end_concentration_identity
            end_concentration_identity(caster)
        row['phase'] = ('active' if any(r['status'] == 'active' for r in row['cast']['targets'].values())
            else 'return_pending' if any(r['status'] == 'return_pending' for r in row['cast']['targets'].values()) else 'finished')
        if row['cast']['targets'] != before:
            events.append(_summary(row['cast_id'], row['cast']))
    _save_actors(session, ledger, actors, enemies)
    return events


async def world_banishment_updates(db, session, events):
    """Internal effect updates contain no private source or return coordinates."""
    if not events:
        return []
    actors, _ = await _world_actors(db, session, records(session))
    from services.concentration_identity_service import public_class_resources
    updates = []
    for event in events:
        for row in event['targets']:
            actor = actors.get(row['target_id'])
            if actor is None:
                continue
            resources = public_class_resources(actor)
            if isinstance(actor, dict):
                resources = {key: value for key, value in resources.items()
                    if key not in {'native_plane', 'current_plane', 'current_location_id'}}
            updates.append({'target_id': row['target_id'], 'banishment_status': row['status'],
                'banishment': {'status': row['status']} if row['status'] in LIVE or row['status'] == 'departed' else None,
                'conditions': list(field(actor, 'conditions', []) or []),
                'condition_durations': deepcopy(field(actor, 'condition_durations', {}) or {}),
                'class_resources': resources})
    return updates


async def advance_world_banishment_clock(db, session):
    from services.combat_banishment_hooks import _log_events
    events = await advance_world_banishments(db, session)
    _log_events(db, session, events)
    return events
