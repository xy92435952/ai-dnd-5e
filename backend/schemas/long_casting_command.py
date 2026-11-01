"""Explicit commands bind long casting to one actor and authoritative clock."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from schemas.physical_damage import MendingTarget, MendingWorldTarget


class LongCastingContext(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    request_id: str = Field(min_length=1, max_length=100)
    character_id: str = Field(min_length=1, max_length=100)
    mode: Literal['combat', 'exploration']
    combat_id: str | None = None
    expected_turn_token: str | None = None
    expected_world_tick: int | None = Field(default=None, ge=0)

    @model_validator(mode='after')
    def context(self):
        if self.mode == 'combat':
            valid = bool(self.combat_id and self.expected_turn_token) and self.expected_world_tick is None
        else:
            valid = self.combat_id is None and self.expected_turn_token is None and self.expected_world_tick is not None
        if not valid:
            raise ValueError('Casting step must identify exactly one authoritative game clock')
        return self


class LongCastingStep(LongCastingContext):
    casting_id: str = Field(min_length=1, max_length=100)


class MendingStart(LongCastingContext):
    spell_name: str = Field(min_length=1, max_length=200)
    target: MendingTarget | MendingWorldTarget
    metamagic: Literal['distant', 'subtle'] | None = None
    learning_source: str | None = Field(default=None, min_length=1, max_length=80)


class MendingTouch(LongCastingContext):
    target: MendingTarget | MendingWorldTarget


class TactileSearch(LongCastingContext):
    direction: Literal['here', 'north', 'northeast', 'east', 'southeast', 'south', 'southwest', 'west', 'northwest']


class LongCastingCancel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    request_id: str = Field(min_length=1, max_length=100)
    character_id: str = Field(min_length=1, max_length=100)
    casting_id: str = Field(min_length=1, max_length=100)
