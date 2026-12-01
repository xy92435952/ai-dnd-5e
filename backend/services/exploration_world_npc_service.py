"""Match a positioned NPC to a single durable world creature."""
from copy import deepcopy
from dataclasses import dataclass
import re
from uuid import NAMESPACE_URL, uuid5

from models import Module
from services.banishment_world_service import AWAY, present_in_scene
from services.module_content import get_module_content
from services.physical_space_service import is_authored_module
from services.stoneskin_presence_service import LEDGER, save_retained, sync_explicit_npc_health


@dataclass(frozen=True)
class WorldSceneNpc:
    actor: dict
    offboard: bool
    authored_only: bool = False
    preserve_identity: bool = False


def world_npc_bindings(session):
    game = session.game_state or {}
    live = game.get('enemies') or []
    live_ids = {str(actor.get('id')) for actor in live}
    bindings = {}
    for actor in live:
        world_id = actor.get('physical_entity_id') or actor.get('source_monster_id') or actor.get('entity_id')
        if isinstance(world_id, str) and world_id:
            bindings.setdefault(world_id, []).append(WorldSceneNpc(actor, offboard=False))
    for row in (game.get(LEDGER) or {}).values():
        world_id, actor = row.get('world_entity_id'), row['actor']
        if world_id and str(actor['id']) not in live_ids:
            bindings.setdefault(world_id, []).append(WorldSceneNpc(actor, offboard=True,
                authored_only=row.get('authored_only', False), preserve_identity=row.get('preserve_identity', False)))
    return bindings


def positioned_npc(entity, scene):
    return (entity.kind == 'npc' and entity.id in scene.positions and entity.location_id == scene.location_id
        and entity.state.get('current_plane', scene.plane) == scene.plane
        and entity.state.get('present') is not False and entity.state.get('departed') is not True
        and entity.state.get('banishment_status') not in AWAY)


def npc_matches_scene(candidate, entity, session):
    actor = candidate.actor
    source = actor.get('physical_entity_id') or actor.get('source_monster_id') or actor.get('entity_id')
    return (source == entity.id and present_in_scene(actor, session) and actor.get('present') is not False
        and type(actor.get('hp_current')) is int
        and (not entity.physical_creature or entity.physical_creature.actor_id == str(actor.get('id'))))


async def authored_world_profiles(db, session):
    module = await db.get(Module, session.module_id) if session.module_id else None
    if module is None or not is_authored_module(module):
        return {}
    content = get_module_content(module)
    profiles = (content.get('gameplay_world') or {}).get('entities') or {}
    statblocks = {}
    duplicate_ids = set()
    for record in content.get('monsters') or ():
        identity = record.get('id')
        if not isinstance(identity, str) or identity not in profiles:
            continue
        if identity in statblocks:
            duplicate_ids.add(identity)
        else:
            statblocks[identity] = record
    return {identity:(profile, statblocks.get(identity, {}) if identity not in duplicate_ids else None)
        for identity, profile in profiles.items()}


def _immunities(values):
    if isinstance(values, str):
        return re.split(r'[,;，；]', values)
    return values if isinstance(values, list) else []


def authored_world_npc(session, entity, source, scene):
    """Build a read-only candidate until an actual effect needs a saved actor."""
    profile, statblock = source or (None, {})
    if (statblock is None or not isinstance(profile, dict)
            or profile.get('id') != entity.id or profile.get('kind') != 'npc'
            or type((profile.get('statistics') or {}).get('hp_current')) is not int
            or entity.statistics is None or entity.statistics.hp_current is None or entity.physical_creature):
        return None
    facts = profile.get('state') or {}
    actor = {
        'id':'world-npc-' + uuid5(NAMESPACE_URL, f'ai-dnd:{session.id}:{entity.id}').hex,
        'source_monster_id':entity.id,
        'name':entity.name,
        'hp_current':entity.statistics.hp_current,
        'conditions':[],
        'creature_type':facts.get('creature_type') or statblock.get('creature_type') or statblock.get('type'),
        'race':facts.get('race') or statblock.get('race') or '',
        'condition_immunities':[*_immunities(statblock.get('condition_immunities')),
            *_immunities(facts.get('condition_immunities'))],
        'immunities':_immunities(statblock.get('immunities')),
        'class_resources':{'current_location_id':scene.location_id,'current_plane':scene.plane},
    }
    for key in ('senses', 'blindsight', 'darkvision', 'truesight', 'blind_beyond_blindsight'):
        if key in facts or key in statblock:
            actor[key] = deepcopy(facts.get(key, statblock.get(key)))
    scores = statblock.get('ability_scores')
    if isinstance(scores, dict) or entity.statistics.ability_scores:
        actor['ability_scores'] = {**(scores if isinstance(scores, dict) else {}), **entity.statistics.ability_scores}
    if isinstance(statblock.get('derived'), dict):
        actor['derived'] = deepcopy(statblock['derived'])
    if isinstance(statblock.get('equipment'), dict):
        actor['equipment'] = deepcopy(statblock['equipment'])
    if facts.get('magic_sleep_immune') is True or statblock.get('magic_sleep_immune') is True:
        actor['class_resources']['magic_sleep_immune'] = True
    sync_explicit_npc_health(actor, entity, authored_statistics=True)
    return WorldSceneNpc(actor, offboard=True, authored_only=True)


def save_affected_world_npcs(session, selected, affected_ids):
    updates = {actor_id:{'actor':candidate.actor, 'world_entity_id':world_id,
        **({'authored_only':True} if candidate.authored_only else {}),
        **({'preserve_identity':True} if candidate.preserve_identity else {})}
        for actor_id, (world_id, candidate) in selected.items() if actor_id in affected_ids}
    if updates:
        save_retained(session, {**((session.game_state or {}).get(LEDGER) or {}), **updates})
