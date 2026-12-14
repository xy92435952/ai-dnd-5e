"""Versioned campaign-domain data shared by solo and multiplayer games."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from schemas.spell_sources import SpellSourcePolicy
from schemas.long_casting import LongCastingRecord, CombatWorldClock
from schemas.long_casting_reaction import ExplorationReactionClock
from schemas.instant_counterspell import InstantCounterWindow
from schemas.exploration_activity import ExplorationActivity
from schemas.physical_damage import PhysicalDamage, PhysicalScene, PhysicalPart, PhysicalCreature, MendingContactPreparation
from schemas.exploration_observer import ExplorationObserver
from schemas.narrative_cantrip import StoredCantrip, StoredDisguise
from schemas.object_combat import ObjectCombatProfile
from schemas.plant import PlantProfile


class DomainModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class HouseRules(DomainModel):
    # Opt-in: a natural 20/1 succeeds/fails an otherwise possible ability check.
    # This never authorizes an impossible action or overrides an automatic failure.
    ability_check_critical_outcomes: bool = False


class RulesProfile(DomainModel):
    ruleset_id: Literal["dnd5e-2014"] = "dnd5e-2014"
    version: Literal[1] = 1
    house_rules: HouseRules = Field(default_factory=HouseRules)
    spell_sources: SpellSourcePolicy = Field(default_factory=SpellSourcePolicy)


class WorldClock(DomainModel):
    subminute_rounds: int = Field(default=0, ge=0, le=9)
    elapsed_minutes: int = Field(default=0, ge=0)
    last_long_rest_started: dict[str, int] = Field(default_factory=dict)


class FactVisibility(DomainModel):
    scope: Literal["party", "characters", "dm"] = "party"
    character_ids: list[str] = Field(default_factory=list)


class WorldFact(DomainModel):
    id: str = Field(min_length=1, max_length=100)
    subject_id: str = Field(min_length=1, max_length=100)
    text: str = Field(min_length=1, max_length=1000)
    visibility: FactVisibility = Field(default_factory=FactVisibility)
    source_action_id: str | None = None
    updated_at_minute: int = Field(default=0, ge=0)


class CreatureStatistics(DomainModel):
    """Authored mechanics; excluded from player world snapshots."""
    ability_scores: dict[Literal['str', 'dex', 'con', 'int', 'wis', 'cha'], int] = Field(default_factory=dict)
    ac: int | None = Field(default=None, ge=0)
    hp_current: int | None = Field(default=None, ge=0)
    # None means unrecorded; an explicit empty mapping means no class levels.
    class_levels: dict[str, int] | None = None

    @model_validator(mode='after')
    def valid_scores_and_levels(self):
        if any(not 1 <= score <= 30 for score in self.ability_scores.values()):
            raise ValueError('Creature ability scores must be between 1 and 30')
        if self.class_levels is not None and any(not 1 <= level <= 20 for level in self.class_levels.values()):
            raise ValueError('Creature class levels must be between 1 and 20')
        return self


class WorldEntity(DomainModel):
    id: str = Field(min_length=1, max_length=100)
    kind: Literal["location", "object", "npc"]
    name: str = Field(min_length=1, max_length=100)
    location_id: str | None = None
    state: dict[str, str | int | bool | None] = Field(default_factory=dict)
    visibility: FactVisibility = Field(default_factory=FactVisibility)
    statistics: CreatureStatistics | None = None
    physical_damage: PhysicalDamage | None = None
    physical_part: PhysicalPart | None = None
    physical_creature: PhysicalCreature | None = None
    object_combat: ObjectCombatProfile | None = None
    plant: PlantProfile | None = None
    exploration_observer: ExplorationObserver | None = Field(default=None, exclude_if=lambda value: value is None)
    cleanable_volume_cu_inches: int | None = Field(default=None, strict=True, gt=0)

    @model_validator(mode='after')
    def object_profile_kind(self):
        if self.exploration_observer is not None and self.kind != 'npc':
            raise ValueError('Exploration observers must be NPCs')
        if self.cleanable_volume_cu_inches is not None and self.kind != 'object':
            raise ValueError('Cleanable volume requires a world object')
        if self.object_combat is not None and self.kind != 'object':
            raise ValueError('Object combat statistics require a physical object')
        if self.plant is not None:
            if self.kind != 'object':
                raise ValueError('Noncreature plant facts require a world object')
            if self.object_combat is not None and self.plant.hp_current is not None:
                raise ValueError('A plant/object has one HP owner: object_combat')
            if (self.object_combat is not None and self.object_combat.magical is not None
                    and self.plant.magical is not None and self.object_combat.magical != self.plant.magical):
                raise ValueError('Explicit object and plant magical facts must agree')
        return self


class RestConditions(DomainModel):
    rest_allowed: bool = True
    can_sleep: bool = True
    food_available: bool = True
    water_available: bool = True


class WorldPatch(DomainModel):
    entities: list[WorldEntity] = Field(default_factory=list, max_length=30)
    facts: list[WorldFact] = Field(default_factory=list, max_length=30)
    rest_conditions: RestConditions | None = None
    location_rest_conditions: dict[str, RestConditions] = Field(default_factory=dict)

    @model_validator(mode='after')
    def no_inferred_physical_damage(self):
        if any(entity.exploration_observer is not None for entity in self.entities):
            raise ValueError('Exploration observer profiles must be trusted author data')
        if any(entity.cleanable_volume_cu_inches is not None for entity in self.entities):
            raise ValueError('Cleanable volume must come from trusted mechanics or authored world data')
        if any(entity.plant is not None for entity in self.entities):
            raise ValueError('Plant facts must come from trusted mechanics or authored world data')
        if any(entity.object_combat is not None for entity in self.entities):
            raise ValueError('Object combat statistics must come from trusted mechanics or authored world data')
        if any(entity.physical_damage is not None or entity.physical_part is not None
                or entity.physical_creature is not None for entity in self.entities):
            raise ValueError('Physical damage must come from trusted mechanics or authored world data, not narrative patches')
        return self


LONG_REST_MINUTES = 480
LONG_REST_BENEFIT_INTERVAL_MINUTES = 1440


class NpcLongRestEvent(DomainModel):
    npc_id: str = Field(min_length=1, max_length=100)
    phase: Literal['start', 'finish']
    start_event_id: str | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode='after')
    def validate_start_reference(self):
        if (self.start_event_id is not None) != (self.phase == 'finish'):
            raise ValueError('Only a long rest finish must reference its start event')
        return self


class NpcLongRestPlan(DomainModel):
    event_id: str
    started_at_minute: int = Field(ge=0)
    location_id: str
    plane: str


class WorldEvent(DomainModel):
    id: str = Field(min_length=1, max_length=100)
    due_minute: int = Field(ge=0)
    description: str = Field(min_length=1, max_length=1000)
    # An authored event which makes completing a rest impossible at this location.
    interrupts_rest: bool = False
    interrupts_observation: bool = False
    observation_location_ids: list[str] = Field(default_factory=list, max_length=100)
    interrupts_casting: bool = False
    casting_location_ids: list[str] = Field(default_factory=list, max_length=100)
    # Empty preserves legacy/global events. Only rest effects/interruption are scoped.
    rest_location_ids: list[str] = Field(default_factory=list, max_length=100)
    visibility: FactVisibility = Field(default_factory=FactVisibility)
    effects: WorldPatch = Field(default_factory=WorldPatch)
    npc_long_rest: NpcLongRestEvent | None = Field(default=None, exclude_if=lambda value: value is None)
    fired: bool = False


class WorldState(DomainModel):
    clock: WorldClock = Field(default_factory=WorldClock)
    entities: dict[str, WorldEntity] = Field(default_factory=dict)
    physical_scene: PhysicalScene | None = None
    facts: dict[str, WorldFact] = Field(default_factory=dict)
    events: dict[str, WorldEvent] = Field(default_factory=dict)
    rest_conditions: RestConditions = Field(default_factory=RestConditions)
    location_rest_conditions: dict[str, RestConditions] = Field(default_factory=dict)


class RestPlan(DomainModel):
    id: str
    rest_type: Literal["short", "long"]
    started_at_minute: int = Field(ge=0)
    character_ids: list[str]
    required_user_ids: list[str]
    accepted_user_ids: list[str] = Field(default_factory=list)
    hit_dice: dict[str, int] = Field(default_factory=dict)


class HitDiceWindow(DomainModel):
    rest_id: str
    character_ids: list[str]
    world_time_minutes: int


class RestState(DomainModel):
    pending: RestPlan | None = None
    results: dict[str, dict] = Field(default_factory=dict)
    hit_dice_window: HitDiceWindow | None = None
    hit_dice_results: dict[str, dict] = Field(default_factory=dict)
    # Private request identities survive bounded detailed-result retention.
    commands: dict[str, dict] = Field(default_factory=dict)
    rest_history: dict[str, str] = Field(default_factory=dict)
    hit_die_history: dict[str, dict] = Field(default_factory=dict)
    # One daily-list change while the party is still making camp preparations.
    preparation_windows: dict[str, str] = Field(default_factory=dict)


class CharacterController(DomainModel):
    kind: Literal["human", "ai"]
    user_id: str | None = None
    owner_user_id: str | None = None
    policy: Literal["manual", "assist", "automatic"] = "manual"

    @model_validator(mode="after")
    def consistent_controller(self):
        if self.kind == "human" and (not self.user_id or self.policy != "manual"):
            raise ValueError("Human control requires a user and manual policy")
        if self.kind == "ai" and (self.user_id is not None or self.policy == "manual"):
            raise ValueError("AI control requires assist/automatic policy and no acting user")
        return self


class CheckHelpAssist(DomainModel):
    helper_user_id: str
    helper_character_id: str
    helper_character_name: str
    reason: str
    applied_effect: Literal["granted_advantage", "canceled_disadvantage"]


TableEmote = Literal["nat_fire", "applause", "gasp", "skull"]


class TableDiceReaction(DomainModel):
    user_id: str
    display_name: str
    emote: TableEmote


class TableCheckCeremony(DomainModel):
    check_id: str
    actor_user_id: str
    actor_character_id: str
    actor_name: str
    check_type: str
    dc: int
    advantage: bool
    disadvantage: bool
    context: str
    phase: Literal["pending", "resolved", "completed"]
    help_assist: CheckHelpAssist | None = None
    reactions: list[TableDiceReaction] = Field(default_factory=list)
    reaction_version: int = 0
    result: dict | None = None


class CheckResolution(DomainModel):
    actor_name: str = ""
    help_assist: CheckHelpAssist | None = None
    reactions: list[TableDiceReaction] = Field(default_factory=list)
    reaction_version: int = 0
    id: str
    actor_character_id: str
    actor_user_id: str
    check_type: str
    ability: str
    dc: int = Field(ge=0, le=100)
    advantage: bool = False
    disadvantage: bool = False
    context: str
    visibility: dict = Field(default_factory=dict)
    phase: Literal["pending", "resolved", "completed"] = "pending"
    result: dict = Field(default_factory=dict)
    response: dict = Field(default_factory=dict)


class CombatCommandReceipt(DomainModel):
    combat_id: str
    actor_character_id: str
    fingerprint: str
    response: dict | None = None
    # Counterspell choices follow the original cast through later defenses.
    follow_spell_receipt: str | None = None


class ExplorationConsequences(DomainModel):
    """Private, already validated effects waiting behind one exploration choice."""
    version: Literal[1] = 1
    id: str
    steps: list[dict]
    cursor: int = Field(ge=0)
    character_ids: list[str]
    actor_user_id: str | None = None
    waiting_prompt_id: str
    action_receipt: dict | None = None


class AdjudicationState(DomainModel):
    narrative_cantrips: dict[str, StoredCantrip] = Field(default_factory=dict)
    disguises: dict[str, StoredDisguise] = Field(default_factory=dict, exclude_if=lambda value: not value)
    exploration_consequences: ExplorationConsequences | None = None
    mending_contacts: dict[str, MendingContactPreparation] = Field(default_factory=dict, max_length=300)
    exploration_reaction_clock: ExplorationReactionClock | None = None
    exploration_activity: ExplorationActivity | None = None
    combat_clock: CombatWorldClock | None = None
    long_castings: dict[str, LongCastingRecord] = Field(default_factory=dict)
    instant_counter_windows: dict[str, InstantCounterWindow] = Field(default_factory=dict)
    npc_spell_slots: dict[str, dict[str, Annotated[int, Field(ge=0, strict=True)]]] = Field(
        default_factory=dict, exclude_if=lambda value: not value)
    npc_spell_grant_spent: dict[str, dict[str, Annotated[int, Field(ge=0, strict=True)]]] = Field(
        default_factory=dict, exclude_if=lambda value: not value)
    npc_long_rests: dict[str, NpcLongRestPlan] = Field(default_factory=dict, exclude_if=lambda value: not value)
    npc_last_long_rest_finished: dict[str, Annotated[int, Field(ge=0, strict=True)]] = Field(
        default_factory=dict, exclude_if=lambda value: not value)
    # Private generations prevent a handoff away and back restoring old consent.
    control_epochs: dict[str, str] = Field(default_factory=dict)
    active_check_id: str | None = None
    checks: dict[str, CheckResolution] = Field(default_factory=dict)
    reactions: dict[str, dict] = Field(default_factory=dict)
    takeovers: dict[str, dict] = Field(default_factory=dict)
    combat_commands: dict[str, CombatCommandReceipt] = Field(default_factory=dict)

    @model_validator(mode='after')
    def validate_long_castings(self):
        active_casters = set()
        for key, record in self.long_castings.items():
            if key != record.id:
                raise ValueError('Long-casting key/identity mismatch')
            if record.phase in {'casting', 'ready'}:
                if record.caster_id in active_casters:
                    raise ValueError('A caster cannot have two active long castings')
                active_casters.add(record.caster_id)
        return self


class MilestoneRequirement(DomainModel):
    kind: Literal["fact", "entity_state", "quest_status", "world_flag"]
    subject_id: str = Field(min_length=1, max_length=100)
    field: str | None = None
    value: str | int | bool | None = None


class MilestoneDefinition(DomainModel):
    id: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=1, max_length=200)
    target_level: int = Field(ge=2, le=20)
    requirements: list[MilestoneRequirement] = Field(min_length=1, max_length=20)
    visibility: FactVisibility = Field(default_factory=FactVisibility)


class MilestoneAward(DomainModel):
    milestone_id: str
    target_level: int
    awarded_at_minute: int
    awarded_at: str | None = Field(default=None, exclude_if=lambda value: value is None)
    character_ids: list[str]


class ProgressionState(DomainModel):
    milestones: dict[str, MilestoneDefinition] = Field(default_factory=dict)
    awards: dict[str, MilestoneAward] = Field(default_factory=dict)
    level_caps: dict[str, int] = Field(default_factory=dict)
    level_up_results: dict[str, dict] = Field(default_factory=dict)


class GameplayState(DomainModel):
    schema_version: Literal[1] = 1
    rules: RulesProfile = Field(default_factory=RulesProfile)
    world: WorldState = Field(default_factory=WorldState)
    controllers: dict[str, CharacterController] = Field(default_factory=dict)
    adjudication: AdjudicationState = Field(default_factory=AdjudicationState)
    rests: RestState = Field(default_factory=RestState)
    progression: ProgressionState = Field(default_factory=ProgressionState)
