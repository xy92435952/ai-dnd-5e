"""Private continuation of a previously authorized, timed character activity."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class ExplorationActivity(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    id: str = Field(min_length=1, max_length=100)
    character_id: str = Field(min_length=1, max_length=100)
    request_id: str = Field(min_length=1, max_length=100)
    kind: Literal['observation', 'preparation', 'narrative', 'weapon_bond', 'pact_tome']
    fingerprint: str
    context: dict = Field(default_factory=dict)
    original_command: dict | None = None
    started_at_tick: int = Field(ge=0)
    last_world_tick: int = Field(ge=0)
    required_rounds: int = Field(ge=0, le=14400)
    elapsed_rounds: int = Field(default=0, ge=0)
    phase: Literal['running', 'waiting', 'completed', 'interrupted'] = 'running'
    interruption_reason: str | None = None

    @model_validator(mode='after')
    def progress(self):
        if (self.elapsed_rounds > self.required_rounds or self.last_world_tick < self.started_at_tick
                or self.phase == 'completed' and self.elapsed_rounds != self.required_rounds
                or (self.phase == 'interrupted') != bool(self.interruption_reason)):
            raise ValueError('Invalid exploration activity progress')
        return self


class ExplorationActivitySummary(BaseModel):
    id: str
    kind: Literal['observation', 'preparation', 'narrative', 'weapon_bond', 'pact_tome']
    character_id: str
    elapsed_seconds: int = Field(ge=0)
    remaining_seconds: int = Field(ge=0)


class PendingActivityCommand(BaseModel):
    method: Literal['post', 'patch']
    path: Literal['know-your-enemy', 'prepared-spells', 'narrative-activity', 'weapon-bond', 'pact-tome/replacement']
    body: dict
    activity: ExplorationActivitySummary


class CancelExplorationActivity(BaseModel):
    model_config = ConfigDict(extra='forbid')
    activity_id: str = Field(min_length=1, max_length=100)


class ContinueNarrativeActivity(CancelExplorationActivity):
    """An immutable activity identity; no client time or generated effects."""
