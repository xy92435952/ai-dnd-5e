"""Versioned author input, separate from legacy AI-parsed module dictionaries."""
from typing import Any, Literal

from pydantic import Field, model_serializer, model_validator

from schemas.gameplay import LONG_REST_MINUTES, DomainModel, MilestoneDefinition, WorldState
from schemas.scene_visual import SceneVisual
from schemas.entity_visual import EntityVisual
from schemas.encounter_objective import EncounterObjective
from schemas.battlefield import AuthoredBattlefield
from schemas.enemy_behavior import EnemyBehavior
from schemas.physical_space import AuthoredPhysicalSpace
from schemas.passive_whispers import AuthoredPassiveWhisper


class CombatStartCell(DomainModel):
    x: int = Field(ge=0, lt=20, strict=True)
    y: int = Field(ge=0, lt=12, strict=True)
    z: float | None = Field(default=None, ge=0, le=10000, strict=True, allow_inf_nan=False,
        description='Explicit trusted combat starting height in feet; omitted keeps the old XY layout.')

    @model_serializer(mode='wrap')
    def preserve_xy_layout(self, handler):
        # Existing object bindings fingerprint the complete nested layout dump.
        data = handler(self)
        if self.z is None:
            data.pop('z', None)
        return data


class AuthoredCombatStart(DomainModel):
    party: list[CombatStartCell] = Field(min_length=1, max_length=6)
    enemies: dict[str, list[CombatStartCell]] = Field(min_length=1, max_length=20)
    objects: dict[str, CombatStartCell] = Field(default_factory=dict, max_length=100)

    @model_validator(mode='after')
    def validate_cells(self):
        if any(not cells or len(cells) > 20 for cells in self.enemies.values()):
            raise ValueError('each monster needs 1–20 starting cells')
        cells = [*self.party, *(cell for group in self.enemies.values() for cell in group)]
        if len({(cell.x, cell.y) for cell in cells}) != len(cells):
            raise ValueError('combat starting cells must not overlap')
        return self


class AuthoredScene(DomainModel):
    id: str | None = Field(default=None, min_length=1, max_length=80, pattern=r"^[a-zA-Z0-9_-]+$")
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=20000)
    order: int = Field(ge=0)
    visual: SceneVisual | None = None
    combat_start: AuthoredCombatStart | None = None
    objective: EncounterObjective | None = None
    battlefield: AuthoredBattlefield | None = None
    physical_space: AuthoredPhysicalSpace | None = None
    passive_whispers: list[AuthoredPassiveWhisper] = Field(default_factory=list, exclude_if=lambda value: not value)

    @model_validator(mode='after')
    def accessible_start_and_exit(self):
        if not self.battlefield:
            return self
        blocked = {(c.x, c.y) for c in self.battlefield.cells
                   if c.terrain in {'wall', 'total_cover', 'half_cover', 'three_quarters_cover'}}
        needed = list(self.objective.cells) if self.objective else []
        if self.combat_start:
            needed.extend(self.combat_start.party)
            needed.extend(c for group in self.combat_start.enemies.values() for c in group)
        if any((c.x, c.y) in blocked for c in needed):
            raise ValueError('starts and objective zones must not overlap blocking terrain')
        return self


class AuthoredContent(DomainModel):
    setting: str = Field(min_length=1, max_length=20000)
    plot_summary: str = Field(min_length=1, max_length=20000)
    tone: str = Field(default="标准冒险", max_length=200)
    level_min: int = Field(default=1, ge=1, le=20)
    level_max: int = Field(default=5, ge=1, le=20)
    recommended_party_size: int = Field(default=4, ge=1, le=6)
    class_restrictions: list[str] = Field(default_factory=list, max_length=30)
    scenes: list[AuthoredScene] = Field(min_length=1, max_length=100)
    npcs: list[dict[str, Any]] = Field(default_factory=list, max_length=100)
    monsters: list[dict[str, Any]] = Field(default_factory=list, max_length=100)
    key_rewards: list[str | dict[str, Any]] = Field(default_factory=list, max_length=100)
    magic_items: list[dict[str, Any]] = Field(default_factory=list, max_length=100)
    gameplay_world: WorldState = Field(default_factory=WorldState)
    gameplay_milestones: list[MilestoneDefinition] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def validate_authoring(self):
        for monster in self.monsters:
            if 'spellcasting_grants' in monster:
                from services.monster_spellcasting_service import authored_spell_grants
                authored_spell_grants(monster['spellcasting_grants'])
            if monster.get('inorganic_body') is not None and type(monster['inorganic_body']) is not bool:
                raise ValueError('An inorganic body requires an explicit boolean author fact')
            if 'ai_behavior' in monster:
                EnemyBehavior.model_validate(monster['ai_behavior'])
            if monster.get('physical_damage') is not None:
                from schemas.physical_damage import authored_construct_damage
                authored_construct_damage(monster)
                identity = monster.get('id')
                if not isinstance(identity, str) or not identity or sum(row.get('id') == identity for row in self.monsters) != 1:
                    raise ValueError('Damaged construct templates need a unique monster ID')
                if identity in self.gameplay_world.entities:
                    raise ValueError('A named world construct owns its damage; do not also declare template body damage')
            if monster.get('physical_entity_id') is not None or monster.get('physical_creature') is not None:
                raise ValueError('Construct body bindings belong to runtime instances')
        if self.level_max < self.level_min:
            raise ValueError("level_max must be at least level_min")
        if [s.order for s in self.scenes] != sorted({s.order for s in self.scenes}):
            raise ValueError("scenes must have unique ascending order values")
        scene_ids = [scene.id or f"scene_{index}" for index, scene in enumerate(self.scenes)]
        if len(set(scene_ids)) != len(scene_ids):
            raise ValueError("scene ids must be unique, including generated scene_N ids")
        monster_ids = {m.get('id') for m in self.monsters if isinstance(m.get('id'), str)}
        from services.loot_service import build_loot_pool_from_module
        reward_ids = {item['id'] for item in build_loot_pool_from_module({
            'key_rewards': self.key_rewards, 'magic_items': self.magic_items,
        })['items']}
        for scene in self.scenes:
            if scene.combat_start and not set(scene.combat_start.enemies).issubset(monster_ids):
                raise ValueError('combat_start enemies must reference authored monster ids')
            if scene.objective and not set(scene.objective.reward_ids).issubset(reward_ids):
                raise ValueError('objective rewards must reference authored loot ids')
        world = self.gameplay_world
        if world.physical_scene is not None:
            raise ValueError('physical_scene belongs to a save; author scenes.physical_space instead')
        for index, scene in enumerate(self.scenes):
            location_id = scene.id or f'scene_{index}'
            if scene.combat_start and scene.combat_start.objects:
                location = world.entities.get(location_id)
                if location is None or location.kind != 'location':
                    raise ValueError('combat objects need a world location with the same scene id')
                for identity in scene.combat_start.objects:
                    entity = world.entities.get(identity)
                    if (entity is None or entity.kind != 'object'
                            or (entity.object_combat is None and entity.plant is None)
                            or entity.location_id != location_id):
                        raise ValueError('combat objects require an authored object profile at this location')
            if scene.physical_space is None:
                continue
            location_id = scene.id or f'scene_{index}'
            location = world.entities.get(location_id)
            if location is None or location.kind != 'location':
                raise ValueError('physical_space needs a world location with the same scene id')
            for entity_id in scene.physical_space.entities:
                entity = world.entities.get(entity_id)
                if entity is None or entity.kind not in {'object', 'npc'} or entity.location_id != location_id:
                    raise ValueError('physical_space entities must reference objects or NPCs at this location')
                if entity.state.get('current_plane', scene.physical_space.plane) != scene.physical_space.plane:
                    raise ValueError('physical_space and positioned entity planes must agree')
        for entity in world.entities.values():
            if entity.plant and (entity.plant.withered or entity.plant.applications or entity.plant.geometry_revision):
                raise ValueError('Plant withering and application receipts belong to runtime mechanics')
            if entity.object_combat:
                profile = entity.object_combat
                if (profile.burning or profile.applications or profile.geometry_revision
                        or profile.battle_position is not None or profile.movement_applications):
                    raise ValueError('Object ignition and damage receipts belong to runtime mechanics')
                if profile.carrier_entity_id:
                    carrier = world.entities.get(profile.carrier_entity_id)
                    if carrier is None or carrier.kind != 'npc' or carrier.location_id != entity.location_id:
                        raise ValueError('Object carrier must be an explicitly identified NPC at this location')
            if entity.physical_creature is not None:
                raise ValueError('Physical creature bindings belong to a save, not an authored world')
            if entity.physical_damage is not None and not (entity.kind == 'object' or
                    entity.kind == 'npc' and entity.state.get('creature_type') in {'construct', '构装体'}):
                raise ValueError('physical_damage requires an object or an explicitly identified construct')
            part = entity.physical_part
            if part:
                from schemas.physical_damage import MendingWorldTarget
                if (entity.kind != 'object' or entity.physical_damage is not None or part.item_id or part.joined
                        or not isinstance(part.target, MendingWorldTarget) or part.target.entity_id == entity.id):
                    raise ValueError('An authored fragment must be a loose object linked to a distinct world break')
                parent = world.entities.get(part.target.entity_id)
                fracture = next((row for row in parent.physical_damage.breaks if row.id == part.target.break_id), None) if parent and parent.physical_damage else None
                if fracture is None or entity.id not in fracture.required_part_ids or fracture.repaired:
                    raise ValueError('Fragment and unrepaired parent break must reference each other')
            if entity.physical_damage:
                for fracture in entity.physical_damage.breaks:
                    for identity in fracture.required_part_ids:
                        fragment = world.entities.get(identity)
                        if (fragment is None or fragment.physical_part is None
                                or fragment.physical_part.target.model_dump() != {'kind':'world','entity_id':entity.id,'break_id':fracture.id}):
                            raise ValueError('Every required fragment must identify this exact parent break')
        if world.clock.elapsed_minutes or world.clock.subminute_rounds or world.clock.last_long_rest_started:
            raise ValueError("an adventure starts at minute zero, without rest history")
        for collection in (world.entities, world.facts, world.events):
            if len(collection) > 500:
                raise ValueError("world collections are limited to 500 entries")
            if any(key != value.id for key, value in collection.items()):
                raise ValueError("world dictionary keys must match entry ids")
        records = [*world.entities.values(), *world.facts.values(), *world.events.values()]
        entities = list(world.entities.values())
        for section in (self.npcs, self.monsters):
            art_ids = []
            for item in section:
                identity = item.get("entity_id") if section is self.npcs else item.get("id")
                if identity is not None:
                    if not isinstance(identity, str) or not identity.strip() or len(identity) > 100:
                        raise ValueError("entity identity must be a non-empty string of at most 100 characters")
                    art_ids.append(identity)
                if item.get("visual") is not None:
                    visual = EntityVisual.model_validate(item["visual"])
                    if visual.visibility.scope == "characters" or visual.visibility.character_ids:
                        raise ValueError("authored art visibility must be party or dm")
                    item["visual"] = visual.model_dump(mode="json", exclude_none=True)
                    identity = item.get("entity_id") if section is self.npcs else item.get("id")
                    if not isinstance(identity, str) or not identity.strip() or len(identity) > 100:
                        raise ValueError("illustrated NPCs need entity_id; illustrated monsters need id")
                if section is self.npcs and item.get("entity_id") is not None:
                    target = world.entities.get(item["entity_id"])
                    if target is None or target.kind != "npc":
                        raise ValueError("NPC entity_id must refer to an authored NPC world entity")
            if len(set(art_ids)) != len(art_ids):
                raise ValueError("entity ids must be unique within their collection")
        for event in world.events.values():
            if event.fired:
                raise ValueError("authored events cannot already be fired")
            for entries in (event.effects.entities, event.effects.facts):
                if len({entry.id for entry in entries}) != len(entries):
                    raise ValueError("event effects cannot contain duplicate ids")
                records.extend(entries)
            entities.extend(event.effects.entities)
        locations = {entity.id for entity in entities if entity.kind == "location"}
        if any(entity.location_id and entity.location_id not in locations for entity in entities):
            raise ValueError("location_id must refer to an authored location")
        rest_starts = set()
        rest_finishes = set()
        for event in world.events.values():
            rest = event.npc_long_rest
            if rest is None:
                continue
            npc = world.entities.get(rest.npc_id)
            if npc is None or npc.kind != 'npc':
                raise ValueError('NPC long rests require a named authored world NPC')
            if rest.phase == 'start':
                rest_starts.add(event.id)
                continue
            start = world.events.get(rest.start_event_id)
            if (start is None or start.npc_long_rest is None or start.npc_long_rest.phase != 'start'
                    or start.npc_long_rest.npc_id != rest.npc_id
                    or event.due_minute - start.due_minute < LONG_REST_MINUTES
                    or start.id in rest_finishes):
                raise ValueError('Each NPC long rest needs one matching finish at least eight hours after its start')
            rest_finishes.add(start.id)
        if rest_starts != rest_finishes:
            raise ValueError('Every NPC long rest start needs a matching finish')
        if any(location not in locations for event in world.events.values() for location in event.observation_location_ids):
            raise ValueError('observation_location_ids must refer to authored locations')
        ids = [milestone.id for milestone in self.gameplay_milestones]
        if len(set(ids)) != len(ids):
            raise ValueError("milestone ids must be unique")
        for milestone in self.gameplay_milestones:
            records.append(milestone)
            if milestone.target_level > self.level_max:
                raise ValueError("milestone target_level exceeds module level_max")
            for requirement in milestone.requirements:
                if requirement.kind == "entity_state" and not requirement.field:
                    raise ValueError("entity_state requirements need a field")
        if any(record.visibility.scope == "characters" or record.visibility.character_ids for record in records):
            raise ValueError("authored visibility must be party or dm; character ids belong to a save")
        return self


class AuthoredModule(DomainModel):
    format: Literal["ai-dnd-5e.module"]
    schema_version: Literal[1]
    ruleset_id: Literal["dnd5e-2014"]
    name: str = Field(min_length=1, max_length=200)
    content: AuthoredContent
