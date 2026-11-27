"""Saved participants and decisions for a single paid Counterspell ability check."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


CounterspellCheckKind = Literal['bardic_counterspell_check', 'cutting_words_counterspell_check']


class CounterspellCheckParticipant(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    actor_id: str
    kind: CounterspellCheckKind
    die: str
    inspiration: dict | None = None


class CounterspellCheckDecision(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    actor_id: str
    kind: CounterspellCheckKind
    effect: dict | None = None


class CounterspellCuttingWordsCheck(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    frame_id: str
    parent_frame_id: str
    caster_id: str
    result: dict
    participants: list[CounterspellCheckParticipant] = Field(min_length=1)
    decisions: list[CounterspellCheckDecision] = Field(default_factory=list)

    @model_validator(mode='after')
    def decision_order(self):
        identities = [(participant.actor_id, participant.kind) for participant in self.participants]
        decided = [(decision.actor_id, decision.kind) for decision in self.decisions]
        if len(set(identities)) != len(identities) or decided != identities[:len(decided)]:
            raise ValueError('Counterspell decisions require the original participant order')
        return self
