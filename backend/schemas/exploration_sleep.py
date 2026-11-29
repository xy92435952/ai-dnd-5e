"""Public area spell aiming for the current exploration character."""
from typing import ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

from schemas.physical_damage import TouchPosition


class ExplorationSleepBoard(BaseModel):
    width: int
    height: int
    origin: TouchPosition


class ExplorationSleepTarget(BaseModel):
    name: str


class ExplorationSleepPreview(BaseModel):
    actual_center: TouchPosition
    targets: list[ExplorationSleepTarget] = Field(default_factory=list)


class ExplorationSleepView(BaseModel):
    world_tick: int
    session_revision: int
    board: ExplorationSleepBoard | None = None
    slot_levels: list[int] = Field(default_factory=list)
    magic_initiate: bool = False
    subtle: bool = False
    disabled_reason: str | None = None
    preview: ExplorationSleepPreview | None = None



class ExplorationAreaSpellCommand(BaseModel):
    spell_name: ClassVar[str]
    receipt_prefix: ClassVar[str]
    counter_engine: ClassVar[str]
    model_config = ConfigDict(extra='forbid', strict=True)
    character_id: str = Field(min_length=1, max_length=100)
    request_id: str = Field(min_length=1, max_length=128)
    expected_session_revision: int = Field(ge=0)
    expected_world_tick: int = Field(ge=0)
    spell_level: int = Field(ge=1, le=9)
    resource: Literal['slot', 'magic_initiate'] = 'slot'
    metamagic: Literal['subtle'] | None = None


class ExplorationSleepCommand(ExplorationAreaSpellCommand):
    spell_name = '睡眠'
    receipt_prefix = 'exploration-sleep'
    counter_engine = 'exploration_sleep'
    center: TouchPosition


ConeDirection = Literal['-1_-1', '0_-1', '1_-1', '-1_0', '1_0', '-1_1', '0_1', '1_1']


class ExplorationColorSprayCommand(ExplorationAreaSpellCommand):
    spell_name = '七彩喷射'
    receipt_prefix = 'exploration-color-spray'
    counter_engine = 'exploration_color_spray'
    direction: ConeDirection
    include_origin: bool = False


class ExplorationSleepResult(BaseModel):
    request_id: str
    status: Literal['resolved', 'interrupted', 'countered', 'pending_counterspell']
    narration: str
    world_tick: int
    session_revision: int
    elapsed_seconds: int
    actual_center: TouchPosition | None = None
    rolls: list[int] = Field(default_factory=list)
    affected_names: list[str] = Field(default_factory=list)
    remaining_slots: dict[str, int] = Field(default_factory=dict)
