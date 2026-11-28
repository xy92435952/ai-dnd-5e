"""Trusted falling groups and Feather Fall's sixty-foot world-clock descent.

The existing level-ground jump route is not a source of height. Only a resolved
single fall event with an explicit landing elevation and current physical scene
may create these records. This service never rolls or applies falling damage.
"""
from copy import deepcopy
from math import isfinite
from uuid import uuid4

from sqlalchemy.orm.attributes import flag_modified

from services.banishment_world_service import present_in_scene
from services.combat_command_service import combat_command_fingerprint
from services.combat_core_spell_service import field
from services.combat_movement_cost_service import build_movement_path_cells
from services.combat_tactical_service import terrain_kind
from services.feather_fall_service import FeatherFallError
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick

KEY = '_feather_fall_motion'
SOLID = {'wall', 'blocking', 'blocker', 'opaque', 'total_cover'}


def _scope(session):
    from services.world_state_service import current_location_id
    from services.weapon_bond_service import plane_of
    return {'scene': session.current_scene, 'location_id': current_location_id(session),
            'plane': plane_of(None, session)}


def _scene(session, *, combat=None):
    scene = read_gameplay_state(session).world.physical_scene
    if (session.combat_active or combat is not None or scene is None
            or {'scene': scene.scene, 'location_id': scene.location_id, 'plane': scene.plane} != _scope(session)):
        raise FeatherFallError('缺少当前场景的可信坠落位置；不能从旧战场或跳跃标志补造高度。')
    return scene


def _number(value):
    return type(value) in (int, float) and isfinite(value) and 0 <= value <= 10000


def prepare_fall_targets(session, fall_event, targets, *, combat=None):
    scene = _scene(session, combat=combat)
    landing = fall_event.get('landing_z_ft')
    if not _number(landing):
        raise FeatherFallError('这次坠落缺少明确的着地高度，不能推断持续下降。')
    rows, seen = [], set()
    for target in targets:
        identity = str(field(target, 'id') or '')
        position = scene.positions.get(identity)
        if (not identity or identity in seen or position is None
                or not present_in_scene(target, session) or position.z <= landing):
            raise FeatherFallError('坠落目标、当前位置或着地高度与本次事件不符。')
        if any(cast['scope'] == _scope(session) and row['target_id'] == identity
               and row['status'] == 'descending' and row['protected']
               and position.model_dump() == (row.get('current_position') or {**row['origin'], 'z': row['current_z']})
               for cast in _ledger(session)['casts'].values() for row in cast['targets']):
            raise FeatherFallError('该目标正在原坠落中下降，不能将同一位置重复声明为新坠落。')
        seen.add(identity)
        rows.append({'target_id': identity, 'name': field(target, 'name', '坠落者'),
                     'origin': position.model_dump(), 'landing_z_ft': landing})
    if not rows:
        raise FeatherFallError('本次坠落没有明确的受影响生物。')
    return {'version': 1, 'fall_id': str(fall_event.get('fall_id') or uuid4()),
            'scope': _scope(session), 'targets': rows}


def _unchanged(scene, row):
    position = scene.positions.get(row['target_id'])
    return position is not None and position.model_dump() == row['origin']


def validate_feather_fall_targets(session, caster, snapshot, selected_ids, *, combat=None, target_entities=()):
    scene = _scene(session, combat=combat)
    ids = list(selected_ids or [])
    if (not 1 <= len(ids) <= 5 or len(set(ids)) != len(ids)
            or snapshot.get('version') != 1 or snapshot.get('scope') != _scope(session)):
        raise FeatherFallError('请选择本次坠落中一至五个不同目标；场景必须仍与原事件相同。')
    origin = scene.positions.get(str(field(caster, 'id')))
    if origin is None or not present_in_scene(caster, session):
        raise FeatherFallError('施法者缺少当前场景的可信位置。')
    actors = {str(field(actor, 'id')): actor for actor in target_entities}
    original = {row['target_id']: row for row in snapshot.get('targets') or []}
    selected = []
    for identity in ids:
        row, actor = original.get(identity), actors.get(identity)
        if row is None or actor is None or not present_in_scene(actor, session) or not _unchanged(scene, row):
            raise FeatherFallError('所选目标不再属于原坠落位置；未支付法术费用。')
        point = row['origin']
        if max(abs(origin.x-point['x'])*5, abs(origin.y-point['y'])*5, abs(origin.z-point['z'])) > 60:
            raise FeatherFallError('羽落术目标必须在施法者60尺内。')
        if any(terrain_kind(scene.grid_data.get(cell['cell'])) in SOLID
               for cell in build_movement_path_cells(origin.model_dump(), point)):
            raise FeatherFallError('实体障碍完全阻挡了原坠落目标。')
        selected.append(deepcopy(row))
    return selected


def _ledger(session):
    return deepcopy((session.game_state or {}).get(KEY) or {'version': 1, 'casts': {}})


def _save(session, ledger):
    session.game_state = {**(session.game_state or {}), KEY: deepcopy(ledger)}
    flag_modified(session, 'game_state')


def _view(row):
    return {'character_id': row['target_id'], 'name': row['name'],
        'remaining_feet': max(0, row['current_z']-row['landing_z_ft']),
        'remaining_rounds': max(0, row['deadline_tick']-row['last_tick']) if row['protected'] else 0,
        'status': row['status'], 'protected': row['protected'], 'landed': row['landed'],
        'current_z': row['current_z'], 'landing_z_ft': row['landing_z_ft']}


def apply_feather_fall_motion(session, cast_id, caster_id, rows, *, snapshot, combat=None):
    scene = _scene(session, combat=combat)
    if snapshot.get('scope') != _scope(session):
        raise FeatherFallError('原坠落场景已改变，不能建立新的保护。')
    ledger = _ledger(session)
    stamp = combat_command_fingerprint({'caster_id': caster_id, 'snapshot': snapshot, 'targets': rows})
    if saved := ledger['casts'].get(str(cast_id)):
        if saved['stamp'] != stamp:
            raise FeatherFallError('同一次羽落施法不能改换原目标或高度。')
        return [_view(row) for row in saved['targets']]
    if not rows or any(not _unchanged(scene, row) for row in rows):
        raise FeatherFallError('原坠落位置已改变，不能覆盖当前位置。')
    now = world_tick(session)
    saved = {'cast_id': str(cast_id), 'caster_id': str(caster_id), 'fall_id': snapshot['fall_id'],
        'scope': deepcopy(snapshot['scope']), 'stamp': stamp, 'targets': [
            {**deepcopy(row), 'current_z': row['origin']['z'], 'cast_tick': now,
             'last_tick': now, 'deadline_tick': now+10, 'protected': True,
             'landed': False, 'status': 'descending'} for row in rows]}
    ledger['casts'][str(cast_id)] = saved
    _save(session, ledger)
    return [_view(row) for row in saved['targets']]


def land_unprotected_fall_target(session, snapshot, target_id):
    scene = _scene(session)
    row = next((row for row in snapshot.get('targets') or [] if row['target_id'] == str(target_id)), None)
    if snapshot.get('scope') != _scope(session) or row is None or not _unchanged(scene, row):
        raise FeatherFallError('原坠落位置已改变，不能将目标移动到旧着地点。')
    state = read_gameplay_state(session)
    state.world.physical_scene.positions[str(target_id)].z = float(row['landing_z_ft'])
    write_gameplay_state(session, state)
    return state.world.physical_scene.positions[str(target_id)].model_dump()


def advance_feather_fall_motion(session, *, combat=None):
    if combat is not None:
        from services.feather_fall_combat_motion_service import advance_combat_feather_fall_motion
        return advance_combat_feather_fall_motion(session, combat)
    ledger = _ledger(session)
    now, changed, positions_changed = world_tick(session), False, False
    state = read_gameplay_state(session)
    try:
        scene = _scene(session, combat=combat)
    except FeatherFallError:
        scene = None
    bound = set((ledger.get('combat_binding') or {}).get('cast_ids') or [])
    for cast_id, cast in ledger['casts'].items():
        if cast_id in bound:
            continue
        for row in cast['targets']:
            if not row['protected'] or now <= row['last_tick']:
                continue
            steps = max(0, min(now, row['deadline_tick'])-row['last_tick'])
            position = scene.positions.get(row['target_id']) if scene and cast['scope'] == _scope(session) else None
            expected = row.get('current_position') or {**row['origin'], 'z': row['current_z']}
            if row['status'] == 'descending' and position and position.model_dump() == expected:
                row['current_z'] = max(row['landing_z_ft'], row['current_z']-60*steps)
                state.world.physical_scene.positions[row['target_id']].z = float(row['current_z'])
                if 'current_position' in row:
                    row['current_position'] = {**expected, 'z': float(row['current_z'])}
                positions_changed = True
                if row['current_z'] == row['landing_z_ft']:
                    row.update(protected=False, landed=True, status='landed')
                    row.pop('mapped_exit_origin', None)
            else:
                row['status'] = 'needs_fall_resolution'
                row.pop('mapped_exit_origin', None)
            row['last_tick'] = now
            if now >= row['deadline_tick'] and not row['landed']:
                row.update(protected=False, status='needs_fall_resolution')
            changed = True
    if positions_changed:
        write_gameplay_state(session, state)
    if changed:
        _save(session, ledger)
    return public_feather_fall_rows(session)


def public_feather_fall_rows(session, *, combat=None):
    if combat is not None:
        from services.feather_fall_combat_motion_service import public_combat_feather_fall_rows
        return public_combat_feather_fall_rows(session, combat)
    try:
        scene = _scene(session)
    except FeatherFallError:
        return []
    latest = {}
    for cast in _ledger(session)['casts'].values():
        if cast['scope'] != _scope(session):
            continue
        for row in cast['targets']:
            if row['target_id'] in scene.positions:
                latest[row['target_id']] = _view(row)
    return list(latest.values())


def public_feather_fall_descents(session, viewer_character_ids, *, combat=None):
    allowed = {str(identity) for identity in viewer_character_ids}
    return [row for row in public_feather_fall_rows(session, combat=combat) if row['character_id'] in allowed]


# Keep the lifecycle entry points together while the combat-only geometry and
# ownership logic stays separate from creating an exploration fall.
from services.feather_fall_combat_motion_service import (  # noqa: E402,F401
    prepare_feather_fall_combat, bind_feather_fall_combat, handoff_feather_fall_motion,
)
