"""Server-owned, versioned 2014 provenance; never a client casting claim."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


GrantId = Literal['lore_6', 'bard_10', 'bard_14', 'bard_18']


class SecretReplacement(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    bard_level: int = Field(ge=2, le=20)
    spell_id: str = Field(min_length=1, max_length=120)


class SecretSlot(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    initial_spell_id: str = Field(min_length=1, max_length=120)
    replacements: list[SecretReplacement] = Field(default_factory=list, max_length=14)

    @property
    def spell_id(self):
        return self.replacements[-1].spell_id if self.replacements else self.initial_spell_id


class SecretGrant(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    slots: list[SecretSlot] = Field(min_length=2, max_length=2)


class MagicalSecrets(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    version: Literal[1] = 1
    rules_version: Literal['5e_2014'] = '5e_2014'
    grants: dict[GrantId, SecretGrant] = Field(default_factory=dict, max_length=4)

    @field_validator('version', mode='before')
    @classmethod
    def integer_version(cls, value):
        if type(value) is not int:
            raise ValueError('Version must be an integer')
        return value
