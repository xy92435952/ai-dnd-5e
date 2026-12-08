"""Offline adventure compiler inputs and the author's topology preview."""
from typing import Annotated, Any, Literal

from pydantic import Field, StringConstraints, model_validator

from schemas.authored_module import AuthoredModule
from schemas.battlefield import PropKind
from schemas.gameplay import DomainModel
from schemas.passive_whispers import PassiveWhisperSkill

BattlefieldTheme = Literal['dungeon', 'mine', 'forest', 'ruins']


class ModuleStudioCompileRequest(DomainModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    outline_text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=40000)]
    tone: str = Field(default='暗黑悬疑奇幻', max_length=120)
    level_min: int = Field(default=1, ge=1, le=20, strict=True)
    level_max: int = Field(default=3, ge=1, le=20, strict=True)
    recommended_party_size: int = Field(default=4, ge=1, le=6, strict=True)
    battlefield_theme: BattlefieldTheme = 'dungeon'

    @model_validator(mode='after')
    def ordered_levels(self):
        if self.level_min > self.level_max:
            raise ValueError('最高等级不得低于最低等级')
        return self


class StudioScene(DomainModel):
    id: str
    name: str
    order: int
    has_combat: bool
    prop_kinds: list[PropKind]
    whisper_skills: list[PassiveWhisperSkill]
    npc_names: list[str]


class StudioEdge(DomainModel):
    source: str
    target: str


class StudioCrisis(DomainModel):
    id: str
    due_minute: int
    description: str


class StudioClueLayers(DomainModel):
    party_count: int
    dm_count: int


class ModuleStudioTopology(DomainModel):
    scenes: list[StudioScene]
    edges: list[StudioEdge]
    crisis_events: list[StudioCrisis]
    clue_layers: StudioClueLayers
    monster_count: int
    reward_count: int


class ModuleStudioCompileResponse(DomainModel):
    module_package: AuthoredModule
    topology: ModuleStudioTopology


class ModuleStudioPublishRequest(DomainModel):
    module_package: dict[str, Any]
