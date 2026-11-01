"""Server-resolved learning provenance for one Mending casting."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class MendingSource(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    id: str = Field(min_length=1, max_length=80)
    spellcasting_class: str = Field(min_length=1, max_length=40)
    ability: Literal['int', 'wis', 'cha']


class MendingSourceOption(MendingSource):
    label: str
