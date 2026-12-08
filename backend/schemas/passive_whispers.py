"""Input candidates and viewer-safe passive whisper receipts."""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints, ValidationError

PassiveWhisperSkill = Literal[
    'insight', 'perception', 'investigation', 'arcana', 'religion',
    'history', 'nature', 'survival', 'medicine',
]
SKILL_LABELS: dict[PassiveWhisperSkill, str] = {
    'insight': '洞悉', 'perception': '察觉', 'investigation': '调查',
    'arcana': '奥秘', 'religion': '宗教', 'history': '历史',
    'nature': '自然', 'survival': '求生', 'medicine': '医药',
}


class PassiveWhisperCandidate(BaseModel):
    skill: PassiveWhisperSkill
    dc: Annotated[int, Field(strict=True, ge=8, le=25)]
    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class AuthoredPassiveWhisper(PassiveWhisperCandidate, extra='forbid'):
    id: str | None = Field(default=None, min_length=1, exclude_if=lambda value: value is None)


class PassiveWhisperResult(BaseModel):
    kind: Literal['passive_whisper'] = 'passive_whisper'
    skill: PassiveWhisperSkill
    skill_label: str
    passive_score: int
    character_id: str
    character_name: str
    shared: bool
    shared_by_user_id: str | None = Field(default=None, exclude_if=lambda value: value is None)


class SkillWhisperView(BaseModel):
    id: str
    role: Literal['whisper'] = 'whisper'
    log_type: Literal['skill_whisper'] = 'skill_whisper'
    content: str
    visibility: dict[str, Any]
    dice_result: PassiveWhisperResult
    created_at: str | None = None


def normalize_skill_whispers(value: Any) -> list[dict[str, Any]]:
    candidates = []
    if isinstance(value, list):
        for row in value:
            try:
                candidates.append(PassiveWhisperCandidate.model_validate(row).model_dump())
            except ValidationError:
                continue
            if len(candidates) == 2:
                break
    return candidates
