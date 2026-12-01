"""Exploration cantrips with a fixed mechanical effect and bounded narration."""
from typing import ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

from schemas.exploration_observer import ObserverRuling
from schemas.physical_damage import PhysicalSceneAnchor, TouchPosition

NarrativeSpell = Literal['minor-illusion', 'prestidigitation', 'mage-hand']


class CantripIntent(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    counter_engine: ClassVar[str] = 'exploration_narrative_cantrip'
    spell_level: ClassVar[int] = 0

    character_id: str = Field(min_length=1, max_length=100)
    request_id: str = Field(min_length=1, max_length=80)
    expected_world_tick: int = Field(ge=0)
    expected_session_revision: int = Field(ge=0)
    spell: NarrativeSpell
    point: TouchPosition | None = None
    object_id: str | None = Field(default=None, min_length=1, max_length=100)
    intent: str = Field(default='', max_length=200)


class ActiveCantrip(BaseModel):
    spell: NarrativeSpell
    point: TouchPosition
    option_id: str
    expires_at_tick: int = Field(ge=0)


class StoredCantrip(ActiveCantrip):
    caster_id: str
    anchor: PhysicalSceneAnchor
    observer_rulings: dict[str, ObserverRuling] = Field(default_factory=dict, exclude_if=lambda value: not value)


class CantripResult(BaseModel):
    request_id: str
    status: Literal['resolved', 'interrupted', 'pending_counterspell', 'countered']
    spell: NarrativeSpell
    narration: str
    world_tick: int
    session_revision: int
    elapsed_seconds: int = 0
    selection: Literal['model', 'fallback'] | None = None
    option_id: str | None = None
    expires_at_tick: int | None = None
    object_cleaned: bool = False


class CantripBoard(BaseModel):
    width: int
    height: int
    origin: TouchPosition


class CleanableObject(BaseModel):
    id: str
    name: str


class CantripView(BaseModel):
    world_tick: int
    session_revision: int
    spells: list[NarrativeSpell] = Field(default_factory=list)
    board: CantripBoard | None = None
    cleanable_objects: list[CleanableObject] = Field(default_factory=list)
    active: list[ActiveCantrip] = Field(default_factory=list)
    disabled_reason: str | None = None
