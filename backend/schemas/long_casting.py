"""Private long-casting ledger, never a client-supplied permission or clock."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from schemas.physical_damage import CastingContact, MendingTarget, MendingWorldTarget, PhysicalSceneAnchor
from schemas.long_casting_reaction import LongCounterWindow
from schemas.mending_source import MendingSource


class LongCastingExecution(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    kind: Literal['mending']
    version: Literal[1, 2, 3, 4, 5] = 2
    target: MendingTarget | MendingWorldTarget
    target_snapshot: dict
    original_request: dict
    metamagic: Literal['distant', 'subtle'] | None = None
    sorcery_points_paid: Literal[0, 1] = 0
    learning_source: MendingSource | None = None
    contacts: list[CastingContact] = Field(default_factory=list, max_length=17)

    @model_validator(mode='after')
    def versioned_target(self):
        if (self.metamagic is not None) != (self.sorcery_points_paid == 1) or self.version < 3 and self.metamagic:
            raise ValueError('Metamagic requires a version-three paid casting')
        if (self.version >= 4) != (self.learning_source is not None):
            raise ValueError('Version-four Mending requires its original learning source')
        if self.contacts and (self.version < 5 or self.metamagic == 'distant'):
            raise ValueError('Only a version-five touch casting can record physical contact')
        if len({row.target_key for row in self.contacts}) != len(self.contacts):
            raise ValueError('Duplicate casting contact')
        if self.version == 1 and not isinstance(self.target, MendingTarget):
            raise ValueError('Version-one Mending records only support inventory targets')
        return self


class LongCastingSchedule(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    mode: Literal['combat', 'exploration']
    combat_id: str | None = None
    # Zero is the entry anchor before the caster's first round-one action.
    last_combat_round: int | None = Field(default=None, ge=0)
    last_world_tick: int | None = Field(default=None, ge=0)

    @model_validator(mode='after')
    def context(self):
        if self.mode == 'combat':
            valid = bool(self.combat_id) and self.last_combat_round is not None and self.last_world_tick is None
        else:
            valid = self.combat_id is None and self.last_combat_round is None and self.last_world_tick is not None
        if not valid:
            raise ValueError('Invalid long-casting schedule')
        return self


class CombatWorldClock(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    combat_id: str = Field(min_length=1, max_length=100)
    round_number: int = Field(ge=1)
    closed: bool = False
    condition_clock_version: Literal[1] | None = None
    contact_anchor: PhysicalSceneAnchor | None = None
    illusion_geometry_bound: bool = Field(default=False, exclude_if=lambda value: not value)


class LongCastingRecord(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    id: str = Field(min_length=1, max_length=100)
    caster_id: str = Field(min_length=1, max_length=100)
    fingerprint: str = Field(min_length=64, max_length=64)
    spell_id: str = Field(pattern=r'^5e_2014:spell:[a-z0-9-]+$')
    spell_name: str = Field(min_length=1, max_length=200)
    spell_level: int = Field(ge=0, le=9)
    target_ids: list[str] = Field(default_factory=list)
    required_rounds: int = Field(ge=2, le=144000)
    action_credits: dict[str, int] = Field(default_factory=dict)
    archived_rounds: int | None = Field(default=None, ge=0)
    receipt_evicted: bool = False
    concentration_name: str = Field(min_length=1, max_length=300)
    concentration_instance_id: str = Field(min_length=1, max_length=100)
    phase: Literal['casting', 'ready', 'completed', 'interrupted'] = 'casting'
    interruption_reason: str | None = None
    receipt: dict | None = None
    schedule: LongCastingSchedule | None = None
    execution: LongCastingExecution | None = None
    counter_window: LongCounterWindow | None = None

    @property
    def credited_rounds(self):
        return self.archived_rounds if self.archived_rounds is not None else len(self.action_credits)

    @model_validator(mode='after')
    def validate_progress(self):
        count = self.credited_rounds
        archived = self.archived_rounds is not None
        if self.execution and (self.spell_id != '5e_2014:spell:mending' or self.spell_level != 0):
            raise ValueError('Long-casting executor does not match the saved spell')
        if (count > self.required_rounds
                or not archived and set(self.action_credits.values()) != set(range(1, count + 1))
                or archived and (self.action_credits or self.phase in {'casting', 'ready'})
                or self.receipt_evicted and (not archived or self.phase != 'completed' or self.receipt is not None)
                or any(not key or len(key) > 200 for key in self.action_credits)
                or self.phase == 'casting' and count >= self.required_rounds
                or self.phase in {'ready', 'completed'} and count != self.required_rounds
                or (self.phase == 'interrupted') != bool(self.interruption_reason)
                or (self.phase == 'completed' and not self.receipt_evicted) != (self.receipt is not None)):
            raise ValueError('Invalid long-casting progress or terminal state')
        return self
