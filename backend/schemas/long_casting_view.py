"""A private operator view, deliberately excluding execution snapshots."""
from typing import Literal
from pydantic import BaseModel, Field
from schemas.physical_damage import MendingTarget, MendingWorldTarget
from schemas.mending_source import MendingSourceOption


class CastingClockView(BaseModel):
    mode: Literal['combat', 'exploration']
    combat_id: str | None = None
    expected_turn_token: str | None = None
    expected_world_tick: int | None = None


class MendingCandidate(BaseModel):
    target: MendingTarget | MendingWorldTarget
    name: str
    description: str
    touch_prepared: bool = False


class CastingProgressView(BaseModel):
    casting_id: str
    spell_name: str
    phase: Literal['casting', 'ready', 'completed', 'interrupted']
    credited_rounds: int
    required_rounds: int
    awaiting_reaction: bool
    interruption_reason: str | None = None
    target_name: str | None = None
    metamagic: Literal['distant', 'subtle'] | None = None
    sorcery_points_paid: Literal[0, 1] = 0
    learning_source_label: str | None = None
    touch_confirmed: bool = False


class MendingMetamagicOption(BaseModel):
    id: Literal['distant', 'subtle']
    label: str


class LongCastingView(BaseModel):
    character_id: str
    session_revision: int
    combat_revision: int
    known: bool
    learning_source: str | None = None
    learning_source_options: list[MendingSourceOption] = Field(default_factory=list)
    metamagic: Literal['distant', 'subtle'] | None = None
    metamagic_options: list[MendingMetamagicOption] = Field(default_factory=list)
    sorcery_points: int = 0
    clock: CastingClockView
    targets: list[MendingCandidate] = Field(default_factory=list)
    next_offset: int | None = None
    casting: CastingProgressView | None = None
    start_disabled_reason: str | None = None
    continue_disabled_reason: str | None = None
    touch_disabled_reason: str | None = None
    search_disabled_reason: str | None = None
    reaction: 'ExplorationCounterView | ExplorationCounterCheckView | None' = None
    reaction_actor_id: str | None = None


class ExplorationCounterOption(BaseModel):
    label: str
    spell_slot_level: int
    effect: str
    cost: str
    metamagic: Literal['subtle'] | None = Field(default=None, exclude_if=lambda value: value is None)


class ExplorationCounterView(BaseModel):
    casting_id: str
    pending_reaction_id: str
    expected_world_tick: int
    context: str
    options: list[ExplorationCounterOption]


class CounterspellCheckRoll(BaseModel):
    d20: int
    rolls: list[int]
    modifier: int
    feature_bonus: int
    total: int


class ExplorationCounterCheckOption(BaseModel):
    type: Literal['bardic_counterspell_check', 'cutting_words_counterspell_check']
    label: str
    cost: str
    inspiration_die: str


class ExplorationCounterCheckView(BaseModel):
    type: Literal['bardic_counterspell_check', 'cutting_words_counterspell_check']
    casting_id: str
    pending_reaction_id: str
    expected_world_tick: int
    context: str
    target_id: str
    check_roll: CounterspellCheckRoll
    options: list[ExplorationCounterCheckOption]


class LongCastingResult(BaseModel):
    casting_id: str
    phase: Literal['casting', 'ready', 'completed', 'interrupted']
    credited_rounds: int
    awaiting_reaction: bool
    session_revision: int
    combat_revision: int


class CounterspellCheckModifier(BaseModel):
    die: str
    roll: int


class CounterspellCuttingWordsUse(CounterspellCheckModifier):
    actor_id: str


class CounterspellCheckOutcome(CounterspellCheckRoll):
    dc: int
    success: bool
    bardic_inspiration: CounterspellCheckModifier | None = None
    cutting_words: list[CounterspellCuttingWordsUse]
    cutting_words_reduction: int


class LongCastingReactionResult(LongCastingResult):
    counterspell_check: CounterspellCheckOutcome | None = None


class MendingTouchResult(BaseModel):
    request_id: str
    status: Literal['touched', 'interrupted']
    narration: str
    elapsed_seconds: int
    session_revision: int
    combat_revision: int


class TactileSearchResult(BaseModel):
    request_id: str
    status: Literal['found', 'empty', 'interrupted']
    found_objects: list[str] = Field(default_factory=list, max_length=300)
    narration: str
    elapsed_seconds: int
    session_revision: int
    combat_revision: int
