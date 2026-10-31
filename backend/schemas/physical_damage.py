"""Authored physical damage on a uniquely identified inventory object.

Descriptions are display text. Rules use only the explicit dimensions and parts,
never an LLM's inference from the item name. This does not restore item magic/HP.
"""
from pydantic import BaseModel, ConfigDict, Field, model_validator


class PhysicalBreak(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    id: str = Field(min_length=1, max_length=100)
    description: str = Field(min_length=1, max_length=300)
    dimensions_inches: list[float] = Field(min_length=3, max_length=3)
    parts_present: bool
    repaired: bool = False

    @model_validator(mode='after')
    def dimensions(self):
        from math import isfinite
        if any(not isfinite(value) or value < 0 for value in self.dimensions_inches) or max(self.dimensions_inches) <= 0:
            raise ValueError('Physical damage requires positive, finite extent')
        return self


class PhysicalDamage(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    version: int = Field(default=1, ge=1, le=1)
    breaks: list[PhysicalBreak] = Field(max_length=100)

    @model_validator(mode='after')
    def identities(self):
        if len({row.id for row in self.breaks}) != len(self.breaks):
            raise ValueError('Physical break identities must be unique')
        return self


class MendingTarget(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    item_id: str = Field(min_length=1, max_length=100)
    break_id: str = Field(min_length=1, max_length=100)
