"""Saved Ice Storm areas; event-owned clocks and read-only public terrain.

The gameplay command owns the transaction. No GET, catalogue lookup or visible
overlay adopts old sources, advances time, or recreates an expired application.
World-clock handoff requires an explicit policy; this module chooses no default.
"""
from copy import deepcopy
from hashlib import sha256
import json
import re

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

TERRAIN_OVERLAY_KEY = '_terrain_overlays'
SOURCE_KEY = '_ice_storm_terrain_sources'
_CELL = re.compile(r'(0|[1-9][0-9]*)_(0|[1-9][0-9]*)\Z')


def _cells(values):
    if not isinstance(values, (list, tuple)):
        raise HTTPException(409, '冰风暴缺少原区域格集合。')
    result = set()
    for value in values:
        match = _CELL.fullmatch(value) if isinstance(value, str) else None
        if match is None or not (0 <= int(match[1]) < 20 and 0 <= int(match[2]) < 12):
            raise HTTPException(409, '冰风暴原区域格无效。')
        result.add(value)
    return sorted(result, key=lambda cell: tuple(map(int, cell.split('_'))))


def _space(session, combat):
    from services.weapon_bond_service import plane_of
    from services.world_state_service import current_location_id
    location, plane = current_location_id(session), plane_of(None, session).casefold()
    layout = None
    for name in ('_object_bindings', '_plant_bindings'):
        binding = (combat.grid_data or {}).get(name)
        if (isinstance(binding, dict) and binding.get('version') == 1
                and binding.get('location_id') == location
                and str(binding.get('plane') or '').casefold() == plane
                and isinstance(binding.get('layout_fingerprint'), str)):
            layout = binding['layout_fingerprint']
            break
    return {'session_id': str(session.id), 'combat_id': str(combat.id),
        'location_id': location, 'plane': plane, 'layout_fingerprint': layout}


def _ledger(session):
    value = (session.game_state or {}).get(SOURCE_KEY)
    return value if isinstance(value, dict) and value.get('version') == 1 and isinstance(value.get('applications'), dict) else None


def _records(session):
    return (_ledger(session) or {}).get('applications', {})


def _valid(row):
    if not isinstance(row, dict) or row.get('version') != 1 or type(row.get('active')) is not bool:
        return False
    if not all(isinstance(row.get(key), str) and row[key]
               for key in ('caster_id', 'applied_turn_token', 'fingerprint')):
        return False
    if row.get('clock') not in {'caster_next_turn_end', 'world_time'} or not isinstance(row.get('space'), dict):
        return False
    try:
        return (_cells(row.get('cells')) == row['cells'] and row.get('result') == _public(row['cells'])
            and all(isinstance(row['space'].get(key), str) and row['space'][key]
                    for key in ('session_id', 'combat_id', 'plane'))
            and (row['clock'] != 'world_time' or _world_deadline(row) is not None))
    except HTTPException:
        return False


def _public(cells):
    return {'effect': 'ice_storm', 'cells': cells, 'min_z': 0, 'max_z': 40,
        'expires_on': 'caster_turn_end'}


def project_ice_storm_terrain(session, combat):
    """Read only. A different location, plane or encounter cannot reuse cells."""
    if combat is None or str(combat.session_id) != str(session.id):
        return []
    expected = _space(session, combat)
    groups = {}
    for row in _records(session).values():
        if not _valid(row) or not row['active'] or not _matches_space(row, expected):
            continue
        groups.setdefault(row['clock'], set()).update(row['cells'])
    result = []
    for clock, cells in groups.items():
        if not cells:
            continue
        public = _public(_cells(list(cells)))
        if clock == 'world_time':
            public.update(expires_on='world_time', remaining_seconds=6)
        result.append(public)
    return result


def _matches_space(row, expected):
    saved = row['space']
    if row['clock'] != 'world_time':
        return saved == expected
    if any(saved.get(key) != expected.get(key) for key in ('session_id', 'location_id', 'plane')):
        return False
    if not saved.get('location_id') and saved.get('combat_id') != expected.get('combat_id'):
        return False
    return not saved.get('layout_fingerprint') or saved['layout_fingerprint'] == expected.get('layout_fingerprint')


def _world_deadline(row):
    start, deadline = row.get('world_handoff_tick'), row.get('world_expires_at_tick')
    if (row.get('clock') == 'world_time' and type(start) is int and start >= 0
            and type(deadline) is int and deadline in (start, start + 1)):
        return deadline
    return None


def sync_ice_storm_terrain(session, combat):
    """Write only the derived Ice Storm mirror; preserve base and other layers."""
    if combat is None:
        return []
    public = project_ice_storm_terrain(session, combat)
    grid = deepcopy(combat.grid_data or {})
    old = grid.get(TERRAIN_OVERLAY_KEY)
    other = [row for row in (old if isinstance(old, list) else [])
             if not isinstance(row, dict) or row.get('effect') != 'ice_storm']
    if other or public:
        grid[TERRAIN_OVERLAY_KEY] = [*other, *public]
    else:
        grid.pop(TERRAIN_OVERLAY_KEY, None)
    if grid != (combat.grid_data or {}):
        combat.grid_data = grid
        flag_modified(combat, 'grid_data')
    return deepcopy(public)


def _save(session, applications):
    session.game_state = {**(session.game_state or {}), SOURCE_KEY: {'version': 1, 'applications': applications}}
    flag_modified(session, 'game_state')


def apply_ice_storm_terrain(session, combat, *, caster_id, cells, application_id):
    """Apply once from the paid area's saved cells, including an empty area."""
    from services.combat_death_save_service import turn_token
    if (combat is None or str(combat.session_id) != str(session.id)
            or not isinstance(caster_id, str) or not caster_id
            or not isinstance(application_id, str) or not application_id):
        raise HTTPException(409, '冰风暴缺少原施法者、战斗或施法身份。')
    cells = _cells(cells)
    space = _space(session, combat)
    fingerprint = sha256(json.dumps({'space': space, 'caster_id': caster_id, 'cells': cells},
        sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    if SOURCE_KEY in (session.game_state or {}) and _ledger(session) is None:
        raise HTTPException(409, '冰风暴原地形账本无效，无法补建来源。')
    records = deepcopy(_records(session))
    if application_id in records:
        row = records[application_id]
        if not _valid(row) or row['fingerprint'] != fingerprint:
            raise HTTPException(409, '冰风暴原施法区域事实不一致。')
        return deepcopy(row['result'])
    try:
        applied_turn = turn_token(combat)
    except (KeyError, IndexError, TypeError) as exc:
        raise HTTPException(409, '冰风暴缺少原施法回合事实。') from exc
    result = _public(cells)
    records[application_id] = {'version': 1, 'active': True, 'space': space,
        'caster_id': caster_id, 'cells': cells, 'fingerprint': fingerprint,
        'clock': 'caster_next_turn_end', 'applied_turn_token': applied_turn,
        'next_caster_turn_token': None, 'result': deepcopy(result)}
    _save(session, records)
    sync_ice_storm_terrain(session, combat)
    return deepcopy(result)


def advance_ice_storm_terrain_turn(session, combat, *, caster_id, phase):
    """Only the original caster's actual next start/end pair can expire a layer."""
    from services.combat_death_save_service import turn_token
    if phase not in {'start', 'end'}:
        raise ValueError('Ice Storm terrain requires a start/end event')
    if combat is None or str(combat.session_id) != str(session.id):
        return []
    current = turn_token(combat)
    actor = combat.turn_order[combat.current_turn_index or 0].get('character_id')
    if str(actor) != str(caster_id):
        return []
    records = deepcopy(_records(session))
    changed = False
    for row in records.values():
        if (not _valid(row) or not row['active'] or row['clock'] != 'caster_next_turn_end'
                or row['caster_id'] != str(caster_id)
                or row['space'].get('session_id') != str(session.id)
                or row['space'].get('combat_id') != str(combat.id)):
            continue
        if phase == 'start' and row['applied_turn_token'] != current and not row['next_caster_turn_token']:
            row['next_caster_turn_token'] = current
            changed = True
        elif phase == 'end' and row['next_caster_turn_token'] == current:
            row['active'] = False
            row['ended_turn_token'] = current
            changed = True
    if changed:
        _save(session, records)
    return sync_ice_storm_terrain(session, combat)


def handoff_ice_storm_terrain(session, combat, *, policy, final_elapsed_rounds):
    """Explicit candidate only: no missing-policy fallback or implicit migration."""
    from services.long_casting_clock_service import world_tick
    if policy not in {'world_clock', 'combat_end'}:
        raise ValueError('Ice Storm terrain handoff requires an explicit approved policy')
    if type(final_elapsed_rounds) is not int or final_elapsed_rounds not in (0, 1):
        raise ValueError('Ice Storm terrain handoff requires the actual zero/one final interval')
    if combat is None or str(combat.session_id) != str(session.id):
        return []
    records = deepcopy(_records(session))
    changed, now = False, world_tick(session)
    for row in records.values():
        if (not _valid(row) or row['space'].get('session_id') != str(session.id)
                or row['space'].get('combat_id') != str(combat.id)):
            continue
        if row.get('handoff_policy'):
            if row['handoff_policy'] != policy:
                raise HTTPException(409, '冰风暴原战后期限策略不一致。')
            continue
        if not row['active']:
            continue
        row['handoff_policy'] = policy
        if policy == 'world_clock':
            row.update(clock='world_time', world_handoff_tick=now,
                world_expires_at_tick=now + 1 - final_elapsed_rounds)
        else:
            row.update(active=False, ended_on='combat_end')
        changed = True
    if changed:
        _save(session, records)
    return advance_world_ice_storm_terrain(session, combat=combat)


def advance_world_ice_storm_terrain(session, *, combat=None):
    """Advance saved absolute deadlines once, even off-map; callers own time."""
    from services.long_casting_clock_service import world_tick
    now, changed = world_tick(session), False
    records = deepcopy(_records(session))
    for row in records.values():
        if not _valid(row):
            continue
        deadline = _world_deadline(row)
        if (row.get('active') is True and deadline is not None and deadline <= now
                and row['space'].get('session_id') == str(session.id)):
            row.update(active=False, ended_on='world_time')
            changed = True
    if changed:
        _save(session, records)
    return sync_ice_storm_terrain(session, combat) if combat is not None else []


def ice_storm_terrain_at(grid_data, cell, *, z=0):
    """The shared movement predicate reads only the authoritative public mirror."""
    if isinstance(z, bool) or not isinstance(z, (int, float)):
        return False
    layers = (grid_data or {}).get(TERRAIN_OVERLAY_KEY)
    for row in layers if isinstance(layers, list) else []:
        if (isinstance(row, dict) and row.get('effect') == 'ice_storm'
                and isinstance(row.get('cells'), list) and cell in row['cells']
                and type(row.get('min_z')) in (int, float) and type(row.get('max_z')) in (int, float)
                and row['min_z'] <= z <= row['max_z']):
            return True
    return False
