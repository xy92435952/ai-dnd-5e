"""Private durable counterspell stack attached to one paid casting action."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from schemas.counterspell_cutting_words import CounterspellCuttingWordsCheck


class LongCounterFrame(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    id: str
    caster_id: str
    side: Literal['party', 'enemy']
    spell_name: str
    spell_level: int = Field(ge=0, le=9)
    answered: list[str] = Field(default_factory=list)
    countered: bool = False
    metamagic: Literal['subtle'] | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode='after')
    def subtle_reaction_only(self):
        if self.metamagic:
            floors = {'Counterspell': 3, '护盾术': 1, '吸收元素': 1, 'Hellish Rebuke': 1}
            if self.side != 'party' or self.spell_level < floors.get(self.spell_name, 10):
                raise ValueError('Subtle Spell must belong to an eligible paid character reaction')
        return self


class LongCounterCheck(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    frame_id: str
    parent_frame_id: str
    result: dict
    inspiration: dict


class LongCounterChoiceReceipt(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    key: str
    actor_id: str
    fingerprint: str


class LongCounterWindow(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    version: Literal[1] = 1
    mode: Literal['combat', 'exploration'] = 'combat'
    exploration_anchor: list[str | None] | None = Field(default=None, min_length=3, max_length=3)
    combat_id: str
    turn_token: str
    step_request: dict
    stack: list[LongCounterFrame] = Field(min_length=1, max_length=100)
    events: list[dict] = Field(default_factory=list, max_length=300)
    choice_receipts: list[LongCounterChoiceReceipt] = Field(
        default_factory=list, max_length=300, exclude_if=lambda value: not value)
    reactor_id: str | None = None
    reaction_id: str | None = None
    check: LongCounterCheck | None = Field(default=None, exclude_if=lambda value: value is None)
    cutting_words_check: CounterspellCuttingWordsCheck | None = Field(
        default=None, exclude_if=lambda value: value is None)

    @model_validator(mode='after')
    def pending_identity(self):
        if bool(self.reactor_id) != bool(self.reaction_id):
            raise ValueError('A counterspell decision requires both actor and trigger identities')
        if len({frame.id for frame in self.stack}) != len(self.stack):
            raise ValueError('Counterspell frames require distinct identities')
        if self.check is not None and (len(self.stack) < 2 or self.reactor_id != self.stack[-1].caster_id
                or self.check.frame_id != self.stack[-1].id or self.check.parent_frame_id != self.stack[-2].id):
            raise ValueError('A paid Counterspell check must match the final two frames')
        check = self.cutting_words_check
        if check is not None:
            seat = len(check.decisions)
            if (self.check is not None or len(self.stack) < 2 or seat >= len(check.participants)
                    or check.participants[seat].actor_id != self.reactor_id
                    or check.frame_id != self.stack[-1].id or check.parent_frame_id != self.stack[-2].id
                    or check.caster_id != self.stack[-1].caster_id):
                raise ValueError('A Counterspell modifier sequence must match the paid frames and current participant')
        return self


class ExplorationReactionClock(BaseModel):
    """Private reaction budget shared by all casting actions in one world tick."""
    model_config = ConfigDict(extra='forbid', strict=True)
    world_tick: int = Field(ge=0)
    used: list[str] = Field(default_factory=list)
    observed: list[str] = Field(default_factory=list)


class ExplorationCounterChoice(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    request_id: str = Field(min_length=1, max_length=100)
    character_id: str = Field(min_length=1, max_length=100)
    casting_id: str = Field(min_length=1, max_length=100)
    pending_reaction_id: str = Field(min_length=1, max_length=100)
    expected_world_tick: int = Field(ge=0)
    reaction_type: Literal['counterspell', 'decline', 'bardic_counterspell_check', 'cutting_words_counterspell_check']
    spell_slot_level: int | None = Field(default=None, ge=3, le=9)
    metamagic: Literal['subtle'] | None = Field(default=None, exclude_if=lambda value: value is None)
    target_id: str | None = Field(default=None, min_length=1, max_length=100, exclude_if=lambda value: value is None)

    @model_validator(mode='after')
    def choice(self):
        if self.metamagic is not None and self.reaction_type != 'counterspell':
            raise ValueError('Only Counterspell can choose Subtle Spell')
        if (self.reaction_type == 'counterspell') != (self.spell_slot_level is not None):
            raise ValueError('Select a slot only when casting Counterspell')
        if self.reaction_type in {'bardic_counterspell_check', 'cutting_words_counterspell_check'} and self.target_id is None:
            raise ValueError('Identify the original Counterspell target')
        return self
