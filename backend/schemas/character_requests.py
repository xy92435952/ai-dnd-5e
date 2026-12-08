from typing import Optional, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool
from schemas.magical_secrets import GrantId
from schemas.character_appearance import CharacterAppearance
from schemas.spell_sources import SpellSourcePolicy


class AbilityScores(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    str_: int = Field(ge=3, le=30, alias="str")
    dex: int = Field(ge=3, le=30)
    con: int = Field(ge=3, le=30)
    int_: int = Field(ge=3, le=30, alias="int")
    wis: int = Field(ge=3, le=30)
    cha: int = Field(ge=3, le=30)


class CreateCharacterRequest(CharacterAppearance):
    inherit_from_character_id: str | None = Field(default=None, min_length=1, max_length=100)
    illusion_cantrip: str | None = Field(default=None, min_length=1, max_length=120)
    magical_secrets: dict[GrantId, list[str]] | None = Field(default=None, max_length=4)
    model_config = ConfigDict(extra='ignore')
    module_id: str
    room_session_id: Optional[str] = None
    spell_sources: SpellSourcePolicy | None = None
    name: str
    race: str
    char_class: str
    subclass: Optional[str] = None
    feature_choices: dict[str, str] = Field(default_factory=dict)
    maneuver_choices: Optional[list[str]] = None
    metamagic_choices: list[str] | None = Field(default=None, max_length=4)
    unrestricted_spells: list[str] = Field(default_factory=list, description='本次不限学派选择；接受现有法术名或已注册的2014稳定法术ID。')
    level: int = 1
    background: Optional[str] = None
    alignment: Optional[str] = None
    ability_scores: AbilityScores
    proficient_skills: list[str] = []
    known_spells: list[str] = Field(default=[], description='建角已知法术；接受现有名、已核别名或已注册的2014稳定ID，不会解锁缺失法术。')
    prepared_spells: list[str] | None = Field(default=None, description='奇械师的初始准备法术。')
    artificer_tool: str | None = Field(default=None, min_length=1, max_length=40, description='奇械师额外工匠工具熟练的选项 ID。')
    cantrips: list[str] = Field(default=[], description='建角戏法；接受现有名、已核别名或已注册的2014稳定ID。')
    racial_cantrip: str | None = Field(default=None, min_length=1, max_length=120)
    tome_cantrips: list[str] | None = Field(default=None, min_length=3, max_length=3)
    multiclass_info: Optional[dict] = None
    fighting_style: Optional[str] = None
    equipment_choice: Optional[int] = None
    bonus_languages: list[str] = []
    feats: list[dict] = []
    personality: Optional[str] = None
    backstory: Optional[str] = None
    speech_style: Optional[str] = None
    combat_preference: Optional[str] = None
    catchphrase: Optional[str] = None


class GeneratePartyRequest(BaseModel):
    module_id: str
    player_character_id: str
    party_size: int = 4


class CharacterCommand(BaseModel):
    request_id: Optional[str] = Field(default=None, min_length=1, max_length=100)
    expected_session_revision: Optional[int] = Field(default=None, ge=0)
    combat_id: Optional[str] = None
    expected_turn_token: Optional[str] = None


class SecondWindCommand(CharacterCommand):
    model_config = ConfigDict(extra='forbid')


class MetamagicLearningCommand(CharacterCommand):
    model_config = ConfigDict(extra='forbid')
    request_id: str = Field(min_length=1, max_length=100)
    expected_level: int = Field(ge=3, le=20)
    metamagic_choices: list[str] = Field(min_length=2, max_length=4)


class RacialCantripLearningCommand(CharacterCommand):
    model_config = ConfigDict(extra='forbid')
    request_id: str = Field(min_length=1, max_length=100)
    expected_level: int = Field(ge=1, le=20)
    racial_cantrip: str = Field(min_length=1, max_length=120)


class IllusionCantripLearningCommand(CharacterCommand):
    model_config = ConfigDict(extra='forbid')
    request_id: str = Field(min_length=1, max_length=100)
    expected_level: int = Field(ge=2, le=20)
    illusion_cantrip: str | None = Field(default=None, min_length=1, max_length=120)


class EldritchInvocationLearningCommand(CharacterCommand):
    model_config = ConfigDict(extra='forbid')
    request_id: str = Field(min_length=1, max_length=100)
    expected_level: int = Field(ge=2, le=20)
    invocation: Literal['mask_of_many_faces']


class PactTomeLearningCommand(CharacterCommand):
    model_config = ConfigDict(extra='forbid')
    request_id: str = Field(min_length=1, max_length=100)
    expected_level: int = Field(ge=3, le=20)
    tome_cantrips: list[str] = Field(min_length=3, max_length=3)


class MagicalSecretsLearningCommand(CharacterCommand):
    model_config = ConfigDict(extra='forbid')
    request_id: str = Field(min_length=1, max_length=100)
    expected_level: int = Field(ge=1, le=20)
    magical_secrets: dict[GrantId, list[str]] = Field(min_length=1, max_length=4)
    adopt_existing: StrictBool = False


class MageArmorCommand(CharacterCommand):
    model_config = ConfigDict(extra='forbid')
    operation: Literal['cast', 'dismiss']
    target_id: str = Field(min_length=1, max_length=100)
    spell_level: int = Field(default=1, ge=1, le=9)
    effect_id: Optional[str] = Field(default=None, min_length=1, max_length=240)


class PreparedSpellsRequest(CharacterCommand):
    prepared_spells: list[str]


class KnowYourEnemyRequest(CharacterCommand):
    target_id: str = Field(min_length=1, max_length=140)
    characteristics: list[Literal['str', 'dex', 'con', 'ac', 'hp_current', 'class_levels', 'fighter_levels']] = Field(min_length=2, max_length=2)
    method: Literal['observe', 'interact'] = 'observe'


class PactTomeReplacementRequest(CharacterCommand):
    book_id: str = Field(min_length=1, max_length=60)
    mode: Literal['ritual', 'during_rest', 'cancel'] = 'ritual'


class WeaponBondRequest(CharacterCommand):
    item_name: str = Field(default='', max_length=160)
    item_index: int = Field(default=0, ge=0)
    replace_weapon_id: Optional[str] = Field(default=None, max_length=100)
    mode: Literal['ritual', 'during_rest', 'cancel'] = 'ritual'


class RecallWeaponRequest(CharacterCommand):
    weapon_id: str = Field(min_length=1, max_length=100)


class SpellReplacementRequest(BaseModel):
    old_spell: str = Field(description='已知法术的原名、已核别名或稳定ID；按同一身份校验原学习名额。')
    new_spell: str = Field(description='替换目标的现有名、已核别名或稳定ID；仍须符合本团来源和学习资格。')


class ManeuverReplacementRequest(BaseModel):
    old_maneuver: str
    new_maneuver: str


class LevelUpRequest(BaseModel):
    illusion_cantrip: str | None = Field(default=None, min_length=1, max_length=120)
    magical_secrets: dict[GrantId, list[str]] | None = Field(default=None, max_length=4)
    tome_cantrips: list[str] | None = Field(default=None, min_length=3, max_length=3)
    expected_level: Optional[int] = Field(default=None, ge=1, le=20)
    request_id: Optional[str] = Field(default=None, min_length=1, max_length=100)
    use_average_hp: bool = True
    ability_score_increases: Optional[dict] = None
    feat_choice: Optional[dict] = None
    subclass_choice: Optional[str] = None
    feature_choices: dict[str, str] = Field(default_factory=dict)
    unrestricted_spells: list[str] = Field(default_factory=list, description='本次新增不限学派选择；接受现有名或稳定ID，不能借别名挪动旧名额。')
    fighting_style_choice: Optional[str] = None
    maneuver_choices: list[str] = []
    metamagic_choices: list[str] | None = Field(default=None, max_length=4)
    maneuver_replacement: Optional[ManeuverReplacementRequest] = None
    learned_spells: list[str] = Field(default=[], description='本次新学法术的现有名、已核别名或已注册2014稳定ID。请求原文参与幂等校验。')
    learned_cantrips: list[str] = Field(default=[], description='本次新学戏法的现有名、已核别名或已注册2014稳定ID。')
    spell_replacements: list[SpellReplacementRequest] = []


class GoldRequest(BaseModel):
    amount: int
    reason: str = ""


class ExhaustionRequest(BaseModel):
    change: int = 1


class AmmoRequest(BaseModel):
    weapon_name: str
    change: int = -1


class EquipmentUpdateRequest(CharacterCommand):
    item_name: str
    item_category: str
    equip: bool = True


class HeldItemRequest(CharacterCommand):
    item_name: str = Field(min_length=1, max_length=160)
    item_index: int = Field(ge=0)
    item_category: Literal['weapon', 'gear'] = 'weapon'
    held: bool
    item_snapshot: dict | str
    allow_action: bool = False


class HolySymbolRequest(CharacterCommand):
    source: Literal['gear', 'shield'] = 'gear'
    item_index: int = Field(default=0, ge=0)
    item_snapshot: dict | str
    shield_snapshot: dict | None = None
    placement: Literal['worn_visible', 'stowed', 'shield']
    allow_action: bool = False


class WeaponGripRequest(CharacterCommand):
    item_name: str = Field(min_length=1, max_length=160)
    item_index: int = Field(ge=0)
    item_snapshot: dict
    grip: Literal['one_handed', 'two_handed']


class GroundItemRequest(CharacterCommand):
    ground_item_id: str = Field(min_length=1, max_length=100)
    allow_action: bool = False


class EquipmentBulkUpdateRequest(BaseModel):
    equipment: dict


class BuyItemRequest(CharacterCommand):
    item_name: str
    item_category: str
    quantity: int = 1


class SellItemRequest(CharacterCommand):
    item_name: str
    item_category: str
    item_index: int = 0


class TransferItemRequest(CharacterCommand):
    target_character_id: str
    item_name: str
    item_category: str
    item_index: int = 0


class UseItemRequest(CharacterCommand):
    item_name: str
    session_id: Optional[str] = None
    use_in_combat: bool = False
    target_character_id: Optional[str] = None
