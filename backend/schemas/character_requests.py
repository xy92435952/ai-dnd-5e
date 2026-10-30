from typing import Optional, Literal

from pydantic import BaseModel, ConfigDict, Field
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
    unrestricted_spells: list[str] = Field(default_factory=list)
    level: int = 1
    background: Optional[str] = None
    alignment: Optional[str] = None
    ability_scores: AbilityScores
    proficient_skills: list[str] = []
    known_spells: list[str] = []
    cantrips: list[str] = []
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


class WeaponBondRequest(CharacterCommand):
    item_name: str = Field(default='', max_length=160)
    item_index: int = Field(default=0, ge=0)
    replace_weapon_id: Optional[str] = Field(default=None, max_length=100)
    mode: Literal['ritual', 'during_rest', 'cancel'] = 'ritual'


class RecallWeaponRequest(CharacterCommand):
    weapon_id: str = Field(min_length=1, max_length=100)


class SpellReplacementRequest(BaseModel):
    old_spell: str
    new_spell: str


class ManeuverReplacementRequest(BaseModel):
    old_maneuver: str
    new_maneuver: str


class LevelUpRequest(BaseModel):
    expected_level: Optional[int] = Field(default=None, ge=1, le=20)
    request_id: Optional[str] = Field(default=None, min_length=1, max_length=100)
    use_average_hp: bool = True
    ability_score_increases: Optional[dict] = None
    feat_choice: Optional[dict] = None
    subclass_choice: Optional[str] = None
    feature_choices: dict[str, str] = Field(default_factory=dict)
    unrestricted_spells: list[str] = Field(default_factory=list)
    fighting_style_choice: Optional[str] = None
    maneuver_choices: list[str] = []
    maneuver_replacement: Optional[ManeuverReplacementRequest] = None
    learned_spells: list[str] = []
    learned_cantrips: list[str] = []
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
    item_snapshot: dict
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
