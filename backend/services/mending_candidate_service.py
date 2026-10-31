"""Offer observable, currently legal breaks; never expose hidden inventories."""
from fastapi import HTTPException
from pydantic import ValidationError

from schemas.physical_damage import PhysicalDamage, MendingTarget, MendingWorldTarget
from services.character_roster import CharacterRoster
from services.gameplay_domain import read_gameplay_state
from services.mending_target_service import _items, locate_mending_target


def _breaks(raw):
    try:
        damage = PhysicalDamage.model_validate(raw)
    except ValidationError:
        return []
    return [row for row in damage.breaks if not row.repaired and (row.parts_present or row.required_part_ids) and max(row.dimensions_inches) <= 12]


def _item_identity(item):
    identity = item.get('instance_id')
    return identity if type(identity) is str and 1 <= len(identity) <= 100 else None


async def mending_candidates(db, session, caster, *, combat=None, offset=0, limit=50, range_feet=5):
    candidates = []
    party = await CharacterRoster(db, session).party()
    owners = [*party, *((session.game_state or {}).get('enemies') or [])]
    for owner in owners:
        enemy = isinstance(owner, dict)
        identity = str(owner.get('id')) if enemy else str(owner.id)
        if identity != str(caster.id):
            from services.combat_fear_service import can_see_fear_source
            from services.banishment_world_service import present_in_scene
            if not present_in_scene(owner, session):
                continue
            scene = read_gameplay_state(session).world.physical_scene
            positions = (combat.entity_positions or {}) if combat else (
                {key: value.model_dump() for key, value in scene.positions.items()} if scene else {})
            grid = (combat.grid_data or {}) if combat else (scene.grid_data if scene else {})
            start, end = positions.get(str(caster.id)), positions.get(identity)
            if not start or not end or not can_see_fear_source(caster, owner, start, end, grid):
                continue
        equipment = owner.get('equipment', {}) if enemy else owner.equipment or {}
        for bucket, _, item in _items(equipment or {}):
            if not _item_identity(item):
                continue
            if identity != str(caster.id) and not (item.get('held') is True or item.get('exposed') is True
                    or bucket in ('armor', 'shield', 'weapons') and item.get('equipped') is not False):
                continue
            for fracture in _breaks(item.get('physical_damage')):
                candidates.append(MendingTarget(item_id=item['instance_id'], break_id=fracture.id))
    for entry in (session.game_state or {}).get('ground_items') or []:
        item = entry.get('item') or {}
        if entry.get('status') == 'available' and _item_identity(item):
            for fracture in _breaks(item.get('physical_damage')):
                candidates.append(MendingTarget(item_id=item['instance_id'], break_id=fracture.id))
    for entity in read_gameplay_state(session).world.entities.values():
        if entity.visibility.scope != 'party' and not (
                entity.visibility.scope == 'characters' and str(caster.id) in entity.visibility.character_ids):
            continue
        for fracture in _breaks(entity.physical_damage):
            candidates.append(MendingWorldTarget(kind='world', entity_id=entity.id, break_id=fracture.id))
    visible, seen = [], set()
    for target in candidates:
        key = target.model_dump_json()
        if key in seen:
            continue
        seen.add(key)
        try:
            located = await locate_mending_target(db, session, caster, target, range_feet=range_feet)
        except HTTPException as exc:
            if exc.status_code not in (400, 409):
                raise
            continue
        visible.append({'target': target, 'name': located.name, 'description': located.fracture.description})
    visible.sort(key=lambda row: (row['name'], row['target'].model_dump_json()))
    return visible[offset:offset + limit], offset + limit if len(visible) > offset + limit else None
