"""Intent-only movement toward a known entity, never client-supplied geometry."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class ApproachTarget(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    kind: Literal['world', 'character', 'ground']
    id: str = Field(min_length=1, max_length=100)


class ApproachCommand(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    request_id: str = Field(min_length=1, max_length=100)
    character_id: str = Field(min_length=1, max_length=100)
    target: ApproachTarget
    mode: Literal['walk', 'crawl'] = 'walk'
    operation: Literal['approach', 'collect_part', 'wake', 'collect_ground'] = 'approach'
    expected_world_tick: int = Field(ge=0)
    expected_session_revision: int = Field(ge=0)


class ApproachCandidate(BaseModel):
    target: ApproachTarget
    name: str
    within_touch: bool
    reaches_this_step: bool
    distance_feet: int | None = None
    movement_cost_feet: float | None = None
    blocked_reason: str | None = None
    is_loose_part: bool = False
    collect_disabled_reason: str | None = None
    is_magically_asleep: bool = False
    wake_disabled_reason: str | None = None


class ApproachView(BaseModel):
    character_id: str
    session_revision: int
    world_tick: int
    available: bool
    mode: Literal['walk', 'crawl']
    speed_feet: int
    stands_up: bool
    continuing_cast: bool
    disabled_reason: str | None = None
    targets: list[ApproachCandidate] = Field(default_factory=list)
    next_offset: int | None = None


class ApproachResult(BaseModel):
    request_id: str
    status: Literal['moved', 'already_close', 'interrupted', 'collected', 'woken']
    target_name: str
    reached: bool
    distance_feet: int
    movement_cost_feet: float
    elapsed_seconds: int
    narration: str
    session_revision: int
