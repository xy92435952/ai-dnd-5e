"""Forget tactile evidence at authoritative mutations, inside their transaction.

Checking only the final snapshot misses an excursion or a transfer followed by
its reversal. These hooks never grant contact, spend resources or commit.
"""


def _forget(session, predicate):
    if session is None:
        return
    raw = ((session.game_state or {}).get('gameplay') or {}).get('adjudication') or {}
    if not raw.get('mending_contacts') and not any(
            row.get('phase') in {'casting', 'ready'} and (row.get('execution') or {}).get('contacts')
            for row in raw.get('long_castings', {}).values()):
        return
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    state = read_gameplay_state(session)
    changed = False
    for actor, row in list(state.adjudication.mending_contacts.items()):
        kept = [contact for contact in row.contacts if not predicate(actor, contact, state)]
        changed |= kept != row.contacts
        row.contacts = kept
        if not kept:
            del state.adjudication.mending_contacts[actor]
    for row in state.adjudication.long_castings.values():
        if row.phase in {'casting', 'ready'} and row.execution:
            kept = [contact for contact in row.execution.contacts if not predicate(row.caster_id, contact, state)]
            changed |= kept != row.execution.contacts
            row.execution.contacts = kept
    if changed:
        write_gameplay_state(session, state)


def forget_displaced_contacts(session, before, after):
    before, after = before or {}, after or {}
    # z=0 and an omitted z describe the same location in legacy combat saves.
    def position(value):
        return (value.get('x'), value.get('y'), value.get('z', 0)) if isinstance(value, dict) else value
    moved = {str(key) for key in before.keys() | after.keys()
        if position(before.get(key)) != position(after.get(key))}
    if moved:
        _forget(session, lambda actor, contact, state: actor in moved or contact.holder_id in moved)


def item_identities(item):
    """Include the physically attached holy symbol when a shield changes hands."""
    if not isinstance(item, dict):
        return set()
    identity = item.get('instance_id')
    return ({str(identity)} if identity else set()) | item_identities(item.get('holy_symbol'))


def equipment_identities(equipment):
    equipment = equipment or {}
    identities = item_identities(equipment.get('shield'))
    for category in ('weapons', 'armor', 'gear'):
        for item in equipment.get(category, []):
            identities |= item_identities(item)
    return identities


def forget_removed_equipment_contacts(session, before, after):
    forget_item_contacts(session, equipment_identities(before) - equipment_identities(after))


def forget_relocated_equipment_contacts(session, before, after):
    """Equipment placement changes, not gold, charges or list ordering."""
    def placements(equipment):
        found = {}
        def add(item, category, parent=None):
            if not isinstance(item, dict):
                return
            identity = item.get('instance_id')
            # Match occupied_hands and the existing legacy shield convention.
            equipped = item.get('equipped') is not False if category == 'shield' else bool(item.get('equipped'))
            if identity:
                found[str(identity)] = (category, parent, bool(item.get('held')),
                    equipped, bool(item.get('worn_visible')))
            if item.get('holy_symbol'):
                add(item['holy_symbol'], 'holy_symbol', (identity, equipped))
        equipment = equipment or {}
        add(equipment.get('shield'), 'shield')
        for category in ('weapons', 'armor', 'gear'):
            for item in equipment.get(category, []):
                add(item, category)
        return found
    old, new = placements(before), placements(after)
    forget_item_contacts(session, {identity for identity, place in old.items() if new.get(identity) != place})


def forget_item_contacts(session, identities):
    identities = set(identities)
    if not identities:
        return
    def affected(actor, contact, state):
        if contact.target_key in {'item:' + identity for identity in identities}:
            return True
        # A detached fragment's touch evidence uses its world entity identity.
        if contact.target_key.startswith('part:'):
            entity = state.world.entities.get(contact.target_key[5:])
            return bool(entity and entity.physical_part and entity.physical_part.item_id in identities)
        return False
    _forget(session, affected)
