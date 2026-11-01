"""Short-lived contact evidence belonging to one paid, private spell instance."""
from dataclasses import dataclass, field
from hashlib import sha256
import json

from schemas.physical_damage import CastingContact


@dataclass
class ContactContext:
    known: list[CastingContact] = field(default_factory=list)
    captured: list[CastingContact] | None = None

    def contains(self, contact):
        return contact is not None and contact in self.known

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
