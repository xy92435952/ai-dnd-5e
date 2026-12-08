"""
api.combat.schemas — 战斗端点的 Pydantic 请求体 schemas。

所有 /game/combat/* 的 POST 请求体都定义在这里，避免散落。
"""
from typing import Optional, Literal
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictBool, model_validator
from schemas.combat_commands import CombatTurnCommand
from schemas.battlefield import PropDirection, PropInteraction


class CombatPropRequest(CombatTurnCommand):
    entity_id: str = Field(min_length=1, max_length=128)
    prop_id: str = Field(min_length=1, max_length=80)
    interaction: PropInteraction
    direction: PropDirection | None = None
    is_ranged: StrictBool = False


class CombatParleyRequest(CombatTurnCommand):
    entity_id: str = Field(min_length=1, max_length=128)
    approach: Literal['intimidate', 'persuade']
    target_id: str | None = Field(default=None, min_length=1, max_length=128)
    argument: str = Field(default='', max_length=240)
from schemas.narrative_cantrip import BattleDisguiseCast, IllusionPlacement
from schemas.physical_damage import TouchPosition


class SpellConsentRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: str = Field(min_length=1, max_length=100)
    combat_id: str = Field(min_length=1, max_length=100)
    caster_id: str = Field(min_length=1, max_length=100)
    target_id: str = Field(min_length=1, max_length=100)
    spell_name: Literal['Stoneskin'] = 'Stoneskin'
    action: Literal['request', 'accept', 'decline', 'revoke']
    expected_version: StrictInt = Field(ge=0)


class MoveRequest(BaseModel):
    request_id: Optional[str] = Field(default=None, min_length=1, max_length=100)
    combat_id: Optional[str] = None
    entity_id: str
    to_x: int
    to_y: int
    expected_turn_token: Optional[str] = None
    evasive_footwork: Optional[StrictBool] = None
    jump_mode: Optional[Literal['standing', 'running']] = None

    @model_validator(mode='after')
    def require_evasive_intent(self):
        if self.evasive_footwork and not (self.request_id and self.combat_id and self.expected_turn_token):
            raise ValueError('闪避步法需要绑定本次移动、战斗与回合')
        if self.jump_mode and not (self.request_id and self.combat_id and self.expected_turn_token):
            raise ValueError('跳远需要绑定本次移动、战斗与回合')
        return self


class ConditionRequest(BaseModel):
    request_id: Optional[str] = Field(default=None, min_length=1, max_length=100)
    combat_id: Optional[str] = None
    entity_id:   str              # character_id 或 enemy["id"]
    condition:   str              # e.g. "poisoned"
    is_enemy:    bool = False     # True → 在 game_state.enemies 中查找
    rounds:      Optional[int] = None  # 持续回合数；None = 永久（需手动移除）


class CombatActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: Optional[str] = Field(default=None, min_length=1, max_length=100)
    combat_id: Optional[str] = None
    entity_id: Optional[str] = None
    weapon_name: Optional[str] = None
    action_text: str = "普通攻击"
    target_id:   Optional[str] = None
    is_ranged:   bool = False
    expected_turn_token: Optional[str] = None
    is_offhand:  bool = False   # 副手攻击（附赠行动，需先完成主手攻击）
    non_lethal: StrictBool = Field(default=False, exclude_if=lambda value: not value)


class DeathSaveRequest(BaseModel):
    combat_id: str
    expected_turn_token: str
    character_id: str
    d20_value: Optional[int] = None  # Frontend 3D dice result
    use_bardic_inspiration: bool = False
    bardic_inspiration_roll: Optional[int] = None


    @model_validator(mode="after")
    def reject_client_dice(self):
        if self.d20_value is not None or self.bardic_inspiration_roll is not None:
            raise ValueError("死亡豁免骰值由服务端生成")
        return self


class RecoverThrownWeaponsRequest(BaseModel):
    character_id: str


class SmiteRequest(BaseModel):
    character_id: str = Field(min_length=1)
    combat_id: str = Field(min_length=1)
    expected_turn_token: str = Field(min_length=1)
    pending_smite_id: str = Field(min_length=1)
    decline: bool = False
    slot_level: Optional[int] = Field(default=None, ge=1, le=9)
    target_is_undead: bool = False      # 目标是否为亡灵/邪魔
    damage_values:    Optional[list[int]] = None  # 前端骰子物理结果
    target_id:        Optional[str] = None        # 斩击目标（前端传入）
    is_crit: Optional[bool] = None  # Bound hit crit context

    @model_validator(mode="after")
    def validate_choice(self):
        if self.damage_values is not None:
            raise ValueError("神圣斩击伤害骰由服务端生成")
        if self.decline == (self.slot_level is not None):
            raise ValueError("请选择一个法术位，或放弃本次神圣斩击")
        return self


class ClassFeatureRequest(BaseModel):
    request_id: Optional[str] = Field(default=None, min_length=1, max_length=100)
    combat_id: Optional[str] = None
    entity_id: Optional[str] = None
    expected_turn_token: Optional[str] = None
    form_name: Optional[str] = None
    destination: Optional[str] = Field(default=None, max_length=20)
    weapon_id: Optional[str] = Field(default=None, max_length=100)
    feature_name: str                   # "second_wind" | "action_surge" | "rage" | "cunning_action_dash" | ...
    target_id:    Optional[str] = None  # 部分能力需要目标


class ReactionMovePoint(BaseModel):
    model_config = ConfigDict(extra='forbid')
    x: StrictInt
    y: StrictInt


class ReactionRequest(BaseModel):
    automatic_reaction: Optional[StrictBool] = None
    pending_reaction_id: Optional[str] = None
    combat_id: Optional[str] = None
    pending_spell_id: Optional[str] = None  # Bound Bardic spell-save decision.
    reaction_type: str      # "shield" | "counterspell" | "decline" | "uncanny_dodge" | "hellish_rebuke" | "absorb_elements" | "cutting_words" | "cutting_words_damage" | "bardic_spell_save"
    target_id: Optional[str] = None  # For counterspell / hellish_rebuke
    character_id: str = Field(min_length=1)  # Reacting character; important in multiplayer rooms
    cutting_words_roll: Optional[int] = None
    bardic_inspiration_roll: Optional[int] = None
    indomitable_die: Optional[Literal['used', 'other']] = None
    ready_spell_target_ids: Optional[list[str]] = Field(default=None, min_length=1, max_length=11)
    feather_fall_target_ids: Optional[list[str]] = Field(default=None, min_length=1, max_length=5,
        description='羽落术选中的正在坠落的生物。省略时沿用原单目标反应。')
    gwf_dice: Optional[list[StrictInt]] = Field(default=None, min_length=1, max_length=40)
    spell_slot_level: Optional[StrictInt] = Field(
        default=None, ge=1, le=9, description='选择护盾术、反制法术、地狱斥责、吸收元素或羽落术的可用法术位环级。',
    )
    shield_source: Optional[Literal['magic_initiate']] = Field(
        default=None, description='使用魔法学徒次数施放护盾术时指定，省略法术位环级。',
    )
    absorb_elements_source: Literal['magic_initiate', 'artificer_initiate', 'artificer_initiate_slot'] | None = Field(
        default=None, exclude_if=lambda value: value is None, description='选择吸收元素的免费专长次数或奇械师入门法术位。')
    absorb_elements_damage_type: Literal['acid', 'cold', 'fire', 'lightning', 'thunder'] | None = Field(
        default=None, exclude_if=lambda value: value is None,
        description='选择原伤害事件中的一种元素。旧请求省略时沿用首项。',
    )
    feather_fall_source: Literal['magic_initiate', 'artificer_initiate', 'artificer_initiate_slot'] | None = Field(
        default=None, exclude_if=lambda value: value is None, description='选择羽落术的免费专长次数或奇械师入门法术位。')
    rebuke_source: Optional[Literal['infernal_legacy']] = None
    metamagic: Literal['subtle'] | None = Field(default=None, exclude_if=lambda value: value is None)
    attack_maneuver: Optional[Literal['none', 'precision', 'lunging']] = None
    maneuver_distance_ft: Optional[Literal[0, 5, 10, 15]] = None
    maneuver_item_key: Optional[str] = Field(default=None, min_length=1, max_length=100)
    maneuver_move_path: Optional[list[ReactionMovePoint]] = Field(default=None, max_length=240)
    maneuver_stand_up: Optional[StrictBool] = None
    evasive_footwork: Optional[StrictBool] = None

    @model_validator(mode="after")
    def server_bardic_dice(self):
        if self.metamagic is not None:
            if self.reaction_type not in {'counterspell', 'shield', 'absorb_elements', 'feather_fall', 'hellish_rebuke'}:
                raise ValueError('当前反应不可选择精妙超魔')
            if self.reaction_type == 'feather_fall' and not (self.pending_reaction_id and self.combat_id):
                raise ValueError('精妙羽落术必须绑定原坠落反应与战斗')
            if self.reaction_type in {'shield', 'absorb_elements'} and not (
                    self.pending_reaction_id and self.combat_id
                    and (self.spell_slot_level or self.shield_source or self.absorb_elements_source)):
                raise ValueError('精妙防御必须绑定原战斗反应与所选施法资源')
            if self.reaction_type == 'hellish_rebuke' and not (
                    self.pending_reaction_id and self.combat_id and (self.spell_slot_level or self.rebuke_source)):
                raise ValueError('精妙地狱斥责必须绑定原伤害反应及所选施法资源')
        if self.shield_source is not None and (self.reaction_type != 'shield'
                or 'spell_slot_level' in self.model_fields_set):
            raise ValueError('魔法学徒只可用于护盾术反应，必须省略法术位环级')
        if self.absorb_elements_source is not None and (
                self.reaction_type != 'absorb_elements' or not self.combat_id or not self.pending_reaction_id
                or (self.spell_slot_level is None if self.absorb_elements_source == 'artificer_initiate_slot'
                    else 'spell_slot_level' in self.model_fields_set)):
            raise ValueError('吸收元素专长来源须绑定原伤害反应，且按所选来源提供或省略法术位环级')
        if self.absorb_elements_damage_type is not None and (
                self.reaction_type != 'absorb_elements' or not self.combat_id or not self.pending_reaction_id):
            raise ValueError('吸收元素的伤害类型必须绑定原伤害反应与战斗')
        if self.rebuke_source is not None and (self.reaction_type != 'hellish_rebuke'
                or self.spell_slot_level not in (None, 2)):
            raise ValueError('地狱传承仅可用于固定二环地狱斥责')
        if self.feather_fall_source is not None and (
                self.reaction_type != 'feather_fall' or not self.pending_reaction_id or not self.combat_id
                or (self.spell_slot_level is None if self.feather_fall_source == 'artificer_initiate_slot'
                    else 'spell_slot_level' in self.model_fields_set)):
            raise ValueError('羽落术专长来源须绑定原坠落反应，且按所选来源提供或省略法术位环级')
        if self.ready_spell_target_ids is not None and self.reaction_type != 'ready_spell':
            raise ValueError('只有释放准备法术时可以指定额外目标')
        fall_targets = self.feather_fall_target_ids
        if fall_targets is not None:
            if self.reaction_type != 'feather_fall' or not self.pending_reaction_id or not self.combat_id:
                raise ValueError('羽落术目标必须绑定本次坠落反应与战斗')
            if not all(target.strip() for target in fall_targets) or len(set(fall_targets)) != len(fall_targets):
                raise ValueError('羽落术目标必须为互不重复的生物')
        if (self.reaction_type == 'gwf_reroll') != (self.gwf_dice is not None):
            raise ValueError('巨武器重掷必须指定武器骰编号；其他选择不可指定骰子')
        if self.automatic_reaction is not None and (self.automatic_reaction is not True
                or self.reaction_type not in {'riposte', 'decline'} or not self.pending_reaction_id or not self.combat_id):
            raise ValueError('自动反应必须绑定当前反击触发事件')
        if self.attack_maneuver is not None and self.reaction_type not in {'ready_attack', 'opportunity_attack'}:
            raise ValueError('只有发动准备或借机武器攻击时可以选择攻击前战技')
        if self.spell_slot_level is not None and self.reaction_type not in {
            'shield', 'counterspell', 'hellish_rebuke', 'absorb_elements', 'feather_fall',
        }:
            raise ValueError('当前反应不能指定法术位环级')
        if self.reaction_type == 'feather_fall' and self.spell_slot_level is not None and not (self.pending_reaction_id and self.combat_id):
            raise ValueError('羽落术环级必须绑定原坠落反应与战斗')
        if self.reaction_type == 'counterspell' and self.spell_slot_level is not None and self.spell_slot_level < 3:
            raise ValueError('反制法术至少需要三环法术位')
        if self.evasive_footwork is not None and self.reaction_type != 'maneuver_move':
            raise ValueError('只有移动反应可以选择闪避步法')
        if (self.reaction_type == 'maneuver_move') != (self.maneuver_move_path is not None):
            raise ValueError('机动移动必须提交路线；其他反应不可指定移动路线')
        if self.maneuver_stand_up is not None and self.reaction_type != 'maneuver_move':
            raise ValueError('只有机动移动可以指定起身')
        if (self.reaction_type == 'disarm_attack') != (self.maneuver_item_key is not None):
            raise ValueError('缴械攻击必须选择一件手持物品；其他反应不可指定缴械物品')
        if (self.reaction_type == 'pushing_attack') != (self.maneuver_distance_ft is not None):
            raise ValueError('推离攻击必须选择0、5、10或15尺；其他反应不可指定推离距离')
        if self.indomitable_die is not None and self.reaction_type != 'indomitable':
            raise ValueError('只有不屈选择可以指定重掷的d20')
        if self.bardic_inspiration_roll is not None or self.cutting_words_roll is not None:
            raise ValueError("反应骰由服务端生成")
        if not self.pending_spell_id and (not self.pending_reaction_id or not self.combat_id):
            raise ValueError("反应必须绑定战斗与待处理触发事件")
        return self


class ReadyActionRequest(BaseModel):
    entity_id: str
    action_type: str = "attack"
    trigger: str = "target_moves"
    target_id: Optional[str] = None
    is_ranged: bool = False
    spell_name: Optional[str] = None
    spell_level: int = 0
    spell_target_id: Optional[str] = Field(default=None, min_length=1, max_length=100)
    illusion_placement: IllusionPlacement | None = None
    disguise_cast: BattleDisguiseCast | None = None
    spell_resource: Literal['artificer_initiate', 'artificer_initiate_slot'] | None = None
    aoe_center: Optional[str] = Field(default=None, min_length=3, max_length=40)
    aoe_direction: Optional[str] = Field(default=None, min_length=3, max_length=5)
    area_include_origin: Optional[StrictBool] = None
    area_face_offset_ft: Optional[float] = Field(default=None, strict=True, ge=-7.5, le=7.5, allow_inf_nan=False)
    spell_damage_type: Optional[Literal['acid', 'cold', 'fire', 'lightning', 'poison', 'thunder']] = None
    ray_targeting: Optional[Literal['planned', 'sequential']] = None
    metamagic: Optional[Literal['subtle', 'extended', 'distant', 'twinned']] = None
    move_to_x: Optional[int] = None
    move_to_y: Optional[int] = None
    condition_text: Optional[str] = None
    trigger_match: Optional[str] = None
    trigger_square: TouchPosition | None = None
    expected_turn_token: Optional[str] = None
    combat_id: Optional[str] = None
    evasive_footwork: Optional[StrictBool] = None
    attack_maneuver: Optional[Literal['precision', 'lunging']] = None
    request_id: Optional[str] = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode='after')
    def evasive_move_only(self):
        enters_square = (self.trigger_match or '').strip().lower() == 'enters_square'
        if enters_square != (self.trigger_square is not None) or (
                enters_square and (self.action_type != 'spell' or not self.request_id)):
            raise ValueError('选择进入指定格时，必须提供准备法术的触发格和请求 ID')
        if (self.illusion_placement is not None or self.disguise_cast is not None) and (
                self.action_type != 'spell' or not self.request_id):
            raise ValueError('外观与幻象落点只适用于绑定请求 ID 的准备法术')
        if self.spell_resource and (self.action_type != 'spell' or not self.request_id):
            raise ValueError('奇械师入门施法资源只适用于绑定请求 ID 的准备法术')
        if (self.aoe_center is not None or self.aoe_direction is not None or self.area_include_origin is not None or self.area_face_offset_ft is not None) and self.action_type != 'spell':
            raise ValueError('法术中心只适用于准备法术')
        if self.spell_target_id is not None and self.action_type != 'spell':
            raise ValueError('独立法术目标只适用于准备法术')
        if self.ray_targeting and self.action_type != 'spell':
            raise ValueError('逐束目标模式只适用于准备法术')
        if self.metamagic and (self.action_type != 'spell' or not self.request_id):
            raise ValueError('超魔只适用于绑定请求 ID 的准备法术')
        if self.metamagic == 'extended' and self.disguise_cast is None:
            raise ValueError('准备法术的延时超魔需要易容术的外观选择')
        if self.attack_maneuver and self.action_type != 'attack':
            raise ValueError('精准攻击只适用于准备武器攻击')
        if (self.attack_maneuver or self.request_id) and not (self.combat_id and self.expected_turn_token):
            raise ValueError('准备攻击战技和请求 ID 需要绑定战斗和回合')
        if self.evasive_footwork is not None and self.action_type != 'move':
            raise ValueError('闪避步法只适用于准备移动')
        if self.evasive_footwork and not (self.combat_id and self.expected_turn_token):
            raise ValueError('闪避步法的准备移动需要绑定战斗和回合')
        return self


class GrappleShoveRequest(CombatTurnCommand):
    model_config = ConfigDict(extra="forbid")
    action_type: str        # "grapple" | "shove"
    target_id: str
    shove_type: str = "prone"  # "prone" | "push" (only for shove)
    use_cutting_words: Optional[bool] = False
    cutting_words_roll: Optional[int] = None

    @model_validator(mode="after")
    def server_dice_only(self):
        if self.cutting_words_roll is not None:
            raise ValueError("Cutting Words dice are rolled by the server")
        return self


class GrappleEscapeRequest(CombatTurnCommand):
    model_config = ConfigDict(extra="forbid")
    source_id: Optional[str] = None
    skill: Optional[str] = None  # "athletics" | "acrobatics" | None for best available
    use_cutting_words: Optional[bool] = False
    cutting_words_roll: Optional[int] = None

    @model_validator(mode="after")
    def server_dice_only(self):
        if self.cutting_words_roll is not None:
            raise ValueError("Cutting Words dice are rolled by the server")
        return self


class AttackRollRequest(BaseModel):
    request_id: str = Field(min_length=1, max_length=128)
    combat_id: str = Field(min_length=1)
    entity_id:   str
    target_id:   str
    action_type: str = "melee"       # "melee" | "ranged"
    is_ranged: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    non_lethal: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    is_offhand:  bool = False
    use_war_magic: bool = False
    maneuver: Optional[Literal['precision', 'lunging']] = None
    weapon_name: Optional[str] = None
    d20_value: Optional[int] = None  # Legacy field: any supplied value is rejected.
    second_d20_value: Optional[int] = None
    use_lucky: bool = False
    lucky_d20_value: Optional[int] = None
    use_bardic_inspiration: bool = False
    bardic_inspiration_roll: Optional[int] = None
    expected_turn_token: str = Field(min_length=1)

    @model_validator(mode="after")
    def server_dice_only(self):
        if any(value is not None for value in (self.d20_value, self.second_d20_value, self.lucky_d20_value, self.bardic_inspiration_roll)):
            raise ValueError("攻击骰值由服务端生成；客户端只能选择是否使用资源")
        return self


class DamageRollRequest(BaseModel):
    pending_attack_id: str
    non_lethal: StrictBool = False
    damage_values: Optional[list[int]] = None  # Legacy field: any supplied value is rejected.

    @model_validator(mode="after")
    def server_dice_only(self):
        if self.damage_values is not None:
            raise ValueError("伤害骰值由服务端生成")
        return self


class SpellRequest(BaseModel):
    request_id: str = Field(min_length=1, max_length=128)
    combat_id: str = Field(min_length=1)
    caster_id: str
    spell_name: str
    spell_level: int = 1
    spell_damage_type: Optional[Literal['acid', 'cold', 'fire', 'lightning', 'poison', 'thunder']] = None
    target_id: Optional[str] = None
    target_ids: Optional[list[str]] = None
    aoe_center: Optional[str] = None
    illusion_placement: IllusionPlacement | None = Field(default=None, exclude_if=lambda value: value is None)
    disguise_cast: BattleDisguiseCast | None = Field(default=None, exclude_if=lambda value: value is None)
    spell_resource: Literal['artificer_initiate', 'artificer_initiate_slot'] | None = Field(default=None, exclude_if=lambda value: value is None)
    area_include_origin: Optional[StrictBool] = None
    area_face_offset_ft: Optional[float] = Field(default=None, strict=True, ge=-7.5, le=7.5, allow_inf_nan=False)
    destination: Optional[str] = None
    metamagic: Optional[str] = None
    use_bardic_inspiration: bool = False
    bardic_inspiration_roll: Optional[int] = None
    bardic_target_id: Optional[str] = None
    expected_turn_token: str = Field(min_length=1)

    @model_validator(mode="after")
    def server_dice_only(self):
        if self.bardic_inspiration_roll is not None:
            raise ValueError("法术骰值由服务端生成")
        return self


class SpellRollRequest(BaseModel):
    request_id: str = Field(min_length=1, max_length=128)
    combat_id: str = Field(min_length=1)
    caster_id:   str
    spell_name:  str
    spell_level: int = 1
    spell_damage_type: Optional[Literal['acid', 'cold', 'fire', 'lightning', 'poison', 'thunder']] = None
    target_id:   Optional[str]       = None
    target_ids:  Optional[list[str]] = None
    aoe_center:  Optional[str]       = None
    illusion_placement: IllusionPlacement | None = Field(default=None, exclude_if=lambda value: value is None)
    disguise_cast: BattleDisguiseCast | None = Field(default=None, exclude_if=lambda value: value is None)
    spell_resource: Literal['artificer_initiate', 'artificer_initiate_slot'] | None = Field(default=None, exclude_if=lambda value: value is None)
    area_include_origin: Optional[StrictBool] = None
    area_face_offset_ft: Optional[float] = Field(default=None, strict=True, ge=-7.5, le=7.5, allow_inf_nan=False)
    destination: Optional[str] = None
    metamagic: Optional[str] = None
    ray_targeting: Optional[Literal['planned', 'sequential']] = None
    d20_value: Optional[int] = None  # Legacy values are rejected.
    second_d20_value: Optional[int] = None
    expected_turn_token: str = Field(min_length=1)

    @model_validator(mode="after")
    def server_dice_only(self):
        if self.d20_value is not None or self.second_d20_value is not None:
            raise ValueError("法术攻击骰值由服务端生成")
        return self

    def command_payload(self) -> dict:
        optional = ('ray_targeting', 'spell_damage_type', 'area_include_origin', 'area_face_offset_ft')
        return self.model_dump(exclude={'d20_value', 'second_d20_value',
            *(name for name in optional if getattr(self, name) is None)})


SPELL_COMPLETION_AIM_FIELDS = {
    'targets': 'completion_target_ids',
    'center': 'completion_aoe_center',
    'destination': 'completion_destination',
    'direction': 'completion_aoe_direction',
    'include_origin': 'completion_area_include_origin',
    'face_offset_ft': 'completion_area_face_offset_ft',
}


class SpellConfirmRequest(BaseModel):
    pending_spell_id: str
    damage_values: Optional[list[int]] = None  # Legacy values are rejected.
    use_bardic_inspiration: bool = False
    bardic_inspiration_roll: Optional[int] = None
    bardic_target_id: Optional[str] = None
    completion_target_ids: Optional[list[str]] = Field(default=None, min_length=1, max_length=11)
    completion_aoe_center: Optional[str] = Field(default=None, min_length=3, max_length=40)
    completion_destination: Optional[str] = Field(default=None, min_length=3, max_length=40)
    completion_aoe_direction: Optional[str] = Field(default=None, pattern=r'^-?[01]_-?[01]$')
    completion_area_include_origin: Optional[bool] = Field(default=None, strict=True)
    completion_area_face_offset_ft: Optional[float] = Field(default=None, strict=True, ge=-7.5, le=7.5, allow_inf_nan=False)

    @model_validator(mode="after")
    def server_dice_only(self):
        if self.damage_values is not None or self.bardic_inspiration_roll is not None:
            raise ValueError("法术伤害、治疗与激励骰由服务端生成")
        return self

    def command_payload(self) -> dict:
        # Absent aim fields must retain the fingerprint of an older receipt.
        return self.model_dump(exclude={'damage_values', 'bardic_inspiration_roll',
            *(name for name in SPELL_COMPLETION_AIM_FIELDS.values() if getattr(self, name) is None)})

    def completion_aim(self) -> dict:
        return {key: getattr(self, name) for key, name in SPELL_COMPLETION_AIM_FIELDS.items()}


class ManeuverRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    maneuver_name: str
    target_id: str
    request_id: Optional[str] = Field(default=None, min_length=1, max_length=128)
    combat_id: Optional[str] = None
    expected_turn_token: Optional[str] = None
    character_id: Optional[str] = None

    @model_validator(mode='after')
    def require_bound_intent(self):
        values = [self.request_id, self.combat_id, self.expected_turn_token, self.character_id]
        if (self.maneuver_name in {'rally', 'feinting', 'commanders'} or any(values)) and not all(values):
            raise ValueError('战技必须绑定原请求、战斗、角色与回合。')
        return self


class CombatInspectRequest(CombatTurnCommand):
    model_config = ConfigDict(extra="forbid")
    character_id: str
    target_id: str
    skill: str = "investigation"
    dc: Optional[int] = None
    d20_value: Optional[int] = None
    second_d20_value: Optional[int] = None
    @model_validator(mode="after")
    def server_check_only(self):
        if any(value is not None for value in (self.dc, self.d20_value, self.second_d20_value)):
            raise ValueError("Inspection DC and dice are determined by the server")
        return self
