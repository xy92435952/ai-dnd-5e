"""Explicit private NPC placement, including renewed rulings after invalidation."""
from copy import deepcopy
from hashlib import sha256
import json

from fastapi import HTTPException


async def known_position_ids(db, session, ledger, aliases):
    """Distinguish never-recorded NPCs from positions requiring renewal evidence."""
    from models import Module
    from services.gameplay_domain import read_gameplay_state
    from services.world_banishment_return_service import journal
    canonical = lambda identity: aliases.get(identity, identity)
    known = set()
    for row in ledger['casts'].values():
        known.update(canonical(identity) for identity in row['arena'].get('positions', {}))
        known.update(canonical(identity) for identity in row['cast']['targets'])
    physical = read_gameplay_state(session).world.physical_scene
    if physical:
        known.update(canonical(identity) for identity in physical.positions)
    saved = journal(session)
    known.update(saved.get('private_site_rulings', {}))
    for review in saved.get('site_reviews', {}).values():
        for field in ('before_geometry', 'after_geometry'):
            known.update(canonical(identity) for identity in review.get(field, {}).get('positions', {}))
    module = await db.get(Module, session.module_id) if session.module_id else None
    for scene in (module.parsed_content or {}).get('scenes', []) if module else []:
        if isinstance(scene, dict):
            known.update(canonical(identity) for identity in (scene.get('physical_space') or {}).get('entities', {}))
    return known


def stale_position_evidence(session, key, row, identity, aliases, physical):
    """Accept only an invalid original frame or its saved ruling, never new facts.

    A current physical point in another frame/height is still evidence, not a
    missing position. An invalidated, well-formed elevated point is historical
    evidence for the approved renewal rule; keep its true height in the audit.
    """
    from services.banishment_continuation_service import same_scope
    from services.banishment_return_geometry_service import occupancy_position
    from services.world_banishment_return_service import journal
    arena = row['arena']
    if arena.get('valid') is not False:
        return None
    canonical = lambda value: aliases.get(value, value)
    if physical and any(canonical(value) == identity for value in physical.positions):
        return None
    points = [point for value, point in arena.get('positions', {}).items() if canonical(value) == identity]
    evidence = None
    if points:
        if any(point != points[0] for point in points):
            return None
        evidence = {'kind': 'invalid-arena', 'source_key': key, 'position': deepcopy(points[0])}
    else:
        saved = journal(session)
        history = saved.get('private_site_ruling_history', {}).get(identity) or []
        prior = history[-1] if history else saved.get('private_site_rulings', {}).get(identity)
        if (prior and prior.get('source_key') == key and same_scope(prior.get('scope'), row['scope'])
                and all(prior.get(name) == arena.get(name) for name in ('width', 'height'))):
            evidence = {'kind': 'invalid-ruling', 'source_key': key, 'request_id': prior['request_id'],
                'position': deepcopy(prior.get('position'))}
    point = evidence and evidence['position']
    if not occupancy_position(point) or not (0 <= point['x'] < arena['width'] and 0 <= point['y'] < arena['height']):
        return None
    return evidence


def append_private_rulings(saved, internal, assigned, *, user_id, request_id):
    """Keep the v1 first record verbatim; append each explicitly renewed ruling."""
    for identity, point in assigned.items():
        previous = internal['stale_private'].get(identity)
        audit = {'rule': 'private-site-renewal-v2' if previous else 'private-site-once-v1',
            'position': deepcopy(point), 'source_key': internal['key'],
            'scope': deepcopy(internal['row']['scope']),
            'width': internal['geometry']['width'], 'height': internal['geometry']['height'],
            'host_user_id': user_id, 'request_id': request_id}
        if previous:
            audit['previous_position_evidence'] = deepcopy(previous)
        first = saved.setdefault('private_site_rulings', {})
        histories = saved.setdefault('private_site_ruling_history', {})
        history = histories.setdefault(identity, [deepcopy(first[identity])] if identity in first else [])
        history.append(audit)
        first.setdefault(identity, deepcopy(audit))


def assign_private_positions(session, internal, positions, blocked):
    """Stable server order; no model, client coordinates, request ID or dice."""
    width, height = internal['geometry']['width'], internal['geometry']['height']
    occupied = {(point['x'], point['y']) for point in positions.values()}
    available = {(x, y) for y in range(height) for x in range(width)} - blocked - occupied
    missing = sorted(internal['unplaced_private'])
    if len(available) < len(missing):
        raise HTTPException(409, '原场地无法完成这次站位裁定；请提供可靠的现场位置，原记录已保留。')
    assigned = {}
    for identity in missing:
        # Stable even after a pre-commit rollback. Committed results are saved
        # permanently and cannot be rerolled with a different request/token.
        def rank(point):
            value = [session.id, internal['key'], identity, point]
            return sha256(json.dumps(value, separators=(',', ':')).encode()).digest()
        x, y = min(available, key=rank)
        available.remove((x, y))
        assigned[identity] = {'x': x, 'y': y}
    return assigned
