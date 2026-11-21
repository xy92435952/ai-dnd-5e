"""Explicit living, noncreature plant facts; never inferred from wood or prose."""
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class BlightPlantApplication(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    combat_id: str
    snapshot_fingerprint: str = Field(pattern=r'^[a-f0-9]{64}$')
    outcome_fingerprint: str = Field(pattern=r'^[a-f0-9]{64}$')
    result: dict[str, Any]


class PlantProfile(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    version: Literal[1] = 1
    magical: bool | None = None
    con_save_bonus: int | None = Field(default=None, ge=-30, le=30)
    necrotic_response: Literal['normal', 'resistant', 'immune', 'vulnerable'] | None = None
    # A mixed plant/object uses object_combat HP exclusively. Nonmagical
    # withering needs no invented HP, AC, save bonus or damage response.
    hp_current: int | None = Field(default=None, ge=0, le=1000000)
    hp_max: int | None = Field(default=None, ge=1, le=1000000)
    damage_threshold: int = Field(default=0, ge=0, le=1000000)
    withered: bool = False
    geometry_revision: int = Field(default=0, ge=0)
    applications: dict[str, BlightPlantApplication] = Field(default_factory=dict)

    @model_validator(mode='after')
    def consistent_health(self):
        if ((self.hp_current is None) != (self.hp_max is None)
                or self.hp_current is not None and self.hp_current > self.hp_max):
            raise ValueError('Plant HP requires one complete, consistent current/max pair')
        return self
