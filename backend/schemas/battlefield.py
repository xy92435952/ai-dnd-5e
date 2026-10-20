"""Small reusable terrain vocabulary, backed by the existing grid rules."""
from typing import Literal
from pydantic import Field, model_validator
from schemas.gameplay import DomainModel
from schemas.encounter_objective import ObjectiveCell


class BattlefieldCell(ObjectiveCell):
    terrain: Literal['wall', 'total_cover', 'half_cover', 'three_quarters_cover', 'difficult', 'hazard']
    label: str = Field(min_length=1, max_length=80)
    description: str = Field(default='', max_length=300)
    damage_dice: str | None = Field(default=None, pattern=r'^[1-4]d(4|6|8|10|12)$')
    damage_type: Literal['fire', 'cold', 'acid', 'poison', 'piercing', 'slashing', 'bludgeoning'] | None = None

    @model_validator(mode='after')
    def damage_only_on_hazards(self):
        if self.terrain != 'hazard' and (self.damage_dice or self.damage_type):
            raise ValueError('only hazards can deal damage')
        return self


class AuthoredBattlefield(DomainModel):
    theme: Literal['dungeon', 'mine', 'forest', 'ruins'] = 'dungeon'
    cells: list[BattlefieldCell] = Field(default_factory=list, max_length=160)

    @model_validator(mode='after')
    def unique_cells(self):
        if len({(c.x, c.y) for c in self.cells}) != len(self.cells):
            raise ValueError('battlefield cells must be unique')
        return self
