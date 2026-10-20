from typing import Literal
from pydantic import Field, model_validator
from schemas.gameplay import DomainModel


class ObjectiveCell(DomainModel):
    x: int = Field(ge=0, lt=20, strict=True)
    y: int = Field(ge=0, lt=12, strict=True)


class EncounterObjective(DomainModel):
    id: str = Field(min_length=1, max_length=80, pattern=r'^[a-zA-Z0-9_-]+$')
    title: str = Field(min_length=1, max_length=120)
    kind: Literal['hold_rounds', 'reach_zone', 'hold_then_reach']
    rounds: int | None = Field(default=None, ge=1, le=20, strict=True)
    cells: list[ObjectiveCell] = Field(default_factory=list, max_length=40)
    resolution: Literal['progress_only', 'automatic'] = 'progress_only'
    deadline_round: int | None = Field(default=None, ge=1, le=40, strict=True)
    reward_ids: list[str] = Field(default_factory=list, max_length=10)
    success_text: str = Field(default='', max_length=500)
    failure_text: str = Field(default='', max_length=500)

    @model_validator(mode='after')
    def validate_kind(self):
        if self.kind == 'hold_rounds' and (self.rounds is None or self.cells):
            raise ValueError('hold_rounds requires rounds and no cells')
        if self.kind == 'reach_zone' and (not self.cells or self.rounds is not None):
            raise ValueError('reach_zone requires cells and no rounds')
        if self.kind == 'hold_then_reach' and (not self.cells or self.rounds is None):
            raise ValueError('hold_then_reach requires rounds and cells')
        if self.deadline_round is not None and self.rounds is not None and self.deadline_round <= self.rounds:
            raise ValueError('deadline must leave time after the hold phase')
        if self.resolution != 'automatic' and (self.deadline_round is not None or self.reward_ids):
            raise ValueError('deadlines and rewards require automatic resolution')
        if len(set(self.reward_ids)) != len(self.reward_ids) or any(not i.strip() or len(i) > 100 for i in self.reward_ids):
            raise ValueError('reward ids must be unique non-empty ids of at most 100 characters')
        if len({(c.x, c.y) for c in self.cells}) != len(self.cells):
            raise ValueError('objective cells must be unique')
        return self


class ObjectiveProgress(DomainModel):
    id: str
    title: str
    kind: Literal['hold_rounds', 'reach_zone', 'hold_then_reach']
    current: int
    target: int
    condition_met: bool
    scope: Literal['progress_only', 'automatic'] = 'progress_only'
    phase: Literal['hold', 'reach'] = 'hold'
    completed_rounds: int = 0
    deadline_round: int | None = None
