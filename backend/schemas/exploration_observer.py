"""Private NPC profiles and outcomes for sensory exploration adjudication."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ExplorationObserver(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    hearing_ft: int | None = Field(default=None, ge=1, le=300)
    sight_ft: int | None = Field(default=None, ge=1, le=300)
    truesight_ft: int | None = Field(default=None, ge=1, le=300, exclude_if=lambda value: value is None)
    investigation_modifier: int | None = Field(default=None, ge=-20, le=30)
    may_speak: bool = False
    may_touch_appearance: bool = Field(default=False, exclude_if=lambda value: not value)
    disposition: Literal['guarded', 'curious', 'conversational'] = 'guarded'

    @model_validator(mode='after')
    def validate_options(self):
        if self.hearing_ft is None and self.sight_ft is None:
            raise ValueError('An exploration observer needs an authored hearing or sight range')
        if self.sight_ft is None and (self.may_speak or self.may_touch_appearance):
            raise ValueError('Interacting with a visible effect requires an authored sight range')
        if self.truesight_ft is not None and (self.sight_ft is None or self.truesight_ft > self.sight_ft):
            raise ValueError('Truesight must be within the authored sight range')
        return self


class ObserverCheck(BaseModel):
    dc: int
    d20: int = Field(ge=1, le=20)
    total: int
    discerned: bool


class ObserverRuling(BaseModel):
    option_id: Literal['listen', 'examine_sound', 'watch_image', 'examine_image', 'watch', 'ask']
    selection: Literal['model', 'fallback', 'forced_by_scene']
    check: ObserverCheck | None = None
    action_tick: int | None = Field(default=None, ge=0, exclude_if=lambda value: value is None)


class AppearanceObservation(BaseModel):
    option_id: Literal['watch_appearance', 'inspect_appearance', 'address_appearance', 'touch_appearance']
    selection: Literal['model', 'fallback', 'forced_by_scene']
    check: ObserverCheck | None = None
    action_tick: int | None = Field(default=None, ge=0, exclude_if=lambda value: value is None)
    truesight: bool = Field(default=False, exclude_if=lambda value: not value)
    tactile_discerned: bool = Field(default=False, exclude_if=lambda value: not value)

    @property
    def recognized(self) -> bool:
        return self.truesight or self.tactile_discerned or bool(self.check and self.check.discerned)
