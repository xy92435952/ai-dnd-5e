"""
共享依赖与辅助函数
game.py 和 combat.py 共同使用
"""
from typing import Optional
from fastapi import HTTPException, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from models import Session, Character, GameLog, CombatState, Module, SessionMember
from schemas.chronicle import legacy_entries
from services.dnd_rules import (
    get_effective_derived,
    get_effective_hp_base,
    get_incapacitating_reasons,
    get_life_state,
    get_temporary_hp,
    get_wild_shape_hp,
)
from services.combat_ai_control_service import user_can_drive_ai_combat
from services.character_control_service import character_operator, is_ai_controlled
from services.concentration_identity_service import public_class_resources
from services.subclass_spell_service import known_spell_fields, prepared_spell_fields
from services.gameplay_domain import controller_for
from services.session_access_service import assert_character_in_session
from services.character_appearance_service import appearance_fields


# ── JWT 鉴权依赖 ─────────────────────────────────────

async def get_current_user(request: Request) -> dict:
    """从 Authorization header 解析当前用户。所有需要鉴权的端点使用此依赖。"""
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        raise HTTPException(401, "未登录，请先登录")
    token = auth_header[7:]
    from api.auth import decode_token
    return decode_token(token)


async def get_optional_user_id(request: Request) -> Optional[str]:
    """Return the authenticated user id when a bearer token is present."""
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return None
    token = auth_header[7:]
    from api.auth import decode_token
    return decode_token(token)["user_id"]


def get_user_id(user: dict = Depends(get_current_user)) -> str:
    """快捷依赖：只返回 user_id 字符串。"""
    return user["user_id"]


async def get_session_or_404(session_id: str, db: AsyncSession) -> Session:
    result = await db.execute(select(Session).where(Session.id == session_id))
    session = result.scalar_one_or_none()
    if not session:
        raise HTTPException(404, "会话不存在")
    return session


async def assert_session_access(
    session: Session,
    user_id: str,
    db: AsyncSession,
) -> Optional[SessionMember]:
    """Ensure the current user may read or mutate this game session.

    Single-player sessions are owned by ``Session.user_id``. Multiplayer
    sessions are readable only by room members, so unrelated logged-in users
    cannot restore another room by guessing a session id.
    """
    if session.is_multiplayer:
        result = await db.execute(
            select(SessionMember).where(
                SessionMember.session_id == session.id,
                SessionMember.user_id == user_id,
            )
        )
        member = result.scalar_one_or_none()
        if not member:
            raise HTTPException(403, "你不在该房间中")
        return member

    if session.user_id and session.user_id != user_id:
        raise HTTPException(403, "无权访问该存档")
    return None


async def assert_character_access(
    character: Character,
    user_id: str,
    db: AsyncSession,
    *,
    allow_room_ai: bool = True,
) -> None:
    """Ensure the current user may inspect or mutate a character."""
    if character.session_id:
        session = await get_session_or_404(character.session_id, db)
        await assert_session_access(session, user_id, db)
        if await character_operator(db, session, character) == user_id:
            return
        if session.is_multiplayer and allow_room_ai and is_ai_controlled(session, character):
            return
    if character.user_id:
        if character.user_id != user_id:
            raise HTTPException(403, "这不是你的角色")
        return

    if character.session_id:
        session = await get_session_or_404(character.session_id, db)
        if session.is_multiplayer and allow_room_ai:
            await assert_session_access(session, user_id, db)
            return
        if not session.is_multiplayer and session.user_id == user_id:
            return

    raise HTTPException(403, "无权访问该角色")


async def assert_character_write_access(
    character: Character,
    user_id: str,
    db: AsyncSession,
) -> None:
    """Ensure the current user may mutate a character sheet or inventory."""
    if character.session_id:
        session = await get_session_or_404(character.session_id, db)
        await assert_session_access(session, user_id, db)
        if await character_operator(db, session, character) == user_id:
            return
        raise HTTPException(403, "Only the current controller can modify this character")

    if character.user_id and str(character.user_id) == str(user_id):
        return

    raise HTTPException(403, "No permission to modify this character")


def assert_module_access(module: Module, user_id: str) -> None:
    """Ensure the current user may use a parsed module."""
    if module.user_id and module.user_id != user_id:
        raise HTTPException(403, "No access to this module")


def char_brief(char: Character) -> dict:
    """返回角色的简要信息（用于 DM 上下文构建 + 前端面板渲染）"""
    base_derived = char.derived or {}
    from services.character_serializer import with_character_action_options
    derived = with_character_action_options(char, get_effective_derived(char))
    base_hp_max = get_effective_hp_base(char, base_derived)
    return {
        **appearance_fields(char),
        "id":               char.id,
        "name":             char.name,
        "race":             char.race,
        "char_class":       char.char_class,
        "level":            char.level,
        "hp_current":       char.hp_current,
        "hit_dice_remaining": char.hit_dice_remaining if getattr(char, "hit_dice_remaining", None) is not None else char.level,
        "temporary_hp":      get_temporary_hp(char),
        "wild_shape_hp":     get_wild_shape_hp(char),
        "hp_max":           derived.get("hp_max", char.hp_current),
        "base_hp_max":      base_hp_max,
        "ac":               derived.get("ac", 10),
        "is_player":        char.is_player,
        "chronicle_legacy": legacy_entries(char),
        "spell_slots":      char.spell_slots or {},
        "proficient_skills":char.proficient_skills or [],
        "proficient_saves": char.proficient_saves or [],
        "conditions":       char.conditions or [],
        "condition_durations": char.condition_durations or {},
        "death_saves":      char.death_saves,
        "life_state":       get_life_state(char),
        "derived":          derived,
        "concentration":    char.concentration,
        "class_resources":  public_class_resources(char),
        **known_spell_fields(char),
        **prepared_spell_fields(char),
        "subclass":         char.subclass,
        "cantrips":         char.cantrips or [],
        "equipment":        char.equipment or {},
        "fighting_style":   char.fighting_style,
        # 角色叙事（玩家被 AI 托管时供 DM 代演用，前端也可显示）
        "personality":       char.personality,
        "backstory":         char.backstory,
        "speech_style":      char.speech_style,
        "combat_preference": char.combat_preference,
        "catchphrase":       char.catchphrase,
    }


def entity_snapshot(char: Character, is_enemy: bool = False) -> dict:
    """战斗地图上的实体快照"""
    from services.spell_material_service import material_status
    from services.spell_casting_state_service import spell_casting_block_reason
    base_derived = char.derived or {}
    from services.character_serializer import with_character_action_options
    derived = with_character_action_options(char, get_effective_derived(char))
    base_hp_max = get_effective_hp_base(char, base_derived)
    return {
        **appearance_fields(char),
        "id":         char.id,
        "name":       char.name,
        "is_player":  char.is_player and not is_enemy,
        "is_enemy":   is_enemy,
        "hp_current": char.hp_current,
        "temporary_hp": get_temporary_hp(char),
        "wild_shape_hp": get_wild_shape_hp(char),
        "hp_max":     derived.get("hp_max", char.hp_current),
        "base_hp_max": base_hp_max,
        "ac":         derived.get("ac", 10),
        "conditions": char.conditions or [],
        "condition_durations": char.condition_durations or {},
        "death_saves": char.death_saves,
        "life_state": get_life_state(char),
        "derived":    derived,
        "concentration": char.concentration,
        "class_resources": public_class_resources(char),
        "char_class": char.char_class,
        "level": char.level,
        "feats": char.feats or [],
        **known_spell_fields(char),
        "spell_material_status": material_status(char),
        "spell_casting_block_reason": spell_casting_block_reason(char),
        **prepared_spell_fields(char),
        "cantrips": char.cantrips or [],
    }


def serialize_combat(combat: CombatState) -> dict:
    from copy import deepcopy
    grid = deepcopy(combat.grid_data or {})
    # Banishment ownership, home planes and return coordinates stay server-side.
    from services.combat_banishment_service import LEDGER_KEY
    grid.pop(LEDGER_KEY, None)
    from services.combat_turn_start_effect_service import LEDGER_KEY as TURN_START_EFFECTS
    grid.pop(TURN_START_EFFECTS, None)
    grid.pop('_banishment_return_command', None)
    grid.pop('_boss_return_resolution', None)
    grid.pop('_spell_consents', None)
    grid.pop('_object_bindings', None)
    grid.pop('_plant_bindings', None)
    grid.pop('_authored_fall_cells', None)
    # The author-only resolution text and reward references are not battlefield clues.
    objective = grid.get('_authored_objective')
    if isinstance(objective, dict) and isinstance(objective.get('definition'), dict):
        objective.pop('reward_content', None)
        for key in ('reward_ids', 'success_text', 'failure_text'):
            objective['definition'].pop(key, None)
    return {
        "combat_id":         combat.id,
        "session_id":        combat.session_id,
        "turn_order":        combat.turn_order or [],
        "current_turn_index":combat.current_turn_index,
        "round_number":      combat.round_number,
        "entity_positions":  combat.entity_positions or {},
        "grid_data":         grid,
    }


def serialize_log(log: GameLog) -> dict:
    return {
        "id":          log.id,
        "role":        log.role,
        "content":     log.content,
        "log_type":    log.log_type,
        "dice_result": log.dice_result,
        "visibility":   log.visibility or {},
        "table_reason": log.table_reason or "",
        "table_decision": log.table_decision or {},
        "created_at":  log.created_at.isoformat() if log.created_at else None,
    }


def can_user_see_log(log: GameLog, user_id: Optional[str]) -> bool:
    """Return whether a multiplayer user can see this persisted log entry."""
    return can_user_see_log_visibility(log.visibility, user_id)


def can_user_see_log_visibility(visibility: dict | None, user_id: Optional[str]) -> bool:
    visibility = visibility or {}
    if visibility.get('scope') == 'dm':
        return False
    visible_to = visibility.get('visible_to_user_ids') or []
    if visibility.get('scope') == 'private' or visible_to:
        return bool(user_id and user_id in visible_to)
    return True


# ── 多人联机：权限校验 + 广播辅助 ───────────────────

async def assert_can_act(
    session: Session,
    user_id: str,
    entity_id: str,
    db: AsyncSession,
    *,
    require_current_turn: bool = True,
    allow_incapacitated: bool = False,
) -> None:
    """Authorize the current controller, session membership, life state and turn."""
    await assert_session_access(session, user_id, db)

    char = await db.get(Character, entity_id)
    if char is None:
        if session.is_multiplayer and session.combat_active:
            if await user_can_drive_ai_combat(db, session, user_id):
                return
            raise HTTPException(403, "Only the AI combat driver can control AI-controlled combatants")
        return  # 让上层端点自己处理 404

    await assert_character_in_session(char, session, db)
    operator = await character_operator(db, session, char)
    if operator is None and char.is_player:
        raise HTTPException(403, "This player character has not been claimed")
    if operator != user_id:
        raise HTTPException(403, "这不是你当前控制的角色")

    if not allow_incapacitated:
        if not session.combat_active:
            from services.banishment_world_service import present_in_scene
            if not present_in_scene(char, session):
                raise HTTPException(409, '该角色不在当前场景，请切换至在场队员继续冒险；角色与存档仍然保留。')
        from services.combat_action_rules_service import action_blocking_reasons
        reasons = action_blocking_reasons(char)
        if reasons:
            raise HTTPException(400, f"Character cannot act while {', '.join(reasons)}")

    if require_current_turn and session.combat_active:
        result = await db.execute(
            select(CombatState)
            .where(CombatState.session_id == session.id)
            .order_by(CombatState.created_at.desc())
        )
        cs = result.scalars().first()
        if cs and cs.turn_order:
            try:
                current = cs.turn_order[cs.current_turn_index or 0]
                current_id = current.get("character_id") if isinstance(current, dict) else None
                if current_id and current_id != entity_id:
                    raise HTTPException(403, "现在不是你的回合")
            except (IndexError, AttributeError):
                pass

async def broadcast_to_session(session: Session, event) -> None:
    """
    广播事件到房间所有 WS 连接。单人模式静默跳过。

    `event` 接受两种形式：
      - Pydantic 的 BaseModel 实例（推荐，schemas/ws_events.py 中定义）
      - 裸 dict（向后兼容，建议逐步替换为 Pydantic）
    """
    if not session.is_multiplayer:
        return

    # Pydantic → dict 统一成 JSON 兼容
    from pydantic import BaseModel as _PydBase
    if isinstance(event, _PydBase):
        payload = event.model_dump(mode="json")
    else:
        payload = event

    # 延迟 import，避免循环依赖
    from services.ws_manager import ws_manager
    try:
        await ws_manager.broadcast(session.id, payload)
    except Exception:
        # 广播失败不应阻塞 API 响应
        pass


def current_turn_user_id(session: Session, combat: Optional[CombatState], characters: dict[str, Character]) -> Optional[str]:
    """从战斗状态推导出当前回合归属的 user_id（None=AI 托管或单人模式）。"""
    if not session.is_multiplayer or combat is None or not combat.turn_order:
        return None
    try:
        current = combat.turn_order[combat.current_turn_index or 0]
        if isinstance(current, dict):
            cid = current.get("character_id")
            char = characters.get(cid) if cid else None
            return controller_for(session, char).user_id if char else None
    except (IndexError, AttributeError):
        pass
    return None
