"""Explicit house rule for a private NPC whose position has never been recorded."""
from hashlib import sha256
import json

from fastapi import HTTPException


async def known_position_ids(db, session, ledger, aliases):
    """History prevents a fresh ruling from replacing lost or stale coordinates."""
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
