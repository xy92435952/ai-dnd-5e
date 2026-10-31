"""Private durable counterspell stack attached to one paid casting action."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class LongCounterFrame(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    id: str
    caster_id: str
    side: Literal['party', 'enemy']
    spell_name: str
    spell_level: int = Field(ge=0, le=9)
    answered: list[str] = Field(default_factory=list)
    countered: bool = False


class LongCounterWindow(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    version: Literal[1] = 1
    combat_id: str
    turn_token: str
    step_request: dict
    stack: list[LongCounterFrame] = Field(min_length=1, max_length=100)
    events: list[dict] = Field(default_factory=list, max_length=300)
    reactor_id: str | None = None
    reaction_id: str | None = None

    @model_validator(mode='after')
    def pending_identity(self):
        if bool(self.reactor_id) != bool(self.reaction_id):
            raise ValueError('A counterspell decision requires both actor and trigger identities')
        if len({frame.id for frame in self.stack}) != len(self.stack):
            raise ValueError('Counterspell frames require distinct identities')
        return self
