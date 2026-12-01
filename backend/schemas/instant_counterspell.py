"""Private reaction stack for one already-paid ordinary spell."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from schemas.counterspell_cutting_words import CounterspellCuttingWordsCheck
from schemas.long_casting_reaction import LongCounterFrame


class InstantCounterCheck(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    version: Literal[1] = 1
    finished_frame_id: str
    parent_frame_id: str
    counter_reaction_id: str
    check: dict
    fingerprint: str


class InstantCounterWindow(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    version: Literal[1] = 1
    engine: Literal['player', 'ai', 'ready', 'defense', 'spell_defense', 'world_absorb',
                    'exploration_trap_absorb', 'exploration_trap_shield', 'exploration_feather_fall',
                    'exploration_mage_armor', 'exploration_sleep', 'exploration_color_spray',
                    'exploration_narrative_cantrip'] = 'player'
    mode: Literal['combat', 'exploration'] = 'combat'
    exploration_anchor: list[str | None] | None = Field(default=None, min_length=3, max_length=3)
    combat_id: str
    turn_token: str
    caster_id: str
    pending_spell_id: str
    cast_state: dict
    pending_snapshot: dict
    concentration_id: str | None = None
    stack: list[LongCounterFrame] = Field(min_length=1, max_length=100)
    events: list[dict] = Field(default_factory=list, max_length=300)
    choices: list[dict] = Field(default_factory=list, max_length=100)
    reactor_id: str | None = None
    reaction_id: str | None = None
    counterspell_modes: list[Literal['subtle'] | None] | None = Field(
        default=None, exclude_if=lambda value: value is None)
    bardic_check: InstantCounterCheck | None = None
    cutting_words_check: CounterspellCuttingWordsCheck | None = Field(default=None, exclude_if=lambda value: value is None)
    cutting_words_fingerprint: str | None = Field(default=None, exclude_if=lambda value: value is None)
    cutting_words_prompt: dict | None = Field(default=None, exclude_if=lambda value: value is None)
    outcome: Literal['countered', 'resolved', 'cancelled'] | None = None
