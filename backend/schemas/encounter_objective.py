from typing import Literal
from pydantic import Field, model_validator
from schemas.gameplay import DomainModel


class ObjectiveCell(DomainModel):
    x: int = Field(ge=0, lt=20, strict=True)
    y: int = Field(ge=0, lt=12, strict=True)


class EncounterObjective(DomainModel):
    id: str = Field(min_length=1, max_length=80, pattern=r'^[a-zA-Z0-9_-]+$')
    title: str = Field(min_length=1, max_length=120)
    kind: Literal['hold_rounds', 'reach_zone']
    rounds: int | None = Field(default=None, ge=1, le=20, strict=True)
    cells: list[ObjectiveCell] = Field(default_factory=list, max_length=40)

    @model_validator(mode='after')
    def validate_kind(self):
        if self.kind == 'hold_rounds' and (self.rounds is None or self.cells):
            raise ValueError('hold_rounds requires rounds and no cells')
        if self.kind == 'reach_zone' and (not self.cells or self.rounds is not None):
            raise ValueError('reach_zone requires cells and no rounds')
        if len({(c.x, c.y) for c in self.cells}) != len(self.cells):
            raise ValueError('objective cells must be unique')
        return self


class ObjectiveProgress(DomainModel):
    id: str
    title: str
    kind: Literal['hold_rounds', 'reach_zone']
    current: int
    target: int
    condition_met: bool
    scope: Literal['progress_only'] = 'progress_only'
