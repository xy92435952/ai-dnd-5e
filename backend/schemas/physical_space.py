"""Author-defined exploration geometry; party slots never contain save IDs."""
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from schemas.physical_damage import TouchPosition


class AuthoredPhysicalSpace(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    width: int = Field(ge=1, le=40)
    height: int = Field(ge=1, le=40)
    plane: str = Field(default='material', min_length=1, max_length=100)
    party_start: list[TouchPosition] = Field(min_length=1, max_length=6)
    entities: dict[str, TouchPosition] = Field(default_factory=dict, max_length=294)
    grid_data: dict[str, Literal['wall', 'total_cover', 'difficult']] = Field(default_factory=dict, max_length=1600)

    @model_validator(mode='after')
    def layout(self):
        for key in self.grid_data:
            if not re.fullmatch(r'(0|[1-9][0-9]*)_(0|[1-9][0-9]*)', key):
                raise ValueError('physical grid keys must use canonical x_y integers')
            x, y = map(int, key.split('_'))
            if x >= self.width or y >= self.height:
                raise ValueError('physical terrain must be within the layout bounds')
        starts = [(p.x, p.y, p.z) for p in self.party_start]
        if len(set(starts)) != len(starts):
            raise ValueError('physical party starting positions must not overlap')
        for position in [*self.party_start, *self.entities.values()]:
            if position.x >= self.width or position.y >= self.height:
                raise ValueError('physical positions must be within the layout bounds')
            if self.grid_data.get(f'{position.x}_{position.y}') in {'wall', 'total_cover'}:
                raise ValueError('physical positions need an accessible cell, including object touch points')
        return self
