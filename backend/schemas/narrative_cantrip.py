"""Exploration cantrips with a fixed mechanical effect and bounded narration."""
from typing import Annotated, ClassVar, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from schemas.exploration_observer import AppearanceObservation, ObserverRuling
from schemas.physical_damage import PhysicalSceneAnchor, TouchPosition

NarrativeSpell = Literal['minor-illusion', 'prestidigitation', 'mage-hand']
IllusionMode = Literal['sound', 'image']
IllusionSoundVolume = Literal['whisper', 'normal', 'scream']
IllusionDescription = Annotated[str, StringConstraints(
    strip_whitespace=True, min_length=1, max_length=200, pattern=r'^[^\p{Cc}\p{Zl}\p{Zp}]+$',
)]

MINOR_ILLUSION_ROUNDS = 10


class IllusionSoundCue(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    offset_rounds: int = Field(ge=0, lt=MINOR_ILLUSION_ROUNDS)
    description: IllusionDescription
    sound_volume: IllusionSoundVolume | None = Field(default=None, exclude_if=lambda value: value is None)


def ordered_sound_cues(cues):
    if len({cue.offset_rounds for cue in cues}) != len(cues):
        raise ValueError('Choose distinct times for each sound')
    return sorted(cues, key=lambda cue: cue.offset_rounds)


IllusionSoundCues = Annotated[list[IllusionSoundCue],
    Field(min_length=1, max_length=MINOR_ILLUSION_ROUNDS), AfterValidator(ordered_sound_cues)]


class ActiveIllusionSound(BaseModel):
    start_tick: int = Field(ge=0)
    cues: IllusionSoundCues


class IllusionAccompanyingSound(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    description: IllusionDescription | None = Field(default=None, exclude_if=lambda value: value is None)
    sound_schedule: IllusionSoundCues | None = Field(default=None, exclude_if=lambda value: value is None)
    sound_volume: IllusionSoundVolume | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode='after')
    def validate_presentation(self):
        if (self.description is None) == (self.sound_schedule is None) or (
                self.sound_schedule is not None and self.sound_volume is not None):
            raise ValueError('Choose one sound description with its volume or a timed sound schedule')
        return self


class CantripIntent(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    counter_engine: ClassVar[str] = 'exploration_narrative_cantrip'
    spell_level: ClassVar[int] = 0

    character_id: str = Field(min_length=1, max_length=100)
    request_id: str = Field(min_length=1, max_length=80)
    expected_world_tick: int = Field(ge=0)
    expected_session_revision: int = Field(ge=0)
    spell: NarrativeSpell
    point: TouchPosition | None = None
    object_id: str | None = Field(default=None, min_length=1, max_length=100)
    intent: str = Field(default='', max_length=200)
    # Old request fingerprints omitted this field. Omission still means sound.
    illusion_mode: IllusionMode | None = Field(default=None, exclude_if=lambda value: value is None)
    illusion_description: IllusionDescription | None = Field(default=None, exclude_if=lambda value: value is None)

    sound_schedule: IllusionSoundCues | None = Field(default=None, exclude_if=lambda value: value is None)
    sound_volume: IllusionSoundVolume | None = Field(default=None, exclude_if=lambda value: value is None)

    accompanying_sound: IllusionAccompanyingSound | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode='after')
    def validate_illusion_presentation(self):
        if self.accompanying_sound is not None and (self.spell != 'minor-illusion' or self.illusion_mode != 'image'):
            raise ValueError('Only a Minor Illusion image accepts an accompanying sound')
        if self.sound_volume is not None and (self.spell != 'minor-illusion' or self.illusion_mode == 'image'
                or self.sound_schedule is not None):
            raise ValueError('Choose volume for a Minor Illusion sound or separately for each scheduled cue')
        if self.sound_schedule is not None and (self.spell != 'minor-illusion' or self.illusion_mode == 'image'
                or self.illusion_description is not None or self.intent.strip()):
            raise ValueError('A sound schedule is the entire presentation of a Minor Illusion sound')
        if self.spell != 'minor-illusion' and (self.illusion_mode is not None or self.illusion_description is not None):
            raise ValueError('Only Minor Illusion accepts an illusion presentation')
        if self.illusion_description is not None and self.intent.strip():
            raise ValueError('Choose a custom illusion description or an AI presentation, not both')
        return self


class ActiveCantrip(BaseModel):
    spell: NarrativeSpell
    point: TouchPosition
    option_id: str
    expires_at_tick: int = Field(ge=0)
    illusion_mode: IllusionMode | None = Field(default=None, exclude_if=lambda value: value is None)


class StoredCantrip(ActiveCantrip):
    caster_id: str
    illusion_description: IllusionDescription | None = Field(default=None, exclude_if=lambda value: value is None)
    sound_schedule: ActiveIllusionSound | None = Field(default=None, exclude_if=lambda value: value is None)
    accompanying_sound_description: IllusionDescription | None = Field(default=None, exclude_if=lambda value: value is None)
    sound_volume: IllusionSoundVolume | None = Field(default=None, exclude_if=lambda value: value is None)
    anchor: PhysicalSceneAnchor
    spell_save_dc: int | None = Field(default=None, exclude_if=lambda value: value is None)
    cast_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    combat_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    observer_rulings: dict[str, ObserverRuling] = Field(default_factory=dict, exclude_if=lambda value: not value)
    discerned_by: list[str] = Field(default_factory=list, exclude_if=lambda value: not value)


class IllusionCombatTurn(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    combat_id: str = Field(min_length=1, max_length=100)
    expected_turn_token: str = Field(min_length=1, max_length=220)
    expected_combat_revision: int = Field(ge=0)


class IllusionPlacement(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    mode: IllusionMode
    option_id: Literal['chest', 'chair', 'footprints', 'bell', 'footsteps', 'rustle', 'custom', 'scheduled']
    point: TouchPosition
    illusion_description: IllusionDescription | None = Field(default=None, exclude_if=lambda value: value is None)
    sound_schedule: IllusionSoundCues | None = Field(default=None, exclude_if=lambda value: value is None)
    sound_volume: IllusionSoundVolume | None = Field(default=None, exclude_if=lambda value: value is None)

    accompanying_sound: IllusionAccompanyingSound | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode='after')
    def validate_option(self):
        if self.accompanying_sound is not None and self.mode != 'image':
            raise ValueError('Only a Minor Illusion image accepts an accompanying sound')
        if self.sound_volume is not None and (self.mode != 'sound' or self.sound_schedule is not None):
            raise ValueError('Choose volume for a continuous sound or separately for each scheduled cue')
        if self.option_id == 'scheduled' or self.sound_schedule is not None:
            if (self.mode != 'sound' or self.option_id != 'scheduled' or self.sound_schedule is None
                    or self.illusion_description is not None):
                raise ValueError('A sound schedule is the entire presentation of a Minor Illusion sound')
        elif self.option_id == 'custom':
            if self.illusion_description is None:
                raise ValueError('A custom illusion requires a sensory description')
        elif self.illusion_description is not None or (
                (self.option_id in {'chest', 'chair', 'footprints'}) != (self.mode == 'image')):
            raise ValueError('Choose a presentation of the requested illusion mode')
        return self


class IllusionInteraction(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    spell: ClassVar[str] = 'minor-illusion'

    character_id: str = Field(min_length=1, max_length=100)
    request_id: str = Field(min_length=1, max_length=80)
    expected_world_tick: int = Field(ge=0)
    expected_session_revision: int = Field(ge=0)
    illusion_id: str = Field(pattern=r'^[0-9a-f]{64}$')
    operation: Literal['touch', 'examine', 'dismiss']
    battle: IllusionCombatTurn | None = Field(default=None, exclude_if=lambda value: value is None)
    allow_action: Literal[True] | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode='after')
    def validate_touch_cost(self):
        if self.allow_action and (self.battle is None or self.operation != 'touch'):
            raise ValueError('An additional object interaction action requires combat and touch')
        return self


DisguiseOutfit = Literal['ordinary', 'traveler', 'formal', 'plain', 'custom']


class DisguiseItemChange(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    item_id: str = Field(min_length=1, max_length=100)
    description: IllusionDescription
    outline: Literal['same', 'larger', 'smaller']


class DisguiseItemOption(BaseModel):
    item_id: str
    name: str


class DisguiseAppearance(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    height_inches: int = Field(ge=-12, le=12)
    build: Literal['same', 'slimmer', 'broader']
    outfit: DisguiseOutfit | None = None
    appearance_description: IllusionDescription | None = Field(default=None, exclude_if=lambda value: value is None)
    item_changes: list[DisguiseItemChange] = Field(default_factory=list, max_length=12, exclude_if=lambda value: not value)
    illusory_accessories: list[IllusionDescription] = Field(default_factory=list, max_length=8, exclude_if=lambda value: not value)

    @model_validator(mode='after')
    def validate_appearance_description(self):
        if (self.outfit == 'custom') != (self.appearance_description is not None):
            raise ValueError('Choose a custom appearance with a visual description or an outfit preset')
        if len({change.item_id for change in self.item_changes}) != len(self.item_changes):
            raise ValueError('Each belonging can have only one appearance')
        return self


DisguiseResource = Literal['slot', 'magic_initiate', 'mask_of_many_faces', 'artificer_initiate', 'artificer_initiate_slot']


class DisguiseSelfCast(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    counter_engine: ClassVar[str] = CantripIntent.counter_engine
    spell: Literal['disguise-self']
    character_id: str = Field(min_length=1, max_length=100)
    request_id: str = Field(min_length=1, max_length=80)
    expected_world_tick: int = Field(ge=0)
    expected_session_revision: int = Field(ge=0)
    spell_level: int = Field(ge=1, le=9)
    resource: DisguiseResource = 'slot'
    appearance: DisguiseAppearance
    metamagic: Literal['extended', 'subtle'] | None = Field(default=None, exclude_if=lambda value: value is None)
    intent: str = Field(default='', max_length=200)

    @model_validator(mode='after')
    def validate_custom_appearance(self):
        if self.appearance.outfit == 'custom' and self.intent.strip():
            raise ValueError('Choose a custom appearance description or an AI outfit, not both')
        return self


class ExplorationDispelCast(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    counter_engine: ClassVar[str] = CantripIntent.counter_engine
    spell: Literal['dispel-magic']
    character_id: str = Field(min_length=1, max_length=100)
    request_id: str = Field(min_length=1, max_length=80)
    expected_world_tick: int = Field(ge=0)
    expected_session_revision: int = Field(ge=0)
    spell_level: int = Field(ge=3, le=9)
    target_id: str = Field(min_length=1, max_length=100)


ExplorationLaughterResource = Literal['slot', 'magic_initiate']


class ExplorationHideousLaughterCast(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    counter_engine: ClassVar[str] = CantripIntent.counter_engine
    spell: Literal['hideous-laughter']
    character_id: str = Field(min_length=1, max_length=100)
    request_id: str = Field(min_length=1, max_length=80)
    expected_world_tick: int = Field(ge=0)
    expected_session_revision: int = Field(ge=0)
    spell_level: int = Field(ge=1, le=9)
    target_id: str = Field(min_length=1, max_length=100)
    resource: ExplorationLaughterResource = 'slot'


class EndExplorationConcentration(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    spell: ClassVar[str] = 'end-concentration'
    operation: Literal['end-concentration']
    character_id: str = Field(min_length=1, max_length=100)
    request_id: str = Field(min_length=1, max_length=80)
    expected_world_tick: int = Field(ge=0)
    expected_session_revision: int = Field(ge=0)
    concentration_ref: str = Field(pattern=r'^[a-f0-9]{64}$')


ExplorationHealingResource = Literal['slot', 'magic_initiate', 'artificer_initiate', 'artificer_initiate_slot']


class ExplorationCureWoundsCast(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    counter_engine: ClassVar[str] = CantripIntent.counter_engine
    spell: Literal['cure-wounds']
    character_id: str = Field(min_length=1, max_length=100)
    request_id: str = Field(min_length=1, max_length=80)
    expected_world_tick: int = Field(ge=0)
    expected_session_revision: int = Field(ge=0)
    spell_level: int = Field(ge=1, le=9)
    target_id: str = Field(min_length=1, max_length=100)
    resource: ExplorationHealingResource
    metamagic: Literal['distant', 'twinned'] | None = Field(default=None, exclude_if=lambda value: value is None)
    second_target_id: str | None = Field(default=None, min_length=1, max_length=100,
        exclude_if=lambda value: value is None)

    @model_validator(mode='after')
    def distinct_twinned_targets(self):
        if self.metamagic == 'twinned':
            if self.second_target_id is None or self.second_target_id == self.target_id:
                raise ValueError('孪生治愈创伤需要两个不同的生物目标。')
        elif self.second_target_id is not None:
            raise ValueError('第二个治疗目标需要孪生法术。')
        return self


class BattleDisguiseAppearance(DisguiseAppearance):
    outfit: DisguiseOutfit


class BattleDisguiseCast(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    appearance: BattleDisguiseAppearance
    resource: DisguiseResource = 'slot'


class AppearanceInteraction(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    spell: ClassVar[str] = 'disguise-self'
    operation: Literal['touch', 'examine', 'dismiss']
    character_id: str = Field(min_length=1, max_length=100)
    request_id: str = Field(min_length=1, max_length=80)
    expected_world_tick: int = Field(ge=0)
    expected_session_revision: int = Field(ge=0)
    subject_id: str = Field(min_length=1, max_length=100)
    item_key: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$', exclude_if=lambda value: value is None)
    effect_id: str | None = Field(default=None, min_length=1, max_length=80)
    battle: IllusionCombatTurn | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode='after')
    def validate_dismissal(self):
        if (self.effect_id is not None) != (self.operation == 'dismiss'):
            raise ValueError('Only dismissal must name the current effect')
        if self.item_key is not None and self.operation != 'touch':
            raise ValueError('An item key is only valid for a touch')
        return self


class StoredDisguise(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    cast_id: str
    spell_level: int = Field(ge=1, le=9)
    spell_save_dc: int = Field(ge=0)
    expires_at_tick: int = Field(ge=0)
    appearance: DisguiseAppearance
    discerned_by: list[str] = Field(default_factory=list)
    npc_observations: dict[str, AppearanceObservation] = Field(default_factory=dict, exclude_if=lambda value: not value)


class VisibleBelonging(BaseModel):
    key: str
    description: str


class VisibleAppearance(BaseModel):
    subject_id: str
    name: str
    point: TouchPosition
    description: str
    can_touch: bool
    items: list[VisibleBelonging] = Field(default_factory=list, exclude_if=lambda value: not value)
    discerned: bool = Field(default=False, exclude_if=lambda value: not value)


class DisguiseSlot(BaseModel):
    level: int
    resource: DisguiseResource
    remaining: int | None


class IllusionInvestigation(BaseModel):
    d20: int
    total: int
    dc: int
    success: bool


class ExplorationHealingTargetResult(BaseModel):
    target_id: str
    restored_hp: int = Field(ge=0)


class ExplorationHealing(ExplorationHealingTargetResult):
    dice: dict


class ExplorationTwinnedHealing(BaseModel):
    targets: list[ExplorationHealingTargetResult] = Field(min_length=2, max_length=2)
    dice: dict


class ExplorationLaughterResult(BaseModel):
    target_id: str
    outcome: Literal['affected', 'saved', 'unaffected']
    save_total: int | None = None
    save_dc: int | None = None


class CantripResult(BaseModel):
    request_id: str
    status: Literal['resolved', 'interrupted', 'pending_counterspell', 'countered']
    spell: NarrativeSpell | Literal[
        'disguise-self', 'dispel-magic', 'cure-wounds', 'hideous-laughter', 'end-concentration',
    ]
    narration: str
    world_tick: int
    session_revision: int
    elapsed_seconds: int = 0
    selection: Literal['model', 'fallback', 'player'] | None = None
    option_id: str | None = None
    expires_at_tick: int | None = None
    object_cleaned: bool = False
    investigation: IllusionInvestigation | None = Field(default=None, exclude_if=lambda value: value is None)
    dispel_results: list[dict] = Field(default_factory=list, exclude_if=lambda value: not value)
    healing: ExplorationHealing | None = Field(default=None, exclude_if=lambda value: value is None)
    twinned_healing: ExplorationTwinnedHealing | None = Field(default=None, exclude_if=lambda value: value is None)
    hideous_laughter: ExplorationLaughterResult | None = Field(default=None, exclude_if=lambda value: value is None)


class CantripBoard(BaseModel):
    width: int
    height: int
    origin: TouchPosition


class CleanableObject(BaseModel):
    id: str
    name: str


class ObservedImage(BaseModel):
    id: str
    object_name: str
    point: TouchPosition
    faint: bool
    can_touch: bool


class ObservedSound(BaseModel):
    id: str
    description: str
    point: TouchPosition
    faint: bool
    sound_volume: IllusionSoundVolume | None = Field(default=None, exclude_if=lambda value: value is None)


class IllusionCombatOptions(IllusionCombatTurn):
    action_available: bool
    touch_cost: Literal['object_interaction', 'action'] | None


class ExplorationDispelSlot(BaseModel):
    level: int
    remaining: int


class ExplorationDispelTarget(BaseModel):
    id: str
    name: str


class ExplorationHealingSlot(BaseModel):
    level: int
    remaining: int
    resource: ExplorationHealingResource


class ExplorationHealingTarget(BaseModel):
    id: str
    name: str


class ExplorationLaughterSlot(BaseModel):
    level: int
    remaining: int
    resource: ExplorationLaughterResource


class ExplorationLaughterTarget(BaseModel):
    id: str
    name: str


class ExplorationConcentrationView(BaseModel):
    spell_name: str
    reference: str
    disabled_reason: str | None = None


class CantripView(BaseModel):
    world_tick: int
    session_revision: int
    spells: list[NarrativeSpell] = Field(default_factory=list)
    improved_minor_illusion: Literal[True] | None = Field(default=None, exclude_if=lambda value: value is None)
    board: CantripBoard | None = None
    cleanable_objects: list[CleanableObject] = Field(default_factory=list)
    active: list[ActiveCantrip] = Field(default_factory=list)
    observed_images: list[ObservedImage] = Field(default_factory=list, exclude_if=lambda value: not value)
    observed_sounds: list[ObservedSound] = Field(default_factory=list, exclude_if=lambda value: not value)
    visible_appearances: list[VisibleAppearance] = Field(default_factory=list, exclude_if=lambda value: not value)
    disguise_slots: list[DisguiseSlot] = Field(default_factory=list, exclude_if=lambda value: not value)
    combat_disguise_slots: list[DisguiseSlot] | None = Field(default=None, exclude_if=lambda value: value is None)
    disguise_metamagic_options: list[Literal['extended', 'subtle']] = Field(default_factory=list, exclude_if=lambda value: not value)
    disguise_item_options: list[DisguiseItemOption] = Field(default_factory=list, exclude_if=lambda value: not value)
    dispel_slots: list[ExplorationDispelSlot] = Field(default_factory=list, exclude_if=lambda value: not value)
    dispel_targets: list[ExplorationDispelTarget] = Field(default_factory=list, exclude_if=lambda value: not value)
    cure_wounds_slots: list[ExplorationHealingSlot] = Field(default_factory=list, exclude_if=lambda value: not value)
    cure_wounds_targets: list[ExplorationHealingTarget] = Field(default_factory=list, exclude_if=lambda value: not value)
    cure_wounds_distant_targets: list[ExplorationHealingTarget] | None = Field(default=None, exclude_if=lambda value: value is None)
    cure_wounds_twinned_levels: list[int] = Field(default_factory=list, exclude_if=lambda value: not value)
    cure_wounds_disabled_reason: str | None = Field(default=None, exclude_if=lambda value: value is None)
    hideous_laughter_slots: list[ExplorationLaughterSlot] = Field(default_factory=list, exclude_if=lambda value: not value)
    hideous_laughter_targets: list[ExplorationLaughterTarget] = Field(default_factory=list, exclude_if=lambda value: not value)
    hideous_laughter_disabled_reason: str | None = Field(default=None, exclude_if=lambda value: value is None)
    concentration: ExplorationConcentrationView | None = Field(default=None, exclude_if=lambda value: value is None)
    dismissible_disguise_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    dismissible_illusion_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    battle: IllusionCombatOptions | None = Field(default=None, exclude_if=lambda value: value is None)
    disabled_reason: str | None = None
