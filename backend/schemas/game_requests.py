from typing import Annotated, Literal, Optional

from pydantic import BaseModel, Field, ConfigDict, model_validator
from schemas.gameplay import RulesProfile, TableEmote


class CreateSessionRequest(BaseModel):
    module_id: str
    player_character_id: str
    companion_ids: list[str]
    save_name: Optional[str] = None
    dm_style: Optional[str] = None
    rules: RulesProfile = Field(default_factory=RulesProfile)


class PlayerActionRequest(BaseModel):
    session_id: str
    character_id: Optional[str] = None
    action_text: str
    action_source: Literal["human_input", "ai_generated_choice", "system_action", "ai_takeover"] = "human_input"
    idempotency_key: Optional[str] = Field(default=None, max_length=80)
    resolution_id: Optional[str] = Field(default=None, max_length=100)
    combat_id: Optional[str] = Field(default=None, min_length=1, max_length=100)
    expected_turn_token: Optional[str] = Field(default=None, min_length=1, max_length=200)


class CheckHelpRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    helper_character_id: str | None = None
    reason: str = Field(min_length=2, max_length=160)


class CheckReactionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    emote: TableEmote


class SkillCheckRequest(BaseModel):
    session_id: str
    character_id: str
    check_id: Optional[str] = Field(default=None, max_length=100)
    # Legacy clients may echo these, but cannot override the saved proposal.
    skill: Optional[str] = None
    dc: Optional[int] = Field(default=None, ge=0, le=100)
    d20_value: Optional[int] = Field(default=None, ge=1, le=20)
    second_d20_value: Optional[int] = Field(default=None, ge=1, le=20)
    use_lucky: bool = False
    lucky_d20_value: Optional[int] = Field(default=None, ge=1, le=20)
    use_bardic_inspiration: bool = False
    bardic_inspiration_roll: Optional[int] = Field(default=None, ge=1, le=12)


class AITakeoverRequest(BaseModel):
    session_id: Optional[str] = None  # Legacy payload; the route owns the session ID.
    character_id: Optional[str] = None
    request_id: Optional[str] = Field(default=None, min_length=1, max_length=100)


class ClaimLootRequest(BaseModel):
    character_id: str
    loot_id: str
    claim_mode: Literal["claim", "split_party", "party_stash", "roll_party"] = "claim"


class SelectEncounterTemplateRequest(BaseModel):
    template_id: str


class ExplorationReactionRequest(BaseModel):
    reaction_type: Literal["feather_fall", "indomitable", "shield", "absorb_elements", "counterspell", "bardic_counterspell_check", "cutting_words_counterspell_check", "decline"]
    character_id: Optional[str] = None
    prompt_id: Optional[str] = Field(default=None, min_length=1, max_length=300)
    indomitable_die: Optional[Literal['used', 'other']] = None
    spell_slot_level: int | None = Field(default=None, ge=1, le=9, strict=True)
    metamagic: Literal['subtle'] | None = Field(default=None, exclude_if=lambda value: value is None)
    feather_fall_source: Literal['magic_initiate', 'artificer_initiate', 'artificer_initiate_slot'] | None = Field(
        default=None, exclude_if=lambda value: value is None, description='选择羽落术的免费专长次数或奇械师入门法术位。')
    shield_source: Literal['magic_initiate'] | None = Field(default=None,
        exclude_if=lambda value: value is None, description='使用魔法学徒次数施放探索反应护盾术。')
    absorb_elements_source: Literal['magic_initiate', 'artificer_initiate', 'artificer_initiate_slot'] | None = Field(
        default=None, exclude_if=lambda value: value is None, description='选择吸收元素的免费专长次数或奇械师入门法术位。')
    target_ids: list[str] | None = Field(default=None, min_length=1, max_length=5)
    target_id: str | None = Field(default=None, min_length=1, max_length=128, exclude_if=lambda value: value is None)

    @model_validator(mode='after')
    def validate_save_choice(self):
        if self.shield_source is not None and (
                self.reaction_type != 'shield' or 'spell_slot_level' in self.model_fields_set):
            raise ValueError('魔法学徒护盾术必须省略法术位环级')
        if self.absorb_elements_source is not None and (
                self.reaction_type != 'absorb_elements' or not self.prompt_id
                or (self.spell_slot_level is None if self.absorb_elements_source == 'artificer_initiate_slot'
                    else 'spell_slot_level' in self.model_fields_set)):
            raise ValueError('吸收元素专长来源须绑定原伤害反应，且按所选来源提供或省略法术位环级')
        if self.feather_fall_source is not None and (
                self.reaction_type != 'feather_fall' or not self.prompt_id
                or (self.spell_slot_level is None if self.feather_fall_source == 'artificer_initiate_slot'
                    else 'spell_slot_level' in self.model_fields_set)):
            raise ValueError('羽落术专长来源须绑定原坠落反应，且按所选来源提供或省略法术位环级')
        if self.metamagic is not None:
            if self.reaction_type not in {'counterspell', 'shield', 'absorb_elements', 'feather_fall'}:
                raise ValueError('This reaction does not support Subtle Spell')
            if self.reaction_type == 'shield' and not (self.spell_slot_level or self.shield_source):
                raise ValueError('精妙护盾术必须选择法术位或魔法学徒次数')
            if self.reaction_type == 'absorb_elements' and not (self.spell_slot_level or self.absorb_elements_source):
                raise ValueError('精妙吸收元素必须选择法术位或免费专长次数')
            if self.reaction_type == 'feather_fall' and not self.prompt_id:
                raise ValueError('Subtle Feather Fall requires the original falling prompt')
        if self.indomitable_die and self.reaction_type != 'indomitable':
            raise ValueError('Only Indomitable chooses a saving throw die')
        if self.reaction_type == 'indomitable' and not self.prompt_id:
            raise ValueError('Indomitable requires the original exploration prompt ID')
        if self.spell_slot_level is not None and self.reaction_type not in {'shield', 'absorb_elements', 'counterspell', 'feather_fall'}:
            raise ValueError('This reaction cannot choose a spell slot level')
        if self.reaction_type == 'feather_fall' and self.spell_slot_level is not None and not self.prompt_id:
            raise ValueError('Feather Fall slot level requires the original falling prompt')
        if self.reaction_type in {'shield', 'absorb_elements', 'counterspell'} and not self.prompt_id:
            raise ValueError('A spell reaction requires the original exploration prompt ID')
        if self.reaction_type == 'counterspell' and self.spell_slot_level is not None and self.spell_slot_level < 3:
            raise ValueError('Counterspell requires a slot of at least 3rd level')
        checks = {'bardic_counterspell_check', 'cutting_words_counterspell_check'}
        if self.reaction_type in checks and not (self.target_id and self.prompt_id):
            raise ValueError('Counterspell check requires the original caster and exploration prompt')
        if self.target_id is not None and self.reaction_type not in {*checks, 'decline'}:
            raise ValueError('Only a Counterspell check binds an individual caster')
        if self.target_ids is not None and (
            self.reaction_type != 'feather_fall' or not self.prompt_id
            or any(not identity.strip() or len(identity) > 128 for identity in self.target_ids)
            or len(set(self.target_ids)) != len(self.target_ids)
        ):
            raise ValueError('Feather Fall requires the original prompt and one to five distinct targets')
        return self


class RestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: Optional[str] = Field(default=None, min_length=1, max_length=100)
    proposal_id: Optional[str] = Field(default=None, min_length=1, max_length=100)
    decision: Literal["agree", "cancel"] = "agree"
    hit_dice: dict[str, Annotated[int, Field(strict=True, ge=0, le=20)]] = Field(default_factory=dict)
    expected_revision: Optional[int] = Field(default=None, strict=True, ge=0)


class RestHitDieRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    character_id: str
    request_id: str = Field(min_length=1, max_length=100)
    expected_revision: Optional[int] = Field(default=None, strict=True, ge=0)


class CharacterControlRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["human", "ai"]
    policy: Literal["assist", "automatic"] = "assist"
