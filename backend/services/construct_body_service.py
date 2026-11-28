"""One world damage ledger for each actual construct, independent of templates."""
from uuid import uuid4

from fastapi import HTTPException

from schemas.gameplay import WorldEntity
from schemas.physical_damage import PhysicalCreature, authored_construct_damage
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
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
