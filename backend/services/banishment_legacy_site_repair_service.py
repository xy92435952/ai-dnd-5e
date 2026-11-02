"""Host-confirmed archival of anonymous, invalid old return-site occupancy.

No identity is inferred. Live physical evidence and already identifiable actors
remain subject to ordinary occupancy validation. History is append-only per cast.
"""
from copy import deepcopy


def unidentified_positions(row, known):
    return {identity: deepcopy(point) for identity, point in row['arena'].get('positions', {}).items()
        if identity not in known}


def repairable_positions(session, key, row, known):
    from services.gameplay_domain import read_gameplay_state
    from services.world_banishment_return_service import journal
    unknown = unidentified_positions(row, known)
    if not unknown or row['arena'].get('valid') is not False:
        return {}
    if key in journal(session).get('legacy_site_repairs', {}):
        return {}  # One explicit repair for this original cast, not a reset tool.
    physical = read_gameplay_state(session).world.physical_scene
    if physical and set(unknown).intersection(physical.positions):
        return {}  # A live coordinate is not an anonymous historical remnant.
    return unknown


def append_repair(saved, internal, *, user_id, request_id):
    if not internal['legacy_unknown']:
        return
    saved.setdefault('legacy_site_repairs', {}).setdefault(internal['key'], {
        'rule': 'anonymous-occupancy-archive-v1',
        'source_key': internal['key'], 'scope': deepcopy(internal['row']['scope']),
        'host_user_id': user_id, 'request_id': request_id,
        'unknown_positions': deepcopy(internal['legacy_unknown']),
        'before_geometry': deepcopy(internal['row']['arena']),
    })
