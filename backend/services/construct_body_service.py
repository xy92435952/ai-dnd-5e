"""One world damage ledger for each actual construct, independent of templates."""
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError

from schemas.gameplay import WorldEntity
from schemas.physical_damage import PhysicalCreature, PhysicalScene, TouchPosition, authored_construct_damage
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.banishment_world_service import present_in_scene
from services.weapon_bond_service import plane_of
from services.world_state_service import current_location_id


def linked_constructs(entity_id, enemies):
    return [actor for actor in enemies if (actor.get('physical_entity_id')
        or actor.get('source_monster_id') or actor.get('entity_id')) == entity_id]


def bind_construct_bodies(session, enemies):
    """Called in encounter creation's transaction after restoring old actors."""
    state = read_gameplay_state(session)
    changed = False
    original_names = [row.get('name') for row in enemies]
    for index, actor in enumerate(enemies):
        body_id = actor.get('physical_entity_id')
        if body_id:
            body = state.world.entities.get(body_id)
            if (body is None or body.physical_creature is None
                    or body.physical_creature.actor_id != actor.get('id')
                    or len(linked_constructs(body_id, enemies)) != 1
                    or actor.get('physical_damage') is not None):
                raise HTTPException(409, '构装体的实物身份无法确认，未创建新的遭遇。')
            continue
        if actor.get('physical_damage') is None:
            continue
        if not actor.get('id') or sum(row.get('id') == actor['id'] for row in enemies) != 1:
            raise HTTPException(409, '构装体的个体编号重复，未创建新的遭遇。')
        damage = authored_construct_damage(actor)
        source = actor.get('source_monster_id') or actor.get('entity_id')
        if source in state.world.entities:
            raise HTTPException(409, '世界个体与模板同时声明构装体破损，请保留唯一记录。')
        if original_names.count(actor['name']) > 1:
            actor['name'] = f"{actor['name'][:80]} {original_names[:index + 1].count(actor['name'])}"
        # Never merge this body into a shared monster template or same-name NPC.
        body_id = f'body-{uuid4()}'
        while body_id in state.world.entities:
            body_id = f'body-{uuid4()}'
        actor['physical_entity_id'] = body_id
        actor.pop('physical_damage')
        state.world.entities[body_id] = WorldEntity(id=body_id, kind='npc', name=actor['name'],
            location_id=current_location_id(session), state={'creature_type':'construct',
                'current_plane':plane_of(actor, session)}, physical_damage=damage,
            physical_creature=PhysicalCreature(actor_id=str(actor['id'])))
        changed = True
    if changed:
        write_gameplay_state(session, state)


async def retain_construct_touch_scene(db, session, combat):
    """Keep actual end-of-battle geometry for surviving bodies, never entry slots.

    Only the existing simple planar terrain is transferable. Unknown terrain or
    unmapped actors cannot be silently omitted to manufacture a safe route.
    """
    from services.character_roster import CharacterRoster
    from services.world_entity_reconciliation import unique_enemy_source_id
    state = read_gameplay_state(session)
    enemies = (session.game_state or {}).get('enemies') or []
    if not any(row.get('physical_entity_id') for row in enemies):
        return
    positions, terrain = {}, {}
    party = await CharacterRoster(db, session).party()
    current_plane = plane_of(None, session)
    try:
        for actor in party:
            if present_in_scene(actor, session):
                positions[str(actor.id)] = TouchPosition.model_validate((combat.entity_positions or {}).get(str(actor.id)))
        for actor in enemies:
            identity = actor.get('physical_entity_id') or unique_enemy_source_id(actor, enemies)
            body = state.world.entities.get(identity)
            if not present_in_scene(actor, session):
                if body and body.physical_creature:
                    body.state.update(present=False)
                continue
            if body is None or body.kind != 'npc':
                return
            position = TouchPosition.model_validate((combat.entity_positions or {}).get(str(actor.get('id'))))
            positions[body.id] = position
            if body.physical_creature:
                from services.dnd_rules import normalize_conditions
                conditions = set(normalize_conditions(actor.get('conditions') or []))
                body.location_id = current_location_id(session)
                body.state.update(current_plane=current_plane, present=True,
                    hidden='hidden' in conditions, invisible='invisible' in conditions)
        for key, value in (combat.grid_data or {}).items():
            if key in {'_battlefield_theme', '_banishment_return_command'}:
                continue
            if key.startswith('_'):
                return
            # Do not discard hazards, fog, darkness or elevation from the map.
            if not isinstance(value, str) or value not in {'', 'wall', 'total_cover', 'difficult'}:
                return
            if value:
                terrain[key] = value
        scene = PhysicalScene(scene=session.current_scene, location_id=current_location_id(session),
            plane=current_plane, positions=positions, grid_data=terrain, width=20, height=12)
        from schemas.physical_space import AuthoredPhysicalSpace
        AuthoredPhysicalSpace(width=20, height=12, plane=current_plane,
            party_start=[positions[str(actor.id)] for actor in party if str(actor.id) in positions],
            entities={key: value for key,value in positions.items() if key in state.world.entities}, grid_data=terrain)
    except (ValidationError, ValueError):
        return
    state.world.physical_scene = scene
    write_gameplay_state(session, state)
