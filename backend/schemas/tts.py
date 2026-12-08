from typing import Literal

from pydantic import BaseModel, Field

TTSRole = Literal['dm', 'npc', 'companion', 'whisper']


class TTSCapabilitiesResponse(BaseModel):
    enabled: bool
    configured: bool
    provider: str
    voices: dict[TTSRole, str]
    max_chars: int


class TTSSynthesizeRequest(BaseModel):
    text: str = Field(min_length=1, max_length=600)
    role: TTSRole = 'dm'
    voice: str | None = Field(default=None, max_length=64)
