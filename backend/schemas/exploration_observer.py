"""Private NPC profiles and outcomes for sensory exploration adjudication."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ExplorationObserver(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    hearing_ft: int | None = Field(default=None, ge=1, le=300)
    sight_ft: int | None = Field(default=None, ge=1, le=300)
    investigation_modifier: int | None = Field(default=None, ge=-20, le=30)
    may_speak: bool = False
    disposition: Literal['guarded', 'curious', 'conversational'] = 'guarded'

    @model_validator(mode='after')
    def validate_options(self):
        if self.hearing_ft is None and self.sight_ft is None:
            raise ValueError('An exploration observer needs an authored hearing or sight range')
        if self.hearing_ft is None and self.investigation_modifier is not None:
            raise ValueError('Sound examination requires an authored hearing range')
        if self.sight_ft is None and self.may_speak:
            raise ValueError('Addressing a visible magical effect requires an authored sight range')
        return self


class ObserverCheck(BaseModel):
    dc: int
    d20: int = Field(ge=1, le=20)
    total: int
    discerned: bool


class ObserverRuling(BaseModel):
    option_id: Literal['listen', 'examine_sound', 'watch', 'ask']
    selection: Literal['model', 'fallback', 'forced_by_scene']
    check: ObserverCheck | None = None
