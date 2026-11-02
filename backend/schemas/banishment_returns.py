from typing import Literal

from pydantic import BaseModel, Field


class WorldReturnCommand(BaseModel):
    character_id: str
    return_id: str = Field(min_length=1, max_length=100)
    request_id: str = Field(min_length=1, max_length=128)
    operation: Literal['return', 'end_concentration'] = 'return'


class WorldReturnEntry(BaseModel):
    id: str
    name: str
    kind: Literal['character', 'npc']
    status: Literal['active', 'waiting', 'resolving']
    description: str
    can_resolve: bool
    disabled_reason: str | None = None
    can_review_site: bool = False


class WorldBanishmentConcentration(BaseModel):
    id: str
    caster_name: str
    can_end: bool
    disabled_reason: str | None = None


class WorldReturnView(BaseModel):
    entries: list[WorldReturnEntry] = []
    concentrations: list[WorldBanishmentConcentration] = []
    session_revision: int


class WorldReturnResult(BaseModel):
    return_id: str
    status: Literal['waiting', 'awaiting_choice', 'completed', 'concentration_ended']
    message: str
    damage: int | None = None
    session_revision: int = 0
