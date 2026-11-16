"""Trusted object statistics and durable damage, never inferred from prose."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ObjectDamageResult(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    id: str
    name: str
    target_kind: Literal['object'] = 'object'
    hp_before: int = Field(ge=0)
    hp_current: int = Field(ge=0)
    hp_max: int = Field(ge=1)
    damage: int = Field(ge=0)
    damage_type: Literal['fire', 'thunder'] = 'fire'
    burning: bool
    ignited: bool
    destroyed: bool


class ObjectDamageApplication(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    combat_id: str
    requested_damage: int = Field(ge=0)
    hit: bool | None = None
    damage_type: Literal['fire', 'thunder'] = 'fire'
    snapshot_fingerprint: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    result: ObjectDamageResult


class ObjectCombatProfile(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    version: Literal[1] = 1
    material: str = Field(min_length=1, max_length=100)
    ac: int = Field(ge=0, le=100)
    hp_max: int = Field(ge=1, le=1000000)
    hp_current: int = Field(ge=0, le=1000000)
    flammable: bool
    worn_or_carried: bool
    damage_threshold: int = Field(default=0, ge=0, le=1000000)
    fire_response: Literal['normal', 'resistant', 'immune', 'vulnerable'] = 'normal'
    # Unknown in pre-Shatter saves; absence is never a nonmagical/normal fact.
    magical: bool | None = None
    thunder_response: Literal['normal', 'resistant', 'immune', 'vulnerable'] | None = None
    # Only a uniquely identified world NPC can supply a moving carrier position.
    carrier_entity_id: str | None = Field(default=None, min_length=1, max_length=100)
    # Runtime mechanics only. No unspecified recurring burn damage or spread.
    burning: bool = False
    geometry_revision: int = Field(default=0, ge=0)
    applications: dict[str, ObjectDamageApplication] = Field(default_factory=dict)

    @model_validator(mode='after')
    def consistent_facts(self):
        if not self.material.strip() or self.hp_current > self.hp_max:
            raise ValueError('Object material and current/max HP must be explicitly valid')
        if self.carrier_entity_id and not self.worn_or_carried:
            raise ValueError('An object with a carrier must be worn or carried')
        return self
