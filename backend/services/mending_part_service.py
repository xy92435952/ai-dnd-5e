"""Authored fragment identity survives pickup/transfer; joining removes duplication.

The world record owns the relationship. A picked-up fragment's sole live
inventory instance owns its location. No name matching or narrative inference.
"""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from models import Character
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.mending_target_service import (_physical_items, _nodes, _exposed, _validate_attachment,
    _touch, _perception_source, _world_perception, unavailable)
from services.banishment_world_service import present_in_scene


async def _inventory_locations(db, session, identity, item_id):
    from services.weapon_bond_service import WORLD_WEAPONS
    from services.combat_thrown_recovery_service import THROWN_RECOVERY_POOL_KEY
    state = session.game_state or {}
    owners = [*list(await db.scalars(select(Character).where(Character.session_id == session.id))),
        *(state.get('enemies') or [])]
    found = []
    def matches(item):
        return item.get('physical_part_id') == identity or item_id is not None and item.get('instance_id') == item_id
    for owner in owners:
        equipment = owner.get('equipment', {}) if isinstance(owner, dict) else owner.equipment or {}
        for bucket, index, nested, item, root in _physical_items(equipment or {}):
            if matches(item):
                found.append((item, owner, bucket, index, None, None, nested, root))
    for pool in ('ground_items', WORLD_WEAPONS, THROWN_RECOVERY_POOL_KEY):
        entries = (state.get(pool) or {}).get('items', []) if pool == THROWN_RECOVERY_POOL_KEY else state.get(pool) or []
        for index, entry in enumerate(entries):
            root = entry.get('item') or {}
            for nested, item in _nodes(root):
                if entry.get('status') == 'available' and matches(item):
                    found.append((item, None, None, index, pool, entry, nested, root))
    return found


async def resolve_part(db, session, caster, identity, *, target=None, require_touch=True, range_feet=5, contact_context=None):
    from services.exploration_approach_service import _present
    from services.world_state_service import current_location_id
    from services.weapon_bond_service import plane_of
    entity = read_gameplay_state(session).world.entities.get(identity)
    if entity is None or entity.kind != 'object' or entity.physical_part is None:
        unavailable()
    part = entity.physical_part
    if part.joined or target is not None and part.target != target:
        unavailable()
    found = await _inventory_locations(db, session, identity, part.item_id)
    if part.item_id is None:
        if found:
            unavailable()
        if require_touch:
            if not _present(entity, session):
                unavailable()
            await _touch(db, session, caster, identity, range_feet=range_feet,
                perceived_source=_world_perception(entity, caster),
                contact_context=contact_context, contact_key=f'part:{identity}')
        return entity, None
    if len(found) != 1:
        unavailable()
    item, owner, bucket, index, pool, entry, nested, root = found[0]
    _validate_attachment(root, nested)
    # Consuming a parent must not delete an attached object (including the target).
    if isinstance(item.get('holy_symbol'), dict):
        unavailable()
    if (item.get('instance_id') != part.item_id or item.get('physical_part_id') != identity
            or type(item.get('quantity', 1)) is not int or item.get('quantity', 1) != 1):
        unavailable()
    if require_touch:
        if item.get('inaccessible') is True or root.get('inaccessible') is True:
            unavailable()
        if owner is not None:
            owner_id = str(owner.get('id')) if isinstance(owner, dict) else str(owner.id)
            if not present_in_scene(owner, session):
                unavailable()
            if owner_id != str(caster.id):
                if not (_exposed(bucket, root) if nested else item.get('held') is True or item.get('exposed') is True):
                    unavailable()
                await _touch(db, session, caster, owner_id, range_feet=range_feet,
                    perceived_source=_perception_source(root, item, owner=owner),
                    contact_context=contact_context, contact_key=f'part:{identity}')
        else:
            if (pool != 'ground_items' or entry.get('holder') != 'ground' or not entry.get('id')
                    or entry.get('location_id') != current_location_id(session) or entry.get('plane') != plane_of(caster, session)
                    or sum(row.get('id') == entry['id'] for row in (session.game_state or {}).get(pool, [])) != 1):
                unavailable()
            await _touch(db, session, caster, str(entry['id']), ground=entry, range_feet=range_feet,
                perceived_source=_perception_source(entry, root, item),
                contact_context=contact_context, contact_key=f'part:{identity}')
    return entity, found[0]


async def resolve_parts(db, session, caster, target, identities, *, require_touch=True, range_feet=5, contact_context=None):
    result = []
    for identity in identities:
        entity, located = await resolve_part(db, session, caster, identity, target=target,
            require_touch=require_touch, range_feet=range_feet, contact_context=contact_context)
        if entity.physical_part.item_id and entity.physical_part.item_id == getattr(target, 'item_id', None):
            unavailable()
        result.append((entity, located))
    return result


async def join_parts(db, session, caster, target, identities, *, range_feet=5, contact_context=None):
    # Reload each instance after previous removals: indices and inventories may
    # have changed when the repaired parent belongs to the same holder.
    for identity in identities:
        entity, located = await resolve_part(db, session, caster, identity, target=target,
            range_feet=range_feet, contact_context=contact_context)
        if located:
            _, owner, bucket, index, pool, _, nested, _ = located
            if pool:
                raw = deepcopy(session.game_state)
                entries = raw[pool]
                if nested:
                    entries[index]['item'].pop(nested)
                else:
                    entries.pop(index)
                session.game_state = raw
                flag_modified(session, 'game_state')
            else:
                equipment = deepcopy(owner.get('equipment', {}) if isinstance(owner, dict) else owner.equipment)
                if nested:
                    root = equipment[bucket] if index is None else equipment[bucket][index]
                    root.pop(nested)
                elif index is None:
                    equipment[bucket] = None
                else:
                    equipment[bucket].pop(index)
                if isinstance(owner, dict):
                    enemies = deepcopy((session.game_state or {}).get('enemies') or [])
                    matches = [row for row in enemies if row.get('id') == owner.get('id')]
                    if len(matches) != 1:
                        unavailable()
                    matches[0]['equipment'] = equipment
                    session.game_state = {**session.game_state, 'enemies': enemies}
                    flag_modified(session, 'game_state')
                else:
                    owner.equipment = equipment
                    flag_modified(owner, 'equipment')
        state = read_gameplay_state(session)
        state.world.entities[identity].physical_part.joined = True
        if state.world.physical_scene:
            state.world.physical_scene.positions.pop(identity, None)
        write_gameplay_state(session, state)


async def pickup_error(db, session, actor, identity, *, check_pending=True):
    from services.exploration_approach_service import _guard
    from services.combat_action_rules_service import action_blocking_reasons
    from services.combat_held_item_service import occupied_hands
    from services.character_roster import CharacterRoster
    try:
        if check_pending:
            _guard(session)
        if not present_in_scene(actor, session) or actor.hp_current <= 0 or action_blocking_reasons(actor):
            raise HTTPException(409, '当前无法拾取部件。')
        others = [*await CharacterRoster(db, session).party(), *((session.game_state or {}).get('enemies') or [])]
        if occupied_hands(actor, others=others) >= 2:
            raise HTTPException(409, '需要先空出一只手来拾取部件。')
        entity, located = await resolve_part(db, session, actor, identity)
        if located is not None:
            unavailable()
    except HTTPException as exc:
        return str(exc.detail)
    return None


async def collect_part(db, session, actor, request, key):
    from services.exploration_interval_service import advance_exploration_interval
    if request.target.kind != 'world':
        unavailable()
    identity = request.target.id
    if error := await pickup_error(db, session, actor, identity):
        raise HTTPException(409, error)
    original = read_gameplay_state(session).world.entities[identity]
    before_scene = read_gameplay_state(session).world.physical_scene
    def still_available():
        from services.exploration_approach_service import _present, _visible
        world = read_gameplay_state(session).world
        entity = world.entities.get(identity)
        return bool(entity and entity.physical_part == original.physical_part
            and _present(entity, session) and _visible(entity, actor)
            and world.physical_scene == before_scene and present_in_scene(actor, session))
    # A one-object interaction is coordinated with this exploration interval;
    # it does not add a second casting action or pause everybody else's cast.
    timing = await advance_exploration_interval(db, session, key, interval_valid=still_available)
    result = {'request_id':request.request_id, 'status':'interrupted','target_name':original.name,
        'reached':False,'distance_feet':0,'movement_cost_feet':0,'elapsed_seconds':timing['elapsed_rounds']*6,
        'narration':'场景已改变，未拾取部件；已耗时间保留。'}
    if timing['elapsed_rounds'] and not timing['interrupted'] and not await pickup_error(db, session, actor, identity, check_pending=False):
        current = read_gameplay_state(session).world.entities[identity]
        if current.physical_part != original.physical_part:
            return result
        item_id = f'fragment-{uuid4()}'
        equipment = deepcopy(actor.equipment or {})
        equipment['gear'] = [*(equipment.get('gear') or []), {'name':current.name,'instance_id':item_id,
            'quantity':1,'physical_part_id':identity,'weight':current.physical_part.weight_lb,'cost':0}]
        actor.equipment = equipment
        flag_modified(actor, 'equipment')
        state = read_gameplay_state(session)
        state.world.entities[identity].physical_part.item_id = item_id
        if state.world.physical_scene:
            state.world.physical_scene.positions.pop(identity, None)
        write_gameplay_state(session, state)
        result.update(status='collected', reached=True, narration=f'已将{current.name}收进背包，可带到破损物件旁修补。')
    return result
