from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class SpellSourcePolicy(BaseModel):
    """Source restrictions for the audited Wizard 0-4 list, not all game content."""
    model_config = ConfigDict(extra='forbid')
    rules_version: Literal['5e_2014'] = '5e_2014'
    scope: Literal['wizard_0_4'] = 'wizard_0_4'
    allowed_books: list[Literal['PHB2014', 'XGE', 'TCE']] = Field(default_factory=lambda: ['PHB2014', 'XGE'])

    @model_validator(mode='after')
    def valid_books(self):
        if 'PHB2014' not in self.allowed_books or len(set(self.allowed_books)) != len(self.allowed_books):
            raise ValueError('必须保留PHB2014，规则书不能重复。')
        self.allowed_books = [book for book in ('PHB2014', 'XGE', 'TCE') if book in self.allowed_books]
        return self
