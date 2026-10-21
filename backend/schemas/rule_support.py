from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class RuleSupport(BaseModel):
    status: Literal['complete', 'simplified', 'narrative', 'unsupported']
    label: str
    summary: str
    combat_mode: Literal['action', 'reaction', 'unavailable']
    limitations: list[str] = Field(default_factory=list)
    rules_version: str = '5e_2014'
    scope: str = '当前游戏实现'


class RuleSupportCatalog(BaseModel):
    classes: dict[str, RuleSupport] = Field(default_factory=dict)
    spells: dict[str, RuleSupport] = Field(default_factory=dict)


class SpellCatalogEntry(BaseModel):
    model_config = ConfigDict(extra='allow')
    name: str
    level: int
    type: str
    support: RuleSupport
