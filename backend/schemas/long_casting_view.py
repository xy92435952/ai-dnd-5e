"""A private operator view, deliberately excluding execution snapshots."""
from typing import Literal
from pydantic import BaseModel, Field
from schemas.physical_damage import MendingTarget, MendingWorldTarget


class CastingClockView(BaseModel):
    mode: Literal['combat', 'exploration']
    combat_id: str | None = None
    expected_turn_token: str | None = None
    expected_world_tick: int | None = None


class MendingCandidate(BaseModel):
    target: MendingTarget | MendingWorldTarget
    name: str
    description: str


class CastingProgressView(BaseModel):
    casting_id: str
    spell_name: str
    phase: Literal['casting', 'ready', 'completed', 'interrupted']
    credited_rounds: int
    required_rounds: int
    awaiting_reaction: bool
    interruption_reason: str | None = None
    target_name: str | None = None


class LongCastingView(BaseModel):
    character_id: str
    session_revision: int
    combat_revision: int
    known: bool
    clock: CastingClockView
    targets: list[MendingCandidate] = Field(default_factory=list)
    next_offset: int | None = None
    casting: CastingProgressView | None = None
    start_disabled_reason: str | None = None
    continue_disabled_reason: str | None = None
    reaction: 'ExplorationCounterView | None' = None
    reaction_actor_id: str | None = None


class ExplorationCounterOption(BaseModel):
    label: str
    spell_slot_level: int
    effect: str
    cost: str


class ExplorationCounterView(BaseModel):
    casting_id: str
    pending_reaction_id: str
    expected_world_tick: int
    context: str
    options: list[ExplorationCounterOption]


class LongCastingResult(BaseModel):
    casting_id: str
    phase: Literal['casting', 'ready', 'completed', 'interrupted']
    credited_rounds: int
    awaiting_reaction: bool
    session_revision: int
    combat_revision: int
