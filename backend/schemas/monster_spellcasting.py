"""Explicit stat-block spells that use a grant instead of a spell slot."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class MonsterSpellGrant(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    id: str = Field(pattern=r'^[a-z][a-z0-9_-]{0,47}$')
    spell: str = Field(min_length=1, max_length=100)
    source: Literal['spellcasting', 'innate']
    level: int | None = Field(default=None, ge=0, le=9)
    save_dc: int | None = Field(default=None, ge=1)
    uses_per_day: int | None = Field(default=None, ge=1)
    waived_components: list[Literal['V', 'S', 'M']] = Field(default_factory=list, max_length=3)

    @model_validator(mode='after')
    def validate_usage(self):
        if self.source == 'spellcasting' and self.uses_per_day is not None:
            raise ValueError('This spellcasting grant is at will; use innate for per-day grants')
        if len(self.waived_components) != len(set(self.waived_components)):
            raise ValueError('Component waivers must be unique')
        return self
