"""Keep world-origin and newly protected battle descents on the same clock.

The caller captures a real fall before registration; this module never spends
resources, creates a drop trigger or resolves unprotected fall damage.
The original absolute world ticks remain the only duration and descent clock.
"""
from copy import deepcopy
import re

from sqlalchemy.orm.attributes import flag_modified

from schemas.physical_damage import PhysicalScene, TouchPosition
from services.combat_command_service import combat_command_fingerprint
from services.combat_tactical_service import terrain_kind
from services.feather_fall_service import FeatherFallError
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick


def _motion():
    from services import feather_fall_motion_service
    return feather_fall_motion_service


def _point(raw):
    try:
        return TouchPosition.model_validate(raw).model_dump()
    except (ValueError, TypeError):
        raise FeatherFallError('羽落接续缺少原场景的有效位置。') from None


def _valid_cell(point, grid, width, height):
    return (0 <= point['x'] < width and 0 <= point['y'] < height
        and terrain_kind(grid.get(f"{point['x']}_{point['y']}")) not in _motion().SOLID)


def _binding(session, combat, ledger):
    saved = ledger.get('combat_binding')
    return saved if (saved and combat is not None
        and saved.get('combat_id') == str(combat.id)
        and saved.get('session_id') == str(session.id)
        and saved.get('scope') == _motion()._scope(session)
        and str(getattr(combat, 'session_id', '')) == str(session.id)) else None


def prepare_feather_fall_combat(session, *, participant_ids, grid_data, positions):
    """Validate without mutation, preserving known world positions over entry slots."""
    motion = _motion()
    ledger = motion._ledger(session)
    active = [(cast_id, row) for cast_id, cast in ledger['casts'].items()
        if cast['scope'] == motion._scope(session)
        for row in cast['targets'] if row['protected'] and row['status'] == 'descending']
    if not active:
        return None
    if ledger.get('combat_binding'):
        raise FeatherFallError('原羽落仍由上一场战斗接管，请先完成原战斗接续。')
    scene = motion._scene(session)
    actors = {str(identity) for identity in participant_ids}
    grid, points = deepcopy(grid_data or {}), deepcopy(positions or {})
    width, height = scene.width or 20, scene.height or 12
    if width > 20 or height > 12:
        raise FeatherFallError('当前坠落场景超出现有战场边界，不能改写原位置。')
    for key, value in scene.grid_data.items():
        if not re.fullmatch(r'\d+_\d+', key):
            raise FeatherFallError('原坠落场景的地形坐标无效。')
        x, y = map(int, key.split('_'))
        if not 0 <= x < width or not 0 <= y < height:
            raise FeatherFallError('原坠落场景的地形超出战场边界。')
        if key in grid and terrain_kind(grid[key]) != terrain_kind(value):
            raise FeatherFallError('原坠落场景与新战场地形冲突，不能丢弃原墙体。')
        if key not in grid:
            grid[key] = deepcopy(value)
    known = actors.intersection(scene.positions)
    for identity in known:
        points[identity] = scene.positions[identity].model_dump()
    for _, row in active:
        current = row.get('current_position') or {**row['origin'], 'z': row['current_z']}
        if (row['target_id'] not in known or points[row['target_id']] != current
                or row['last_tick'] != world_tick(session)):
            raise FeatherFallError('原羽落位置或时段尚未同步，不能改用新布阵。')
    occupied = set()
    for identity, raw in points.items():
        point = _point(raw)
        cell = (point['x'], point['y'])
        if not _valid_cell(point, grid, width, height) or cell in occupied:
            raise FeatherFallError('保留原坠落位置后存在墙体、边界或占格冲突。')
        occupied.add(cell)
        points[identity] = point
    return {'version': 1, 'session_id': str(session.id), 'scope': motion._scope(session),
        'scene': scene.model_dump(), 'width': width, 'height': height,
        'actor_ids': sorted(known), 'cast_ids': sorted({key for key, _ in active}),
        'positions': points, 'grid_data': grid,
        'ledger_stamp': combat_command_fingerprint(ledger['casts'])}


def bind_feather_fall_combat(session, combat, prepared):
    if prepared is None:
        return
    motion = _motion()
    ledger = motion._ledger(session)
    if _binding(session, combat, ledger):
        return
    scene = read_gameplay_state(session).world.physical_scene
    if (prepared.get('version') != 1 or prepared.get('scope') != motion._scope(session)
            or prepared.get('session_id') != str(session.id) or not combat.id
            or str(combat.session_id) != str(session.id) or scene is None
            or scene.model_dump() != prepared['scene'] or ledger.get('combat_binding')
            or prepared['ledger_stamp'] != combat_command_fingerprint(ledger['casts'])
            or combat.entity_positions != prepared['positions']
            or any(combat.grid_data.get(key) != value for key, value in prepared['grid_data'].items())):
        raise FeatherFallError('羽落入战绑定与原场景或原位置不符。')
    ledger['combat_binding'] = {key: deepcopy(value) for key, value in prepared.items()
        if key not in {'positions', 'grid_data', 'ledger_stamp'}}
    ledger['combat_binding']['combat_id'] = str(combat.id)
    motion._save(session, ledger)


def prepare_battle_feather_binding(session, combat):
    """Read-only binding plan for a newly protected, actual battle drop."""
    motion = _motion()
    ledger = motion._ledger(session)
    saved = ledger.get('combat_binding')
    if saved:
        if not _binding(session, combat, ledger):
            raise FeatherFallError('现有羽落仍绑定另一场战斗或场景。')
        return deepcopy(saved)
    if (not session.combat_active or not combat.id or str(combat.session_id) != str(session.id)):
        raise FeatherFallError('没有可接管当前坠落的真实战斗。')
    scope = motion._scope(session)
    existing = read_gameplay_state(session).world.physical_scene
    if existing is not None and {'scene': existing.scene, 'location_id': existing.location_id,
                                'plane': existing.plane} != scope:
        raise FeatherFallError('探索位置与当前战场不属于同一场景。')
    width, height = (existing.width or 20, existing.height or 12) if existing else (20, 12)
    if width > 20 or height > 12:
        raise FeatherFallError('当前战场超出现有坠落位置的可靠边界。')
    points = {}
    occupied = set()
    for identity, raw in (combat.entity_positions or {}).items():
        point = _point(raw)
        cell = (point['x'], point['y'])
        if not _valid_cell(point, combat.grid_data or {}, width, height) or cell in occupied:
            raise FeatherFallError('当前战场位置存在边界、墙体或占格冲突。')
        occupied.add(cell)
        points[str(identity)] = point
    terrain = {key: terrain_kind(value) for key, value in (combat.grid_data or {}).items()
               if re.fullmatch(r'\d+_\d+', key)
               and 0 <= int(key.split('_')[0]) < width and 0 <= int(key.split('_')[1]) < height}
    scene = existing.model_copy(deep=True) if existing else PhysicalScene(**scope)
    scene.positions.update({key: TouchPosition.model_validate(value) for key, value in points.items()})
    scene.grid_data = terrain
    scene.width, scene.height = width, height
    return {'version': 1, 'session_id': str(session.id), 'combat_id': str(combat.id),
        'scope': deepcopy(scope), 'scene': scene.model_dump(), 'width': width, 'height': height,
        'actor_ids': sorted(points), 'cast_ids': []}


def _mapped_entry(combat, row):
    from services.combat_fall_move_service import authored_drop_at

    origin = _point(row['origin'])
    cell = authored_drop_at(combat, origin)
    landing = row['landing_z_ft']
    if (cell and cell.get('terrain') == 'drop' and type(cell.get('label')) is str and cell['label']
            and _motion()._number(landing) and 0 <= landing < origin['z']
            and _motion()._number(cell.get('fall_from_z_ft'))
            and _motion()._number(cell.get('landing_z_ft')) and cell['landing_z_ft'] == landing):
        return {'position': origin, 'landing_z_ft': landing, 'label': cell['label']}
    return None


def _mapped_snapshot_event(combat, snapshot, row):
    events = snapshot['events'] if snapshot['version'] == 2 else [snapshot['event']]
    entries = [event for event in events if event['target_id'] == row['target_id']]
    if len(entries) != 1:
        return None
    event, = entries
    entry = (_mapped_entry(combat, row) if combat is not None else
        {'position': _point(row['origin']), 'landing_z_ft': row['landing_z_ft'], 'label': event.get('label')})
    identity = row['event_id'] if snapshot['version'] == 2 else snapshot['fall_id']
    if (not entry or not isinstance(entry['label'], str) or not entry['label']
            or _point(event['position']) != entry['position']
            or not _motion()._number(event['landing_z_ft'])
            or event['landing_z_ft'] != entry['landing_z_ft'] or event.get('label') != entry['label']
            or event['id'] != identity or not isinstance(event['combat_id'], str) or not event['combat_id']
            or not isinstance(event['turn_token'], str) or not event['turn_token']):
        return None
    return {**event, **entry}


def _initial_descent_matches(view, row):
    original = {**row, 'current_z': row['origin']['z'], 'last_tick': 0, 'deadline_tick': 10,
        'status': 'descending', 'protected': True, 'landed': False}
    return view == _motion()._view(original)


def _paid_mapped_fall_origin(session, ledger, cast_id, cast, row, *, combat=None):
    try:
        if (cast != ledger['casts'].get(cast_id) or cast['cast_id'] != cast_id
                or row not in cast['targets'] or cast['scope'] != _motion()._scope(session)
                or any('original_trap_resolution' in target for target in cast['targets'])):
            return None
        caster_id = cast['caster_id']
        targets = [target['target_id'] for target in cast['targets']]
        paid = ledger['combat_payments'][cast_id][caster_id]
        payment = paid['payment']
        settled = cast['combat_spell_result']
        views = settled['feather_fall_descents']
        stamped = paid['stamp']
        if (paid['outcome'] != 'resolved' or not isinstance(stamped, str)
                or not re.fullmatch(r'[a-f0-9]{64}', stamped) or cast['combat_spell_stamp'] != stamped
                or not re.fullmatch(r'[a-f0-9]{64}', cast['stamp'])
                or not isinstance(payment['payment_id'], str) or not payment['payment_id']
                or payment['caster_id'] != caster_id or payment['reaction_spent'] is not True
                or payment['type'] != 'feather_fall' or payment['target_ids'] != targets
                or not 1 <= len(targets) <= 5 or len(set(targets)) != len(targets)
                or {key: value for key, value in payment.items() if key != 'payment_id'} != {
                    key: value for key, value in settled.items() if key != 'feather_fall_descents'}
                or len(views) != len(targets)
                or not all(_initial_descent_matches(view, target) for view, target in zip(views, cast['targets']))):
            return None

        fall_id = cast['fall_id']
        if not isinstance(fall_id, str) or not fall_id:
            return None
        grouped = cast_id != fall_id
        event_ids = [target.get('event_id') for target in cast['targets']]
        if grouped:
            if (not cast_id.startswith(f'{fall_id}:') or cast_id == f'{fall_id}:'
                    or not all(isinstance(identity, str) and identity for identity in event_ids)
                    or len(set(event_ids)) != len(event_ids)):
                return None
        elif len(targets) != 1 or 'event_id' in row:
            return None

        # Older paid combat saves retain the initial descent view but no event
        # label or turn token. Recover only the original authored entry geometry.
        if 'combat_fall_snapshot' not in cast:
            entry = (_mapped_entry(combat, row) if combat is not None else
                {'position': _point(row['origin']), 'landing_z_ft': row['landing_z_ft']})
            if not entry:
                return None
            return {'id': row['event_id'] if grouped else fall_id, 'target_id': row['target_id'], **entry}

        snapshot = cast['combat_fall_snapshot']
        if (snapshot['version'] != (2 if grouped else 1)
                or snapshot['session_id'] != str(session.id) or snapshot['scope'] != cast['scope']
                or snapshot['fall_id'] != fall_id or (grouped and snapshot['cast_id'] != cast_id)
                or snapshot['stamp'] != combat_command_fingerprint(
                    {key: value for key, value in snapshot.items() if key != 'stamp'})
                or stamped != combat_command_fingerprint(
                    {'caster_id': caster_id, 'snapshot': snapshot, 'target_ids': targets})):
            return None
        source_rows = {target['target_id']: target for target in snapshot['targets']}
        originals = [source_rows[identity] for identity in targets]
        saved_rows = [{key: target[key] for key in ('target_id', 'event_id', 'name', 'origin', 'landing_z_ft')
            if key in target} for target in cast['targets']]
        if (saved_rows != originals or cast['stamp'] != combat_command_fingerprint(
                {'caster_id': caster_id, 'snapshot': snapshot, 'targets': originals})):
            return None
        return _mapped_snapshot_event(combat, snapshot, row)
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def mapped_fall_origin(session, combat, ledger, cast_id, cast, row):
    """Return the paid fall only while its original authored battlefield matches."""
    binding = _binding(session, combat, ledger)
    if not binding or cast_id not in binding['cast_ids'] or row.get('target_id') not in binding['actor_ids']:
        return None
    return _paid_mapped_fall_origin(session, ledger, cast_id, cast, row, combat=combat)


def mapped_exit_fall_origin(session, ledger, cast_id, cast, row):
    """Check the handoff against the original paid fall after its combat is gone."""
    record = row.get('mapped_exit_origin')
    if not isinstance(record, dict):
        return None
    event, combat_id = record.get('event'), record.get('combat_id')
    if not isinstance(combat_id, str) or not combat_id or not isinstance(event, dict):
        return None
    paid = _paid_mapped_fall_origin(session, ledger, cast_id, cast, row)
    label = event.get('label')
    if not paid or not isinstance(label, str) or not label or event != {'label': label, **paid}:
        return None
    facts = {'session_id': str(session.id), 'combat_id': combat_id, 'cast_id': cast_id,
        'cast_stamp': cast['stamp'], 'scope': cast['scope'], 'deadline_tick': row['deadline_tick'], 'event': event}
    return event if record == {**facts, 'stamp': combat_command_fingerprint(facts)} else None


def register_battle_feather_motion(session, combat, cast_id, caster_id, snapshot, binding, *, selected_ids=None):
    """Register protection at current height; only the shared clock descends."""
    motion = _motion()
    ledger = motion._ledger(session)
    now = world_tick(session)
    rows = deepcopy(snapshot['targets'])
    if selected_ids is not None:
        available = {row['target_id']: row for row in rows}
        selection = list(selected_ids)
        if (not 1 <= len(selection) <= 5 or len(set(selection)) != len(selection)
                or not set(selection).issubset(available)):
            raise FeatherFallError('原羽落保护目标已改变。')
        rows = [available[identity] for identity in selection]
    ledger['casts'][cast_id] = {'cast_id': cast_id, 'caster_id': caster_id,
        'fall_id': snapshot['fall_id'], 'scope': deepcopy(snapshot['scope']),
        'combat_fall_snapshot': (deepcopy(snapshot)
            if all(_mapped_snapshot_event(combat, snapshot, row) for row in rows) else None),
        'stamp': combat_command_fingerprint({'caster_id': caster_id, 'snapshot': snapshot, 'targets': rows}),
        'targets': [{**row, 'current_z': row['origin']['z'], 'current_position': deepcopy(row['origin']),
            'cast_tick': now, 'last_tick': now, 'deadline_tick': now + 10,
            'protected': True, 'landed': False, 'status': 'descending'} for row in rows]}
    binding = deepcopy(binding)
    binding['cast_ids'] = sorted(set(binding['cast_ids']) | {cast_id})
    binding['actor_ids'] = sorted(set(binding['actor_ids']) | {row['target_id'] for row in rows})
    ledger['combat_binding'] = binding
    motion._save(session, ledger)
    return [motion._view(row) for row in ledger['casts'][cast_id]['targets']]


def advance_combat_feather_fall_motion(session, combat):
    motion = _motion()
    ledger = motion._ledger(session)
    binding = _binding(session, combat, ledger)
    if not binding:
        return []
    now, changed, moved = world_tick(session), False, False
    positions = deepcopy(combat.entity_positions or {})
    for cast_id in binding['cast_ids']:
        for row in ledger['casts'][cast_id]['targets']:
            if not row['protected'] or now <= row['last_tick']:
                continue
            raw = positions.get(row['target_id'])
            try:
                point = _point(raw)
            except FeatherFallError:
                point = None
            valid = (point is not None and point['z'] == row['current_z']
                and row['status'] == 'descending'
                and _valid_cell(point, combat.grid_data or {}, binding['width'], binding['height'])
                and not any(str(identity) != row['target_id']
                    and (other.get('x'), other.get('y')) == (point['x'], point['y'])
                    for identity, other in positions.items()))
            if valid:
                steps = max(0, min(now, row['deadline_tick']) - row['last_tick'])
                row['current_z'] = max(row['landing_z_ft'], row['current_z'] - 60 * steps)
                point['z'] = float(row['current_z'])
                positions[row['target_id']] = point
                row['current_position'] = deepcopy(point)
                moved = True
                if row['current_z'] == row['landing_z_ft']:
                    row.update(protected=False, landed=True, status='landed')
            else:
                row['status'] = 'needs_fall_resolution'
            row['last_tick'] = now
            if now >= row['deadline_tick'] and not row['landed']:
                row.update(protected=False, status='needs_fall_resolution')
            changed = True
    if moved:
        combat.entity_positions = positions
        flag_modified(combat, 'entity_positions')
    if changed:
        motion._save(session, ledger)
    return public_combat_feather_fall_rows(session, combat)


async def advance_combat_feather_fall_and_release(db, session, combat):
    """Apply this clock tick's descent before checking physical holds."""
    previous = combat.entity_positions or {}
    rows = advance_combat_feather_fall_motion(session, combat)
    moved_ids = {str(identity) for identity, point in (combat.entity_positions or {}).items()
                if point and point.get('z', 0) != (previous.get(identity) or {}).get('z', 0)}
    if moved_ids:
        from services.combat_pushing_service import release_separated_grapples
        from services.combat_rescue_service import release_separated_rescues

        enemies = deepcopy((session.game_state or {}).get('enemies') or [])
        updates = await release_separated_grapples(db, session, combat, enemies, moved_ids, include_altitude=True)
        enemy_ids = {str(enemy['id']) for enemy in enemies if enemy.get('id')}
        if any(update['target_id'] in enemy_ids for update in updates):
            session.game_state = {**(session.game_state or {}), 'enemies': enemies}
            flag_modified(session, 'game_state')
        await release_separated_rescues(db, session, combat, moved_ids)
    return rows


def public_combat_feather_fall_rows(session, combat):
    motion = _motion()
    ledger = motion._ledger(session)
    binding = _binding(session, combat, ledger)
    if not binding:
        return []
    latest = {}
    for cast_id in binding['cast_ids']:
        for row in ledger['casts'][cast_id]['targets']:
            if row['target_id'] in (combat.entity_positions or {}):
                latest[row['target_id']] = motion._view(row)
    return list(latest.values())


def _mapped_exit_record(session, combat, ledger, cast_id, cast, row, point):
    origin = row.get('origin')
    number = _motion()._number
    if (point is None or row.get('landed') is not False or row.get('expiry_event_id')
            or not isinstance(origin, dict) or not number(origin.get('z')) or not number(row.get('landing_z_ft'))
            or not all(type(row.get(key)) is int for key in ('cast_tick', 'last_tick', 'deadline_tick'))):
        return None
    start, last, deadline = row['cast_tick'], row['last_tick'], row['deadline_tick']
    if deadline != start + 10 or not start <= last <= world_tick(session):
        return None
    protected = last < deadline
    expected_z = origin['z'] - 60 * (min(last, deadline) - start)
    expected_position = {**origin, 'z': expected_z}
    if (row.get('protected') is not protected
            or row.get('status') != ('descending' if protected else 'needs_fall_resolution')
            or expected_z != row.get('current_z') or expected_z <= row['landing_z_ft']
            or point.model_dump() != expected_position
            or row.get('current_position', expected_position) != expected_position):
        return None
    event = mapped_fall_origin(session, combat, ledger, cast_id, cast, row)
    if event is None:
        return None
    record = {'session_id': str(session.id), 'combat_id': str(combat.id), 'cast_id': cast_id,
              'cast_stamp': cast['stamp'], 'scope': deepcopy(cast['scope']),
              'deadline_tick': deadline, 'event': event}
    return {**record, 'stamp': combat_command_fingerprint(record)}


def handoff_feather_fall_motion(session, combat):
    """Restore only the bound same-space scene, at actual final positions."""
    motion = _motion()
    ledger = motion._ledger(session)
    binding = ledger.get('combat_binding')
    if (not binding or combat is None or binding.get('combat_id') != str(combat.id)
            or binding.get('session_id') != str(session.id)
            or str(getattr(combat, 'session_id', '')) != str(session.id)):
        return
    state = read_gameplay_state(session)
    existing = state.world.physical_scene
    same_space = (binding['scope'] == motion._scope(session) and (existing is None or
        {'scene': existing.scene, 'location_id': existing.location_id, 'plane': existing.plane} == binding['scope']))
    scene = None
    if same_space:
        scene = existing.model_copy(deep=True) if existing else PhysicalScene.model_validate(binding['scene'])
        # This physical scene stores terrain kinds, not executable combat
        # hazards. The original grid and all its damage metadata stay untouched.
        terrain = {}
        for key, value in (combat.grid_data or {}).items():
            if not re.fullmatch(r'\d+_\d+', key):
                continue
            x, y = map(int, key.split('_'))
            if 0 <= x < binding['width'] and 0 <= y < binding['height']:
                terrain[key] = terrain_kind(value)
        scene.grid_data = terrain
        for identity in binding['actor_ids']:
            try:
                point = _point((combat.entity_positions or {}).get(identity))
            except FeatherFallError:
                point = None
            valid = (point is not None and _valid_cell(point, terrain, binding['width'], binding['height'])
                and not any(str(other_id) != identity
                    and (other.get('x'), other.get('y')) == (point['x'], point['y'])
                    for other_id, other in (combat.entity_positions or {}).items()))
            if valid:
                scene.positions[identity] = TouchPosition.model_validate(point)
            else:
                # Never leave the old entry position as a plausible live one.
                scene.positions.pop(identity, None)
    for cast_id in binding['cast_ids']:
        cast = ledger['casts'][cast_id]
        for row in cast['targets']:
            point = scene.positions.get(row['target_id']) if scene else None
            mapped = _mapped_exit_record(session, combat, ledger, cast_id, cast, row, point)
            if mapped is not None:
                row['mapped_exit_origin'] = mapped
            else:
                row.pop('mapped_exit_origin', None)
            if point and point.z == row['current_z']:
                row['current_position'] = point.model_dump()
            elif row['protected']:
                row['status'] = 'needs_fall_resolution'
    if scene is not None:
        state.world.physical_scene = scene
        write_gameplay_state(session, state)
    ledger.pop('combat_binding')
    motion._save(session, ledger)
