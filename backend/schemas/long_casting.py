"""Private long-casting ledger, never a client-supplied permission or clock."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class LongCastingRecord(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    id: str = Field(min_length=1, max_length=100)
    caster_id: str = Field(min_length=1, max_length=100)
    fingerprint: str = Field(min_length=64, max_length=64)
    spell_id: str = Field(pattern=r'^5e_2014:spell:[a-z0-9-]+$')
    spell_name: str = Field(min_length=1, max_length=200)
    spell_level: int = Field(ge=0, le=9)
    target_ids: list[str] = Field(default_factory=list)
    required_rounds: int = Field(ge=2, le=144000)
    action_credits: dict[str, int] = Field(default_factory=dict)
    concentration_name: str = Field(min_length=1, max_length=300)
    concentration_instance_id: str = Field(min_length=1, max_length=100)
    phase: Literal['casting', 'ready', 'completed', 'interrupted'] = 'casting'
    interruption_reason: str | None = None
    receipt: dict | None = None

    @model_validator(mode='after')
    def validate_progress(self):
        count = len(self.action_credits)
        if (count > self.required_rounds or set(self.action_credits.values()) != set(range(1, count + 1))
                or any(not key or len(key) > 200 for key in self.action_credits)
                or self.phase == 'casting' and count >= self.required_rounds
                or self.phase in {'ready', 'completed'} and count != self.required_rounds
                or (self.phase == 'interrupted') != bool(self.interruption_reason)
                or (self.phase == 'completed') != (self.receipt is not None)):
            raise ValueError('Invalid long-casting progress or terminal state')
        return self
