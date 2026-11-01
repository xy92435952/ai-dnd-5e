"""Short-lived contact evidence belonging to one paid, private spell instance."""
from dataclasses import dataclass, field
from hashlib import sha256
import json

from schemas.physical_damage import CastingContact, TouchPosition


@dataclass
class ContactContext:
    known: list[CastingContact] = field(default_factory=list)
    captured: list[CastingContact] | None = None
    # Only an explicit, paid tactile search supplies this server-resolved cell.
    probing: TouchPosition | None = None

    def contains(self, contact):
        return contact is not None and (contact in self.known or self.probes(contact))

    def probes(self, contact):
        return contact is not None and self.probing is not None and (
            contact.destination.x, contact.destination.y) == (self.probing.x, self.probing.y
            ) and abs(contact.destination.z - self.probing.z) <= 5

    def remember(self, contact):
        if contact is not None and self.captured is not None and contact not in self.captured:
            self.captured.append(contact)


def contact_at(session, caster, *, key, holder_id, combat_id, origin, destination):
    from services.world_state_service import current_location_id
    from services.weapon_bond_service import plane_of
    if key is None:
        return None
    # Scope is a session/actor/scene/plane/encounter, never just two coordinates.
    frame = [str(session.id), str(caster.id), session.current_scene, current_location_id(session),
             plane_of(caster, session), str(combat_id) if combat_id else None]
    return CastingContact(target_key=key, holder_id=holder_id,
        frame=sha256(json.dumps(frame, ensure_ascii=False).encode()).hexdigest(),
        origin=origin, destination=destination)


def for_execution(execution):
    return ContactContext(known=execution.contacts if execution.version >= 5 else [])


def preparation_context(session, caster, target):
    from services.gameplay_domain import read_gameplay_state
    row = read_gameplay_state(session).adjudication.mending_contacts.get(str(caster.id))
    return ContactContext(known=row.contacts if row and (row.purpose == 'search' or row.target == target) else [])


def invalidate_geometry_contacts(previous, current, *, contact_grant_actor=None, contact_relocations=None):
    """Every trusted exploration write forgets a displaced contact permanently."""
    relocations = contact_relocations or {}
    def retained(actor, contact, old_contacts):
        return contact in old_contacts or any(old in old_contacts and new == contact
            for old, new in relocations.get(actor, []))
    # A continuation may still hold an older record while a world event writes
    # new state. It must not restore contact that a preceding write invalidated.
    for actor, row in list(current.adjudication.mending_contacts.items()):
        if actor == contact_grant_actor:
            continue  # Only an explicit, validated touch action grants evidence.
        old = previous.adjudication.mending_contacts.get(actor)
        row.contacts = [contact for contact in row.contacts
            if old and old.purpose == row.purpose and old.target == row.target and old.target_snapshot == row.target_snapshot
            and retained(actor, contact, old.contacts)]
        if not row.contacts:
            del current.adjudication.mending_contacts[actor]
    for identity, record in current.adjudication.long_castings.items():
        old = previous.adjudication.long_castings.get(identity)
        if record.execution and old and old.execution and old.execution.version >= 5:
            record.execution.contacts = [row for row in record.execution.contacts
                if retained(record.caster_id, row, old.execution.contacts)]
    before, after = previous.world.physical_scene, current.world.physical_scene
    def access(entity):
        if entity is None:
            return None
        return (entity.location_id, entity.visibility, entity.physical_part, entity.physical_creature,
            {key: entity.state.get(key) for key in ('present', 'departed', 'banishment_status',
                'current_plane', 'hidden', 'visible', 'inaccessible')})
    changed_entities = {key for key in previous.world.entities.keys() | current.world.entities.keys()
        if access(previous.world.entities.get(key)) != access(current.world.entities.get(key))}
    if before == after and not changed_entities:
        return
    scope_changed = before != after and (not before or not after or (
        before.scene, before.location_id, before.plane) != (after.scene, after.location_id, after.plane)
    )
    moved = set() if scope_changed or not before or not after else {key for key in before.positions.keys() | after.positions.keys()
        if before.positions.get(key) != after.positions.get(key)}
    from services.combat_held_item_service import _reachable
    def keep(actor, contacts):
        return [row for row in contacts if not scope_changed and (actor not in moved
            or any(new == row for _, new in relocations.get(actor, [])))
            and row.holder_id not in moved | changed_entities
            and row.target_key not in {prefix + key for key in changed_entities for prefix in ('world:', 'part:')}
            and (not after or before == after or _reachable(after.grid_data,
                row.origin.model_dump(), row.destination.model_dump()))]
    for actor, row in list(current.adjudication.mending_contacts.items()):
        row.contacts = keep(actor, row.contacts)
        if not row.contacts:
            del current.adjudication.mending_contacts[actor]
    for row in current.adjudication.long_castings.values():
        if row.phase in {'casting', 'ready'} and row.execution:
            row.execution.contacts = keep(row.caster_id, row.execution.contacts)


async def sync_contacts(db, session):
    """Forget changed holders/permissions/combat positions before any revision.

    Do not grant contact from a read or re-acquire it merely because sight returns.
    This runs on the outer command transaction, so rollback restores the evidence.
    """
    raw = ((session.game_state or {}).get('gameplay') or {}).get('adjudication') or {}
    if not raw.get('mending_contacts') and not any(
            row.get('phase') in {'casting', 'ready'} and (row.get('execution') or {}).get('contacts')
            for row in raw.get('long_castings', {}).values()):
        return False
    from models import Character
    from fastapi import HTTPException
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    from services.mending_target_service import locate_mending_target
    state = read_gameplay_state(session)
    rows = [(actor, row) for actor, row in state.adjudication.mending_contacts.items()]
    rows += [(row.caster_id, row.execution) for row in state.adjudication.long_castings.values()
        if row.phase in {'casting', 'ready'} and row.execution and row.execution.contacts]
    changed = False
    for actor_id, row in rows:
        actor = await db.get(Character, actor_id)
        current = ContactContext(known=row.contacts, captured=[])
        try:
            if actor is None:
                raise HTTPException(409)
            if getattr(row, 'purpose', None) == 'search':
                from services.mending_target_service import locate_contact_object
                for contact in row.contacts:
                    try:
                        await locate_contact_object(db, session, actor, contact.target_key, contact_context=current)
                    except HTTPException as exc:
                        if exc.status_code not in (400, 409):
                            raise
            else:
                await locate_mending_target(db, session, actor, row.target, contact_context=current)
            kept = [contact for contact in row.contacts if contact in current.captured]
        except HTTPException as exc:
            if exc.status_code not in (400, 409):
                raise
            kept = []
        if kept != row.contacts:
            row.contacts, changed = kept, True
    for actor, row in list(state.adjudication.mending_contacts.items()):
        if not row.contacts:
            del state.adjudication.mending_contacts[actor]
            changed = True
    if changed:
        write_gameplay_state(session, state)
    return changed
