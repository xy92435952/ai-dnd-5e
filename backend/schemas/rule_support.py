from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class RuleSupport(BaseModel):
    status: Literal['complete', 'simplified', 'narrative', 'unsupported']
    label: str
    summary: str
    combat_mode: Literal['action', 'reaction', 'long_casting', 'unavailable']
    limitations: list[str] = Field(default_factory=list)
    rules_version: str = '5e_2014'
    scope: str = '当前游戏实现'


class SubclassCoverage(BaseModel):
    source: str
    unlock_level: int
    feature_levels: list[int] = Field(default_factory=list)
    audit_status: Literal['in_progress', 'deferred', 'verified']
    complete: bool = False
    summary: str


class SubclassChoiceOption(BaseModel):
    id: str
    label: str


class SubclassChoiceDefinition(BaseModel):
    level: int = Field(ge=1, le=20)
    label: str
    default: str
    options: list[SubclassChoiceOption]


class ThirdCasterRules(BaseModel):
    subclass: str
    spell_list_class: str
    ability: str
    schools: list[str]
    unrestricted_levels: list[int]
    known_by_level: dict[int, int]
    cantrips_by_level: dict[int, int]
    slots_by_level: dict[int, dict[str, int]]
    required_cantrip: str | None = None


class RuleSupportCatalog(BaseModel):
    classes: dict[str, RuleSupport] = Field(default_factory=dict)
    spells: dict[str, RuleSupport] = Field(default_factory=dict)
    subclasses: dict[str, dict[str, SubclassCoverage]] = Field(default_factory=dict)


class SpellIdentity(BaseModel):
    spell_id: str
    canonical_name: str
    rules_version: Literal['5e_2014']
    books: list[Literal['PHB2014', 'XGE', 'TCE']]
    aliases: list[str]
    source_urls: list[str]
    verification: Literal['official_legacy_wizard_index_only', 'official_legacy_cantrip_source_only',
        'official_legacy_spell_source_only']


class SpellComponentDefinition(BaseModel):
    spell_id: str
    rules_version: Literal['5e_2014']
    level: int = Field(ge=0, le=4)
    components: list[Literal['V', 'S', 'M']]
    material_text: str | None
    source_url: str
    verification: Literal['official_component_header_only', 'user_provided_translation_component_header',
                          'third_party_hosted_original_book_component_header']


class SpellCatalogEntry(BaseModel):
    model_config = ConfigDict(extra='allow')
    name: str
    level: int
    type: str
    support: RuleSupport
    identity: SpellIdentity | None = None
    component_definition: SpellComponentDefinition | None = None
