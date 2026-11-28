"""Authored physical damage on a uniquely identified inventory object.

Descriptions are display text. Rules use only the explicit dimensions and parts,
never an LLM's inference from the item name. This does not restore item magic/HP.
"""
from pydantic import BaseModel, ConfigDict, Field, model_validator
from typing import Literal


class PhysicalBreak(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    id: str = Field(min_length=1, max_length=100)
    description: str = Field(min_length=1, max_length=300)
    dimensions_inches: list[float] = Field(min_length=3, max_length=3)
    parts_present: bool
    repaired: bool = False
    required_part_ids: list[str] = Field(default_factory=list, max_length=16)

    @model_validator(mode='after')
    def dimensions(self):
        from math import isfinite
        if any(not isfinite(value) or value < 0 for value in self.dimensions_inches) or max(self.dimensions_inches) <= 0:
            raise ValueError('Physical damage requires positive, finite extent')
        if (len(set(self.required_part_ids)) != len(self.required_part_ids)
                or any(not value or len(value) > 100 for value in self.required_part_ids)
                or self.required_part_ids and self.parts_present):
            raise ValueError('Explicit missing parts need distinct identities and parts_present=false')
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


class MendingWorldTarget(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    kind: Literal['world']
    entity_id: str = Field(min_length=1, max_length=100)
    break_id: str = Field(min_length=1, max_length=100)


class PhysicalPart(BaseModel):
    """One authored fragment; inventory ownership is resolved by its live ID."""
    model_config = ConfigDict(extra='forbid', strict=True)
    target: MendingTarget | MendingWorldTarget
    weight_lb: float = Field(ge=0, le=1000, allow_inf_nan=False)
    item_id: str | None = Field(default=None, min_length=1, max_length=100)
    joined: bool = False


class PhysicalCreature(BaseModel):
    """Runtime body identity, never a monster-template or narrative alias."""
    model_config = ConfigDict(extra='forbid', strict=True)
    actor_id: str = Field(min_length=1, max_length=100)


def authored_construct_damage(monster):
    """Only explicit construct stat blocks can supply reusable body damage."""
    kind = monster.get('type') or monster.get('creature_type') or monster.get('creatureType')
    if not isinstance(kind, str) or kind.strip().lower() not in {'construct', '构装体'}:
        raise ValueError('Physical body damage requires an explicit construct type')
    if not isinstance(monster.get('name'), str) or not 1 <= len(monster['name']) <= 80:
        raise ValueError('Damaged construct names must contain 1 to 80 characters')
    damage = PhysicalDamage.model_validate(monster['physical_damage'])
    if any(row.required_part_ids for row in damage.breaks):
        raise ValueError('Shared monster templates cannot own world fragments; author a unique world construct instead')
    return damage


class TouchPosition(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    x: int = Field(ge=0, le=199)
    y: int = Field(ge=0, le=199)
    # Existing battle maps are two dimensional. Explicit heights are in feet.
    z: float = Field(default=0, ge=0, le=10000, allow_inf_nan=False)


class CastingContact(BaseModel):
    """Private proof of the physical contact used to begin one casting."""
    model_config = ConfigDict(extra='forbid', strict=True)
    target_key: str = Field(min_length=1, max_length=110)
    holder_id: str = Field(min_length=1, max_length=100)
    frame: str = Field(pattern=r'^[a-f0-9]{64}$')
    origin: TouchPosition
    destination: TouchPosition


class PhysicalSceneAnchor(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    scene: str | None
    location_id: str | None
    plane: str = Field(min_length=1, max_length=100)


class PhysicalScene(PhysicalSceneAnchor):
    """Trusted exploration geometry, never a player's claimed distance.

    Exact scene/location/plane anchors prevent reuse after travel. Positions use
    the existing five-foot grid convention; missing geometry never means touch.
    """
    positions: dict[str, TouchPosition] = Field(default_factory=dict, max_length=300)
    grid_data: dict[str, str] = Field(default_factory=dict, max_length=40000)
    # Absent in old saves; no bounds are inferred from the occupied positions.
    width: int | None = Field(default=None, ge=1, le=40)
    height: int | None = Field(default=None, ge=1, le=40)


class MendingContactPreparation(BaseModel):
    """One explicit tactile inspection, private to its current character."""
    model_config = ConfigDict(extra='forbid', strict=True)
    purpose: Literal['inspection', 'search'] = 'inspection'
    target: MendingTarget | MendingWorldTarget | None = None
    target_snapshot: PhysicalBreak | None = None
    contacts: list[CastingContact] = Field(max_length=300)

    @model_validator(mode='after')
    def inspection_target(self):
        if self.purpose == 'inspection':
            if self.target is None or self.target_snapshot is None or len(self.contacts) > 17:
                raise ValueError('An inspection requires its original break and at most seventeen contacts')
        elif self.target is not None or self.target_snapshot is not None:
            raise ValueError('A physical search does not preselect a repairable break')
        return self
