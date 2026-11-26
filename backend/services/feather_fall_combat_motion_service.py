"""Transfer existing world descents to a real, same-space encounter and back.

This does not create a fall, spend resources, or resolve unprotected fall damage.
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
        for row in ledger['casts'][cast_id]['targets']:
            point = scene.positions.get(row['target_id']) if scene else None
            if point and point.z == row['current_z']:
                row['current_position'] = point.model_dump()
            elif row['protected']:
                row['status'] = 'needs_fall_resolution'
    if scene is not None:
        state.world.physical_scene = scene
        write_gameplay_state(session, state)
    ledger.pop('combat_binding')
    motion._save(session, ledger)
