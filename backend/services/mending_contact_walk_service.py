"""Carry established touch along actual ground steps; never discover a target.

Project adjudication: an inspected/actively touched stationary object remains
in contact while its caster walks within unobstructed reach at every step.
Jumping, forced movement and a separately moving holder use forget-only events.
Call only after movement resolution, with the executed path, in its transaction.
"""
from pydantic import ValidationError
from schemas.physical_damage import TouchPosition
from services.combat_held_item_service import _reachable
from services.gameplay_domain import read_gameplay_state, write_gameplay_state


def _point(value):
    if not isinstance(value, dict):
        return None
    try:
        return TouchPosition.model_validate({key: value[key] for key in ('x', 'y', 'z') if key in value})
    except ValidationError:
        return None


def walk_contacts(session, *, actor_id, before, after, grid, path, state=None):
    """Persist relocation or loss together with an optional exploration scene.

    Each replacement is tied to an existing old contact by write_gameplay_state.
    Stale execution copies cannot resurrect either an old or a relocated contact.
    """
    if state is None:
        raw = ((session.game_state or {}).get('gameplay') or {}).get('adjudication') or {}
        if not raw.get('mending_contacts') and not any(row.get('phase') in {'casting', 'ready'}
                and (row.get('execution') or {}).get('contacts') for row in raw.get('long_castings', {}).values()):
            return
        state = read_gameplay_state(session)
    before, after = before or {}, after or {}
    moved = {str(key) for key in before.keys() | after.keys()
        if _point(before.get(key)) != _point(after.get(key))}
    origin, end = _point(before.get(actor_id)), _point(after.get(actor_id))
    steps = [_point(point) for point in path]
    if steps and any(step != origin for step in steps):
        moved.add(actor_id)  # A closed executed path still left its origin.
    valid = bool(origin and end and steps and steps[-1] == end)
    previous = origin
    for step in steps:
        if not previous or not step or step.z != previous.z or max(abs(step.x - previous.x), abs(step.y - previous.y)) != 1:
            valid = False
        elif not _reachable(grid, previous.model_dump(), step.model_dump()):
            valid = False
        previous = step
    relocations = {}
    def update(actor, contacts):
        result = []
        for contact in contacts:
            if actor not in moved and contact.holder_id not in moved:
                result.append(contact)
                continue
            if (actor != actor_id or not valid or contact.holder_id in moved
                    or contact.origin != origin):
                continue
            holder = _point(before.get(contact.holder_id))
            if holder is not None and holder != contact.destination:
                continue
            destination = contact.destination.model_dump()
            if not all(abs(point.z - contact.destination.z) <= 5
                    and _reachable(grid, point.model_dump(), destination) for point in [origin, *steps]):
                continue
            relocated = contact.model_copy(update={'origin': end})
            result.append(relocated)
            relocations.setdefault(actor, []).append((contact, relocated))
        return result
    for actor, row in list(state.adjudication.mending_contacts.items()):
        row.contacts = update(actor, row.contacts)
        if not row.contacts:
            del state.adjudication.mending_contacts[actor]
    for row in state.adjudication.long_castings.values():
        if row.phase in {'casting', 'ready'} and row.execution:
            row.execution.contacts = update(row.caster_id, row.execution.contacts)
    write_gameplay_state(session, state, contact_relocations=relocations)
