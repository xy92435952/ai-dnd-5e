"""Private bystander positions complement the real new encounter's participants."""
from copy import deepcopy

from fastapi import HTTPException

from services.banishment_return_geometry_service import occupancy_position, occupancy_copy, merge_return_terrain

UNKNOWN = '原返场现场仍有无法核实的占位，请先取得可靠的场景位置再进入新遭遇；原记录已保留。'


def retain_legacy_site_identities(session):
    """Preserve proven old roster identities in the encounter-start transaction.

    The closed clock ties the outgoing roster to the original encounter. A
    later roster may reuse a raw actor ID, so it cannot repair an older arena.
    Identity recovery never establishes that the saved coordinates are current.
    """
    from services.banishment_continuation_service import LEDGER, records, _save
    from services.gameplay_domain import read_gameplay_state
    from services.stoneskin_presence_service import explicit_world_npc_id
    if not (session.game_state or {}).get(LEDGER):
        return
    state = read_gameplay_state(session)
    clock = state.adjudication.combat_clock
    if clock is None or not clock.closed:
        return
    roster = (session.game_state or {}).get('enemies') or []
    identities = {}
    for actor in roster:
        raw = str(actor.get('id') or '')
        if (not raw or raw in state.world.entities
                or sum(str(other.get('id') or '') == raw for other in roster) != 1):
            continue
        if identity := explicit_world_npc_id(state, actor, roster):
            identities[raw] = identity
    if not identities:
        return
    ledger = records(session)
    for row in ledger['casts'].values():
        if row['phase'] not in {'active', 'return_pending'} or row['combat_id'] != clock.combat_id:
            continue
        arena = row.get('arena') or {}
        original = arena.get('positions')
        if not isinstance(original, dict):
            continue
        positions = {}
        for raw, point in original.items():
            identity = identities.get(raw, raw)
            if identity in positions and positions[identity] != point:
                break  # Keep contradictory evidence intact, including raw IDs.
            positions[identity] = point
        else:
            arena['positions'] = positions
            if isinstance(arena.get('outside'), list):
                arena['outside'] = [identities.get(raw, raw) for raw in arena['outside']]
    _save(session, ledger)


def aliases(session, ledger, roster):
    from services.gameplay_domain import read_gameplay_state
    from services.stoneskin_presence_service import explicit_world_npc_id
    state = read_gameplay_state(session)
    result = {identity: entry.get('world_entity_id') or identity for identity, entry in ledger['actors'].items()}
    for group in [(session.game_state or {}).get('enemies') or [], roster]:
        for actor in group:
            if identity := explicit_world_npc_id(state, actor, group):
                result[str(actor['id'])] = identity
    return result


def canonical_positions(positions, identities):
    result = {}
    for identity, point in positions.items():
        if not occupancy_position(point):
            raise HTTPException(409, UNKNOWN)
        identity = identities.get(identity, identity)
        point = occupancy_copy(point)
        if identity in result and result[identity] != point:
            raise HTTPException(409, UNKNOWN)
        result[identity] = point
    return result


def reservations(session, row, ledger, actors, roster, participants, *, use_physical=False):
    from services.banishment_continuation_service import same_scope
    from services.banishment_world_service import present_in_scene, AWAY
    from services.gameplay_domain import read_gameplay_state
    from services.banishment_reentry_geometry_service import original_frame
    arena = original_frame(row)
    world = read_gameplay_state(session).world
    identities = aliases(session, ledger, roster)
    canonical = lambda identity: identities.get(identity, identity)
    participating = {canonical(identity) for identity in participants}
    physical = world.physical_scene if use_physical else None
    if physical and not same_scope({'scene': physical.scene, 'location_id': physical.location_id,
            'plane': physical.plane}, row['scope']):
        physical = None
    proof = arena.get('positions', {}) if arena.get('valid') else {}
    outside = {canonical(identity) for identity in arena.get('outside', [])} if arena.get('valid') else set()
    grid = deepcopy(arena['grid_data'])
    physical_positions = {}
    if physical:
        physical_positions = {key: point.model_dump() for key, point in physical.positions.items()}
        matches = (physical.width, physical.height) == (arena['width'], arena['height'])
        proof, outside = (physical_positions if matches else {}), set()
        if matches:
            grid = merge_return_terrain(grid, physical.grid_data)
    required = {canonical(key) for key in [*arena.get('positions', {}), *physical_positions]}
    absent = set()
    for identity, actor in actors.items():
        (required if present_in_scene(actor, session) else absent).add(canonical(identity))
    for identity, entity in world.entities.items():
        if (entity.location_id != row['scope']['location_id'] or entity.state.get('present') is False
                or entity.state.get('departed') or entity.state.get('banishment_status') in AWAY
                or entity.state.get('current_plane', row['scope']['plane']) != row['scope']['plane']):
            absent.add(identity)
        elif entity.kind == 'npc':
            required.add(identity)
    required.difference_update(absent | participating | outside)
    # Do not inspect obsolete coordinates of actual new participants. Their
    # positions come from this encounter's authoritative formation/movement.
    proof = canonical_positions({key: point for key, point in proof.items() if canonical(key) in required}, identities)
    if not required.issubset(proof) or any(not (0 <= point['x'] < arena['width'] and 0 <= point['y'] < arena['height'])
            for point in proof.values()):
        raise HTTPException(409, UNKNOWN)
    return {'positions': proof, 'outside': sorted(outside - participating - absent), 'grid_data': grid}


async def prepare_reentry_sites(db, session, characters, enemies):
    from services.banishment_continuation_service import records, _world_actors
    from services.banishment_reentry_service import pending_here
    from services.banishment_world_service import present_in_scene
    selected = pending_here(session)
    if not selected:
        return {}
    ledger = records(session)
    actors, _ = await _world_actors(db, session, ledger, readonly=True)
    actors.update({str(character.id): character for character in characters})
    actors.update({str(actor['id']): actor for actor in enemies})
    participants = {str(character.id) for character in characters if present_in_scene(character, session)}
    participants.update(str(actor['id']) for actor in enemies if present_in_scene(actor, session))
    result, all_positions = {}, {}
    for key, row in selected.items():
        site = reservations(session, row, ledger, actors, enemies, participants, use_physical=True)
        for identity, point in site['positions'].items():
            if identity in all_positions and all_positions[identity] != point:
                raise HTTPException(409, UNKNOWN)
            all_positions[identity] = point
        result[key] = site
    return result


def return_positions(session, combat, cast, actors, positions):
    key = cast.get('world_origin_record_id')
    if not key:
        return positions
    from services.banishment_continuation_service import records
    ledger = records(session)
    row = ledger['casts'].get(key)
    if not row or row.get('combat_owner') != str(combat.id):
        raise HTTPException(409, '原返场现场的归属已改变，请恢复原请求。')
    roster = (session.game_state or {}).get('enemies') or []
    try:
        site = reservations(session, row, ledger, actors, roster, positions)
        return {**site['positions'], **canonical_positions(positions, aliases(session, ledger, roster))}
    except HTTPException as error:
        if error.detail != UNKNOWN:
            raise
        return None  # End the source, retaining an unresolved return, never guess.
