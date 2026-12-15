from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

Gender = Literal['unspecified', 'male', 'female', 'custom']


class PortraitCrop(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    x: float = Field(default=0.5, ge=0, le=1)
    y: float = Field(default=0, ge=0, le=1)
    zoom: float = Field(default=1.8, ge=1, le=3)


class CharacterPortrait(BaseModel):
    model_config = ConfigDict(extra='forbid')
    source: Literal['auto', 'builtin', 'upload', 'emblem'] = 'auto'
    asset_id: str | None = Field(default=None, max_length=100)
    crop: PortraitCrop = Field(default_factory=PortraitCrop)

    @model_validator(mode='after')
    def check_source(self):
        if (self.source in ('builtin', 'upload')) != bool(self.asset_id):
            raise ValueError('指定立绘需要资源 ID；自动匹配和职业徽章不接受资源 ID')
        return self


MiniatureSource = Literal['auto', 'preset', 'upload', 'standee']
MiniatureFinish = Literal['paint', 'brass', 'basalt', 'ivory']
MiniaturePreset = Literal[
    'paladin', 'fighter', 'barbarian', 'rogue', 'ranger', 'monk', 'cleric', 'druid',
    'bard', 'wizard', 'sorcerer', 'warlock', 'artificer', 'keeper', 'guard', 'civilian',
    'goblin', 'orc', 'ogre', 'skeleton', 'zombie', 'ghost', 'wolf', 'spider', 'cultist',
    'mimic', 'gelatinous_cube', 'owlbear', 'rat', 'bat',
]


class CharacterMiniature(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    source: MiniatureSource = 'auto'
    preset_id: MiniaturePreset | None = None
    asset_id: str | None = Field(default=None, max_length=36)
    finish: MiniatureFinish = 'paint'
    scale: float = Field(default=1.0, ge=.6, le=1.6, strict=True)
    facing_deg: float = Field(default=0, ge=-180, le=180, strict=True)

    @model_validator(mode='after')
    def validate_binding(self):
        if (self.source == 'preset') != (self.preset_id is not None):
            raise ValueError('仅指定内置棋子时需要预设编号')
        if (self.source == 'upload') != (self.asset_id is not None):
            raise ValueError('仅使用自设棋子时需要模型编号')
        if self.asset_id is not None:
            self.asset_id = str(UUID(self.asset_id))
        return self


class MiniatureAssetResult(BaseModel):
    asset_id: str
    label: str
    byte_size: int
    triangle_count: int
    created_at: datetime


class CharacterAppearance(BaseModel):
    model_config = ConfigDict(extra='forbid')
    gender: Gender = 'unspecified'
    gender_label: str = Field(default='', max_length=40)
    appearance_description: str = Field(default='', max_length=1800)
    portrait: CharacterPortrait = Field(default_factory=CharacterPortrait)
    miniature: CharacterMiniature = Field(default_factory=CharacterMiniature)

    @model_validator(mode='after')
    def normalize_label(self):
        self.gender_label = self.gender_label.strip() if self.gender == 'custom' else ''
        return self


class AppearanceUpdate(CharacterAppearance):
    expected_appearance_revision: int = Field(ge=0)


class PortraitUploadResult(BaseModel):
    asset_id: str
    width: int
    height: int


class AppearanceResult(CharacterAppearance):
    id: str
    appearance_revision: int
