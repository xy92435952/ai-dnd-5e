"""Host attestation of occupancy, never client-authored terrain or return points."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class SitePoint(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    x: int = Field(ge=0, le=39)
    y: int = Field(ge=0, le=39)


class SiteOccupant(BaseModel):
    id: str
    name: str
    previous_position: SitePoint | None = None


class SiteOrigin(BaseModel):
    """Read-only historical anchor; legacy formations may be outside the board."""
    model_config = ConfigDict(extra='forbid', strict=True)
    x: int
    y: int


class SourceFrame(BaseModel):
    width: int
    height: int


class FrameTranslation(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    x: int = Field(ge=-39, le=39)
    y: int = Field(ge=-39, le=39)
    confirmed: Literal[True]


class SiteReviewView(BaseModel):
    return_id: str
    token: str
    width: int
    height: int
    origin: SiteOrigin
    blocked: list[SitePoint]
    occupants: list[SiteOccupant]
    session_revision: int
    source_frame: SourceFrame | None = None


class SitePlacement(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    id: str = Field(min_length=1, max_length=100)
    position: SitePoint | None
    confirmed: Literal[True]


class SiteReviewCommand(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    return_id: str = Field(min_length=1, max_length=100)
    request_id: str = Field(min_length=1, max_length=128)
    token: str = Field(min_length=64, max_length=64)
    occupants: list[SitePlacement] = Field(max_length=300)
    allow_private_ruling: bool = False
    allow_legacy_repair: bool = False
    frame_translation: FrameTranslation | None = None


class SiteReviewResult(BaseModel):
    return_id: str
    message: str
    status: Literal['reviewed', 'no_space']
    session_revision: int
