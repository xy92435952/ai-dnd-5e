"""Resolve a physical break by stable identity and write only that break.

Only trusted inventory/world state supplies geometry, accessibility and damage.
Targets may move between holders; a saved inventory index is never authority.
"""
from copy import deepcopy
from dataclasses import dataclass

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from models import Character, CombatState
from schemas.physical_damage import MendingWorldTarget, PhysicalDamage, TouchPosition
from services.banishment_world_service import present_in_scene, AWAY
from services.combat_held_item_service import _reachable
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.weapon_bond_service import plane_of, WORLD_WEAPONS
from services.combat_thrown_recovery_service import THROWN_RECOVERY_POOL_KEY
from services.world_state_service import current_location_id


def unavailable():
    # Do not disclose a hidden owner, room, object name or damage details.
    raise HTTPException(409, '无法确认所选实物的唯一位置、可用破损或触及条件，请重新选择。')


def _items(equipment):
    for bucket in ('gear', 'weapons', 'armor'):
        entries = equipment.get(bucket) or []
        for index, item in enumerate(entries if isinstance(entries, list) else []):
            if isinstance(item, dict):
                yield bucket, index, item
    for bucket in ('armor', 'shield'):
        if isinstance(equipment.get(bucket), dict):
            yield bucket, None, equipment[bucket]


def _nodes(item):
    """Only the supported physical attachment, not arbitrary JSON containers."""
    if not isinstance(item, dict):
        return
    yield None, item
    if isinstance(item.get('holy_symbol'), dict):
        yield 'holy_symbol', item['holy_symbol']


def _physical_items(equipment):
    for bucket, index, root in _items(equipment):
        for nested, item in _nodes(root):
            yield bucket, index, nested, item, root


def _exposed(bucket, root):
    return (root.get('held') is True or root.get('exposed') is True
            or bucket in ('armor', 'shield', 'weapons') and root.get('equipped') is not False)


def _validate_attachment(root, nested):
    # One child cannot identify which member of a stack of shields is repaired.
    if nested and (type(root.get('quantity', 1)) is not int or root.get('quantity', 1) != 1):
        unavailable()


def _perception_source(*objects, owner=None):
    """Authored concealment stays private; invisibility may be perceived by senses.

    This is discovery of an external break, not a sight component for Mending.
    Own inventory has a separate physical-access path and needs no sight.
    """
    conditions = list((owner.get('conditions') if isinstance(owner, dict)
                       else getattr(owner, 'conditions', None)) or [])
    for item in objects:
        if (item.get('hidden') is True or item.get('visible') is False
                or item.get('inaccessible') is True):
            unavailable()
        if item.get('invisible') is True:
            conditions.append('invisible')
    hidden_owner = bool(owner and (owner.get('hidden') if isinstance(owner, dict) else getattr(owner, 'hidden', False)))
    return {'conditions': conditions, 'hidden': hidden_owner}


def _world_perception(entity, caster, *, owner=None):
    if not (entity.visibility.scope == 'party' or entity.visibility.scope == 'characters'
            and str(caster.id) in entity.visibility.character_ids):
        unavailable()
    return _perception_source(entity.state, owner=owner)


@dataclass
class LocatedObject:
    name: str


@dataclass
class LocatedBreak:
    name: str
    damage: PhysicalDamage
    fracture: object
    owner: object = None
    bucket: str | None = None
    index: int | None = None
    pool: str | None = None
    world_id: str | None = None
    nested: str | None = None

    def repair(self, session):
        self.fracture.repaired = True
        damage = self.damage.model_dump(mode='json')
        if self.world_id:
            state = read_gameplay_state(session)
            state.world.entities[self.world_id].physical_damage = self.damage
            write_gameplay_state(session, state)
        elif self.pool:
            state = deepcopy(session.game_state or {})
            entries = state[self.pool]['items'] if self.pool == THROWN_RECOVERY_POOL_KEY else state[self.pool]
            item = entries[self.index]['item']
            if self.nested:
                item = item[self.nested]
            item['physical_damage'] = damage
            session.game_state = state
            flag_modified(session, 'game_state')
        else:
            equipment = deepcopy(self.owner.get('equipment', {}) if isinstance(self.owner, dict) else self.owner.equipment)
            item = equipment[self.bucket] if self.index is None else equipment[self.bucket][self.index]
            if self.nested:
                item = item[self.nested]
            item['physical_damage'] = damage
            if isinstance(self.owner, dict):
                enemies = deepcopy((session.game_state or {}).get('enemies') or [])
                matches = [row for row in enemies if row.get('id') == self.owner.get('id')]
                if len(matches) != 1:
                    unavailable()
                matches[0]['equipment'] = equipment
                session.game_state = {**(session.game_state or {}), 'enemies': enemies}
                flag_modified(session, 'game_state')
            else:
                self.owner.equipment = equipment
                flag_modified(self.owner, 'equipment')


def _fracture(raw, break_id):
    try:
        damage = PhysicalDamage.model_validate(raw)
    except ValidationError:
        unavailable()
    fracture = next((row for row in damage.breaks if row.id == break_id), None)
    if fracture is None or fracture.repaired:
        unavailable()
    if max(fracture.dimensions_inches) > 12 or not (fracture.parts_present or fracture.required_part_ids):
        raise HTTPException(400, '修复术只能修复各方向均不超过1尺、所需部分齐全的一处破损。')
    return damage, fracture


async def _touch(db, session, caster, entity_id, *, ground=None, range_feet=5, perceived_source=None,
                 contact_context=None, contact_key=None):
    combat_id = None
    if session.combat_active:
        battles = list((await db.scalars(select(CombatState).where(CombatState.session_id == session.id))).all())
        if len(battles) != 1:
            unavailable()
        combat = battles[0]
        combat_id = combat.id
        positions, grid = combat.entity_positions or {}, combat.grid_data or {}
        if ground is not None:
            if ground.get('combat_id') != str(combat.id):
                unavailable()
            end = ground.get('position')
        else:
            end = positions.get(entity_id)
    else:
        scene = read_gameplay_state(session).world.physical_scene
        if scene is None or (scene.scene, scene.location_id, scene.plane) != (
                session.current_scene, current_location_id(session), plane_of(caster, session)):
            unavailable()
        positions = {key: value.model_dump() for key, value in scene.positions.items()}
        grid, end = scene.grid_data, positions.get(entity_id)
    try:
        start = TouchPosition.model_validate(positions.get(str(caster.id)))
        end = TouchPosition.model_validate(end)
    except ValidationError:
        unavailable()
    # Five-foot grid, including diagonals, plus explicit elevation when recorded.
    if range_feet not in (5, 30):
        raise ValueError('Unreviewed Mending range')
    if abs(start.z - end.z) > range_feet:
        unavailable()
    if range_feet == 5:
        if not _reachable(grid, start.model_dump(), end.model_dump()):
            unavailable()
    else:
        dx, dy = end.x - start.x, end.y - start.y
        steps = max(abs(dx), abs(dy))
        if steps * 5 > range_feet:
            unavailable()
        # Keep the existing five-foot grid and closed-corner/total-cover rules.
        path = [{'x': start.x + round(dx*i/steps), 'y': start.y + round(dy*i/steps)}
            for i in range(steps + 1)] if steps else [start.model_dump()]
        if any(not _reachable(grid, a, b) for a, b in zip(path, path[1:])) or not _reachable(grid, path[-1], path[-1]):
            unavailable()
    if perceived_source is not None:
        if contact_context and contact_context.probing is not None:
            from services.dnd_rules import normalize_conditions
            if perceived_source.get('hidden') or 'hidden' in normalize_conditions(perceived_source.get('conditions') or []):
                unavailable()
        from services.mending_contact_service import contact_at
        contact = contact_at(session, caster, key=contact_key, holder_id=entity_id,
            combat_id=combat_id, origin=start, destination=end) if range_feet == 5 else None
        from services.combat_fear_service import can_see_fear_source, _sense_range
        # The shared sensory predicate is planar. Do not extend a short sense
        # vertically when this target has an explicit elevation (e.g. Distant).
        distance = max(abs(start.x - end.x) * 5, abs(start.y - end.y) * 5, abs(start.z - end.z))
        senses = {kind: reach if (reach := _sense_range(caster, kind)) >= distance else 0
                  for kind in ('blindsight', 'truesight', 'darkvision')}
        observer = {'conditions': caster.conditions or [], 'senses': senses}
        perceived = can_see_fear_source(observer, perceived_source, start.model_dump(), end.model_dump(), grid)
        if not perceived and not (contact_context and contact_context.contains(contact)):
            unavailable()
        if contact_context:
            contact_context.remember(contact)


async def _world(db, session, caster, target, require_touch, range_feet, contact_context, *, physical_only=False):
    state = read_gameplay_state(session)
    entity = state.world.entities.get(target.entity_id)
    if entity is None or entity.id != target.entity_id or entity.kind not in ('object', 'npc'):
        unavailable()
    visible = entity.visibility.scope == 'party' or (
        entity.visibility.scope == 'characters' and str(caster.id) in entity.visibility.character_ids)
    if not visible or entity.kind == 'npc' and entity.state.get('creature_type') not in ('construct', '构装体'):
        unavailable()
    from services.construct_body_service import linked_constructs
    enemies = (session.game_state or {}).get('enemies') or []
    linked = linked_constructs(entity.id, enemies)
    if len(linked) > 1 or any(row.get('physical_damage') is not None for row in linked):
        unavailable()
    if entity.physical_creature and linked and entity.physical_creature.actor_id != str(linked[0].get('id')):
        unavailable()
    if entity.physical_creature:
        actors = [row for row in enemies if str(row.get('id')) == entity.physical_creature.actor_id]
        if len(actors) > 1 or any(row.get('physical_entity_id') != entity.id for row in actors):
            unavailable()
    if require_touch:
        if (entity.location_id != current_location_id(session)
                or entity.state.get('present') is False or entity.state.get('departed') is True
                or entity.state.get('banishment_status') in AWAY
                or entity.state.get('current_plane', plane_of(None, session)) != plane_of(caster, session)
                or entity.state.get('inaccessible') is True):
            unavailable()
        # Only an explicit world identity can connect an encounter construct.
        # Names and shared monster templates cannot disambiguate instances.
        identity = entity.id
        if linked:
            enemy = linked[0]
            if not present_in_scene(enemy, session) or enemy.get('physical_damage') is not None:
                # A separate encounter damage ledger would have two authorities.
                unavailable()
            if entity.physical_creature:
                kind = enemy.get('type') or enemy.get('creature_type')
                if not isinstance(kind, str) or kind.strip().lower() not in {'construct','构装体'}:
                    unavailable()
            if session.combat_active:
                identity = str(enemy.get('id'))
        elif entity.physical_creature and session.combat_active:
            unavailable()
        await _touch(db, session, caster, identity, range_feet=range_feet,
            perceived_source=_world_perception(entity, caster, owner=linked[0] if linked else None),
            contact_context=contact_context, contact_key=f'world:{entity.id}')
    # Never answer a hidden target's break-size/material question before access.
    if physical_only:
        return LocatedObject(entity.name)
    damage, fracture = _fracture(entity.physical_damage, target.break_id)
    return LocatedBreak(entity.name, damage, fracture, world_id=entity.id)


async def locate_mending_target(db, session, caster, target, *, require_touch=True, range_feet=5, contact_context=None):
    located = await _locate_target(db, session, caster, target, require_touch=require_touch, range_feet=range_feet,
        contact_context=contact_context)
    if located.fracture.required_part_ids:
        from services.mending_part_service import resolve_parts
        await resolve_parts(db, session, caster, target, located.fracture.required_part_ids,
            require_touch=require_touch, range_feet=range_feet, contact_context=contact_context)
    return located


async def _locate_target(db, session, caster, target, *, require_touch=True, range_feet=5, contact_context=None,
                         physical_only=False):
    if isinstance(target, MendingWorldTarget):
        return await _world(db, session, caster, target, require_touch, range_feet, contact_context)
    party = list((await db.scalars(select(Character).where(Character.session_id == session.id))).all())
    state = session.game_state or {}
    found = []
    for owner in [*party, *(state.get('enemies') or [])]:
        equipment = owner.get('equipment', {}) if isinstance(owner, dict) else owner.equipment or {}
        for bucket, index, nested, item, root in _physical_items(equipment or {}):
            if item.get('instance_id') == target.item_id:
                found.append((item, owner, bucket, index, None, None, nested, root))
    for pool in ('ground_items', WORLD_WEAPONS, THROWN_RECOVERY_POOL_KEY):
        entries = (state.get(pool) or {}).get('items', []) if pool == THROWN_RECOVERY_POOL_KEY else state.get(pool) or []
        for index, entry in enumerate(entries):
            root = entry.get('item') or {}
            for nested, item in _nodes(root):
                if entry.get('status') == 'available' and item.get('instance_id') == target.item_id:
                    found.append((item, None, None, index, pool, entry, nested, root))
    if len(found) != 1:
        unavailable()
    item, owner, bucket, index, pool, entry, nested, root = found[0]
    _validate_attachment(root, nested)
    if type(item.get('quantity', 1)) is not int or item.get('quantity', 1) != 1:
        unavailable()
    if require_touch:
        if item.get('inaccessible') is True or root.get('inaccessible') is True:
            unavailable()
        if owner is not None:
            identity = str(owner.get('id')) if isinstance(owner, dict) else str(owner.id)
            if not present_in_scene(owner, session):
                unavailable()
            if identity != str(caster.id):
                if not _exposed(bucket, root):
                    unavailable()
                await _touch(db, session, caster, identity, range_feet=range_feet,
                    perceived_source=_perception_source(root, item, owner=owner),
                    contact_context=contact_context, contact_key=f'item:{target.item_id}')
        else:
            if (pool != 'ground_items' or entry.get('holder') != 'ground'
                    or not entry.get('id') or sum(row.get('id') == entry['id'] for row in state.get(pool, [])) != 1
                    or entry.get('location_id') != current_location_id(session)
                    or entry.get('plane') != plane_of(caster, session)):
                unavailable()
            # Thrown recovery and merchant records have no trustworthy touch point.
            await _touch(db, session, caster, str(entry.get('id')), ground=entry, range_feet=range_feet,
                perceived_source=_perception_source(entry, root, item),
                contact_context=contact_context, contact_key=f'item:{target.item_id}')
    name = item.get('name', '物品')
    if nested:
        name = f'{name}（{root.get("name", "盾牌")}上）'
    if physical_only:
        return LocatedObject(name)
    damage, fracture = _fracture(item.get('physical_damage'), target.break_id)
    return LocatedBreak(name, damage, fracture, owner, bucket, index, pool, nested=nested)


async def locate_contact_object(db, session, caster, key, *, contact_context):
    """Re-use physical access checks without inventing a repairable fracture."""
    from types import SimpleNamespace
    kind, _, identity = key.partition(':')
    if kind == 'world':
        return await _world(db, session, caster, SimpleNamespace(entity_id=identity), True, 5,
            contact_context, physical_only=True)
    if kind == 'item':
        return await _locate_target(db, session, caster, SimpleNamespace(item_id=identity),
            contact_context=contact_context, physical_only=True)
    if kind == 'part':
        from services.mending_part_service import resolve_part
        entity, _ = await resolve_part(db, session, caster, identity, contact_context=contact_context)
        return LocatedObject(entity.name)
    unavailable()
