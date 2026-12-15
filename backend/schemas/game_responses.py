"""
HTTP 响应体 Pydantic schemas — 游戏主循环相关端点的 response_model。

FastAPI 会把这些 schema 注入到 OpenAPI 文档，前端 `npm run types:api`
自动生成对应的 TypeScript 接口。

目标是**渐进式**覆盖：先给前端最常用的几个端点（存档列表 / 存档详情 /
player_action）定义 response_model，让这些端点的响应在 api.d.ts 里
从 `unknown` 升级为真实结构。剩余端点可以后续逐个补齐。

设计约定：
  - 所有响应 schema 放本文件（不要散到端点文件里）
  - 嵌套结构（character / log）单独定义，方便复用
  - `extra="allow"`：保持向前兼容——后端增加字段，旧前端不崩
"""
from __future__ import annotations

from typing import Any, Optional, Literal

from pydantic import BaseModel, ConfigDict, Field
from schemas.exploration_activity import ExplorationActivitySummary, PendingActivityCommand
from schemas.character_appearance import Gender, CharacterPortrait, CharacterMiniature
from schemas.chronicle import CharacterLegacyEntry
from schemas.passive_whispers import SkillWhisperView
from schemas.gameplay import CheckHelpAssist


# ─── 通用嵌套结构 ────────────────────────────────────────────

class ScenePresence(BaseModel):
    """Public participation result; never exposes private location or plane IDs."""
    present: bool
    status: Literal['present', 'elsewhere', 'active', 'return_pending', 'departed']
    reason: Literal['banishment'] | None = None


class CharacterBrief(BaseModel):
    """对应 api.deps.char_brief(Character) 的返回。"""
    model_config = ConfigDict(extra="allow")
    gender: Gender = 'unspecified'
    gender_label: str = ''
    appearance_description: str = ''
    portrait: CharacterPortrait = CharacterPortrait()
    miniature: CharacterMiniature = CharacterMiniature()
    appearance_revision: int = 0
    presence: ScenePresence | None = None
    chronicle_legacy: list[CharacterLegacyEntry] = Field(default_factory=list)

    id: str
    name: str
    race: str
    char_class: str
    level: int
    hp_current: int
    hit_dice_remaining: Optional[int] = None
    hp_max: int
    base_hp_max: Optional[int] = None
    ac: int
    is_player: bool
    spell_slots:      dict[str, Any] = {}
    proficient_skills: list[str]     = []
    proficient_saves:  list[str]     = []
    conditions:        list[str]     = []
    condition_durations: dict[str, Any] = {}
    death_saves: Optional[dict[str, Any]] = None
    life_state: Optional[str] = None
    derived:           dict[str, Any] = {}
    concentration:     Optional[str] = None
    known_spells:      list[str]     = []
    bonus_known_spells: list[str] = Field(default_factory=list, exclude_if=lambda value: not value)
    always_prepared_spells: list[str] = Field(default_factory=list, exclude_if=lambda value: not value)
    cantrips:          list[str]     = []
    equipment:         dict[str, Any] = {}
    fighting_style:    Optional[str] = None


class GameLogEntry(BaseModel):
    """对应 api.deps.serialize_log(GameLog) 的返回。"""
    model_config = ConfigDict(extra="allow")

    id: str
    role: str
    content: str
    log_type: str
    dice_result: dict[str, Any] | list[Any] | None = None
    visibility: dict[str, Any] = {}
    table_reason: str = ""
    table_decision: dict[str, Any] = {}
    created_at: Optional[str] = None


# ─── /game/sessions 存档列表 ─────────────────────────────────

class SessionListItem(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    save_name: Optional[str] = None
    module_name: str
    combat_active: bool
    updated_at: Optional[str] = None
    player_name:  Optional[str] = None
    player_class: Optional[str] = None
    player_level: Optional[int] = None
    player_race:  Optional[str] = None
    is_multiplayer: bool = False
    room_code: Optional[str] = None
    host_user_id: Optional[str] = None


# ─── /game/sessions/{id} 存档详情 ────────────────────────────

class SessionDetail(BaseModel):
    """Adventure.jsx loadSession 消费的主接口。"""
    model_config = ConfigDict(extra="allow")

    session_id: str
    pending_activity: Optional[ExplorationActivitySummary] = None
    session_revision: int = 0
    combat_revision: int = 0
    save_name: Optional[str] = None
    module_id: Optional[str] = None
    module_name: Optional[str] = None
    current_scene: Optional[str] = None
    combat_active: bool = False
    game_state: dict[str, Any] = {}
    player: Optional[CharacterBrief] = None
    companions: list[CharacterBrief] = []
    controlled_character_ids: list[str] = []
    logs: list[GameLogEntry] = []
    skill_whispers: list[SkillWhisperView] = Field(default_factory=list)
    campaign_state: dict[str, Any] = {}
    # 多人联机字段（单人模式下可能不存在，故全部可选）
    is_multiplayer: bool = False
    room_code: Optional[str] = None


# ─── /game/action 玩家行动响应 ───────────────────────────────

class PlayerActionResponse(BaseModel):
    """
    对应 api.game.player_action 返回。字段来自 StateApplicator.apply
    产生的 ApplyResult，加上后端注入的 combat_update。
    """
    model_config = ConfigDict(extra="allow")

    # ApplyResult 映射的字段
    skill_whispers: list[SkillWhisperView] = Field(default_factory=list)
    type: str                                # action_type
    narrative: str
    companion_reactions: str = ""
    dice_display: list[Any] = []
    player_choices: list[Any] = []
    needs_check: Optional[dict[str, Any]] = None
    combat_triggered: bool = False
    combat_ended: bool = False
    combat_end_result: Optional[Any] = None
    combat_update: Optional[dict[str, Any]] = None
    visibility: dict[str, Any] = {}
    table_reason: str = ""
    table_decision: dict[str, Any] = {}
    exploration_reaction_prompt: Optional[dict[str, Any]] = None
    errors: list[Any] = []
    retryable: bool = False
    pending_activity: Optional[ExplorationActivitySummary] = None


# ─── /game/skill-check ─────────────────────────────────────

class SkillCheckResult(BaseModel):
    """对应 services.dnd_rules.roll_skill_check 的返回。"""
    model_config = ConfigDict(extra="allow")

    d20: int
    check_id: Optional[str] = None
    actor_user_id: str | None = None
    actor_name: str | None = None
    check_type: str | None = None
    critical_outcomes: bool = False
    help_assist: CheckHelpAssist | None = None
    character_id: Optional[str] = None
    replayed: bool = False
    other_roll: Optional[int] = None
    modifier: int
    total: int
    success: bool
    proficient: bool = False
    advantage:    bool = False
    disadvantage: bool = False


# ─── /game/sessions/{id}/rest ──────────────────────────────

class CharacterRestResult(BaseModel):
    """单个角色的休息结果。长休 / 短休字段是并集。"""
    model_config = ConfigDict(extra="allow")

    name: str
    character_id: Optional[str] = None
    hp_recovered: int
    hp_current: int
    hp_max: Optional[int] = None
    base_hp_max: Optional[int] = None
    slots_restored: dict[str, Any] = {}
    hit_dice_remaining: Optional[int] = None
    hit_dice_total: Optional[int] = None
    hit_dice_spent: int = 0
    hit_dice_restored: int = 0
    conditions_removed: list[str] = []
    exhaustion_level_before: Optional[int] = None
    exhaustion_level_after: Optional[int] = None
    death_saves_reset: bool = False
    ordinary_healing_blocked: bool = False
    # 短休专属（长休不带）
    hit_die_roll:    Optional[int] = None
    hit_die_rolls: list[int] = []
    ineligible_reason: Optional[str] = None
    con_mod:         Optional[int] = None
    no_hit_dice:     Optional[bool] = None
    no_healing_needed: Optional[bool] = None
    class_resources: Optional[dict[str, Any]] = None
    rest_interrupted: bool = False
    rest_type: Optional[str] = None


class RestResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    rest_type: str
    rest_id: Optional[str] = None
    status: str = "completed"
    elapsed_minutes: Optional[int] = None
    elapsed_seconds: Optional[int] = Field(default=None, ge=0, exclude_if=lambda value: value is None)
    world_time_minutes: Optional[int] = None
    pending_rest: Optional[dict[str, Any]] = None
    interrupted: bool = False
    interruption_reason: Optional[str] = None
    characters: list[CharacterRestResult] = []


# ─── /game/combat/{id} ─────────────────────────────────────

class EntitySnapshot(BaseModel):
    """战斗地图上的实体（玩家 / 队友 / 敌人共用）。"""
    model_config = ConfigDict(extra="allow")

    id: str
    name: str
    is_player: bool = False
    is_enemy:  bool = False
    miniature: CharacterMiniature | None = None
    hp_current: int
    hp_max: int
    base_hp_max: Optional[int] = None
    ac: int
    conditions: list[str] = []
    condition_durations: dict[str, Any] = {}
    death_saves: Optional[dict[str, Any]] = None
    life_state: Optional[str] = None
    surrendered: Optional[bool] = None
    spell_material_status: Optional[dict[str, Optional[str]]] = None
    spell_subtle_material_status: Optional[dict[str, Optional[str]]] = None
    spell_casting_block_reason: Optional[str] = None
    derived: dict[str, Any] = {}


from schemas.encounter_objective import ObjectiveProgress


from schemas.combat_responses import SpellConsentView
from schemas.battlefield import InteractivePropView


class CombatStateResponse(BaseModel):
    """对应 api.combat.info.get_combat_state 的返回。"""
    model_config = ConfigDict(extra="allow")

    session_id: str
    combat_id: Optional[str] = None
    combat_revision: int = 0
    objective_progress: Optional[ObjectiveProgress] = None
    reaction_pending: bool = False
    turn_order: list[Any] = []
    current_turn_index: int = 0
    round_number: int = 1
    entity_positions: dict[str, Any] = {}
    grid_data: dict[str, Any] = {}
    entities: dict[str, EntitySnapshot] = {}
    objects: list[dict[str, Any]] = []
    plants: list[dict[str, Any]] = []
    interactive_props: list[InteractivePropView] = []
    ground_items: list[dict[str, Any]] = []
    spell_consents: list[SpellConsentView] = []
    turn_states: dict[str, Any] = {}
    lair_action_prompt: Optional[dict[str, Any]] = None
    legendary_action_prompt: Optional[dict[str, Any]] = None


# ─── /game/combat/{id}/skill-bar ───────────────────────────

class SkillBarItem(BaseModel):
    """技能栏单项。形状由 _build_skill_bar 决定，字段较多用 extra='allow'。"""
    model_config = ConfigDict(extra="allow")

    k: str             # atk / spell / shove / ...
    glyph: str = ""    # 显示符号
    cost: str  = ""    # "动作" / "附赠" / "反应" / "免费"
    available: bool = True


class SkillBarResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    entity_id: str
    char_class: str = ""
    level: int = 1
    bar: list[SkillBarItem] = []


# ─── /game/sessions POST ───────────────────────────────────

class CreateSessionResponse(BaseModel):
    """对应 api.game.create_session 返回。"""
    model_config = ConfigDict(extra="allow")

    session_id: str
    opening_scene: str


# ─── /characters/options ───────────────────────────────────

from schemas.rule_support import RuleSupportCatalog, SubclassChoiceDefinition, ThirdCasterRules, SpellIdentity
from schemas.spell_sources import SpellSourcePolicy


class CharacterOptionsResponse(BaseModel):
    """
    GET /characters/options 返回 —— 角色创建向导依赖的元数据。
    字段非常多（种族/职业/法术/装备/专长全表），用 extra=allow 兼容；
    这里只列前端必读的主键。
    """
    model_config = ConfigDict(extra="allow")

    races:       list[Any] = []
    classes:     list[Any] = []
    backgrounds: list[Any] = []
    alignments:  list[Any] = []
    all_skills:  list[Any] = []
    spellcaster_classes: list[Any] = []
    magic_initiate_spell_options: dict[str, Any] = {}
    artificer_tool_choices: dict[str, str] = Field(default_factory=dict)
    artificer_initiate_options: dict[str, Any] = Field(default_factory=dict)
    rules_support: RuleSupportCatalog = Field(default_factory=RuleSupportCatalog)
    subclass_feature_choices: dict[str, dict[str, dict[str, SubclassChoiceDefinition]]] = Field(default_factory=dict)
    metamagic_options: dict[str, dict[str, str]] = Field(default_factory=dict)
    third_caster_rules: dict[str, ThirdCasterRules] = Field(default_factory=dict)
    spell_source_default: SpellSourcePolicy = Field(default_factory=SpellSourcePolicy)
    spell_source_catalog: dict[str, SpellIdentity] = Field(default_factory=dict)


# ─── 完整角色详情（GET /characters/{id} + POST /characters/create） ─

class CharacterDetail(BaseModel):
    """
    对应 api.characters._serialize_character 返回。和 CharacterBrief 的区别：
    Brief 只给 DM 上下文用（精简），Detail 给前端创角 / 角色面板（完整）。
    """
    model_config = ConfigDict(extra="allow")
    gender: Gender = 'unspecified'
    gender_label: str = ''
    appearance_description: str = ''
    portrait: CharacterPortrait = CharacterPortrait()
    miniature: CharacterMiniature = CharacterMiniature()
    appearance_revision: int = 0

    id: str
    session_id: Optional[str] = None
    chronicle_legacy: list[CharacterLegacyEntry] = Field(default_factory=list)
    command_context: Optional[dict[str, Any]] = None
    pending_activity_command: Optional[PendingActivityCommand] = None
    is_player: bool
    name: str
    race: str
    char_class: str
    subclass: Optional[str] = None
    level: int
    background: Optional[str] = None
    alignment: Optional[str] = None
    ability_scores: dict[str, Any] = {}
    derived: dict[str, Any] = {}
    hp_current: int
    hp_max: int
    ac: int
    spell_slots: dict[str, Any] = {}
    spell_slots_max: dict[str, Any] = {}
    known_spells: list[str] = []
    bonus_known_spells: list[str] = Field(default_factory=list, exclude_if=lambda value: not value)
    prepared_spells: list[str] = []
    always_prepared_spells: list[str] = Field(default_factory=list, exclude_if=lambda value: not value)
    cantrips: list[str] = []
    concentration: Optional[str] = None
    caster_type: Optional[str] = None
    racial_cantrip_learning: dict[str, Any] = {}
    cantrips_count: int = 0
    proficient_skills: list[str] = []
    proficient_saves: list[str] = []
    equipment: dict[str, Any] = {}
    fighting_style: Optional[str] = None
    languages: list[str] = []
    tool_proficiencies: list[str] = []
    feats: list[Any] = []
    conditions: list[str] = []
    death_saves: Optional[dict[str, Any]] = None
    # AI 队友专属
    personality:        Optional[str] = None
    speech_style:       Optional[str] = None
    combat_preference:  Optional[str] = None
    backstory:          Optional[str] = None
    catchphrase:        Optional[str] = None
    multiclass_info:    Optional[dict[str, Any]] = None
    subclass_effects:   dict[str, Any] = {}
    condition_durations: dict[str, Any] = {}
    class_resources: dict[str, Any] = {}


class GeneratePartyResponse(BaseModel):
    """POST /characters/generate-party 返回。"""
    model_config = ConfigDict(extra="allow")

    companions: list[CharacterDetail] = []


# ─── 角色 PATCH / POST 端点（结构稳定的部分） ──────────────

class PreparedSpellsResult(BaseModel):
    """PATCH /characters/{id}/prepared-spells"""
    model_config = ConfigDict(extra="allow")
    prepared_spells: list[str]
    always_prepared_spells: list[str] = Field(default_factory=list, exclude_if=lambda value: not value)
    max_prepared: int
    preparation_type: Optional[str] = None
    pending_activity: Optional[ExplorationActivitySummary] = None


class GoldUpdateResult(BaseModel):
    """PATCH /characters/{id}/gold"""
    model_config = ConfigDict(extra="allow")
    gold: int
    change: int
    reason: Optional[str] = None


class ExhaustionUpdateResult(BaseModel):
    """PATCH /characters/{id}/exhaustion"""
    model_config = ConfigDict(extra="allow")
    exhaustion_level: int
    effects: list[str] = []
    is_dead: bool = False
    hp_current: Optional[int] = None
    hp_max: Optional[int] = None
    base_hp_max: Optional[int] = None
    death_saves: Optional[dict[str, Any]] = None


class AmmoUpdateResult(BaseModel):
    """PATCH /characters/{id}/ammo"""
    model_config = ConfigDict(extra="allow")
    weapon: str
    ammo: int
    change: int


class LevelUpResult(BaseModel):
    """POST /characters/{id}/level-up"""
    model_config = ConfigDict(extra="allow")
    character: CharacterDetail
    level_up_details: dict[str, Any] = {}


__all__ = [
    "CharacterBrief", "GameLogEntry",
    "SessionListItem", "SessionDetail", "PlayerActionResponse",
    "SkillCheckResult", "CharacterRestResult", "RestResponse",
    "EntitySnapshot", "CombatStateResponse",
    "SkillBarItem", "SkillBarResponse",
    "CreateSessionResponse",
    "CharacterOptionsResponse", "CharacterDetail", "GeneratePartyResponse",
    "PreparedSpellsResult", "GoldUpdateResult", "ExhaustionUpdateResult",
    "AmmoUpdateResult", "LevelUpResult",
]
