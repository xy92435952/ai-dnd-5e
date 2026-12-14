from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from schemas.character_appearance import Gender
from schemas.character_requests import CreateCharacterRequest
from schemas.passive_whispers import PassiveWhisperSkill


class SoulQuizAnswers(BaseModel):
    model_config = ConfigDict(extra='forbid')

    instinct: Literal['frontline_shield', 'shadow_precision', 'arcane_weaver',
                      'divine_or_silver_tongue'] = 'frontline_shield'
    inner_voice: Literal['insight_perception', 'investigation_arcana', 'history_religion',
                         'survival_medicine'] = 'insight_perception'
    past_mark: Literal['fallen_noble', 'exiled_scholar', 'street_survivor', 'veteran_watcher'] = 'veteran_watcher'


class QuickCharacterDraftRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    module_id: str = Field(min_length=1)
    room_session_id: str | None = Field(default=None, min_length=1)
    concept_prompt: str = Field(default='', max_length=300)
    soul_answers: SoulQuizAnswers = Field(default_factory=SoulQuizAnswers)
    gender: Gender | None = None
    preferred_name: str | None = Field(default=None, max_length=60)
    inherit_from_character_id: str | None = Field(default=None, min_length=1, max_length=100)
    seed: int | None = None


class PassiveHighlight(BaseModel):
    skill: PassiveWhisperSkill
    skill_label: str
    passive_score: int


class QuickCharacterPreview(BaseModel):
    archetype_title: str
    summary: str
    final_scores: dict[str, int]
    hp_max: int
    ac: int
    proficient_skills: list[str]
    passive_highlights: list[PassiveHighlight]
    starting_loadout_summary: str
    spell_summary: str
    standard_assignment: dict[str, int]


class QuickCharacterDraftResponse(BaseModel):
    character_request: CreateCharacterRequest
    preview: QuickCharacterPreview
