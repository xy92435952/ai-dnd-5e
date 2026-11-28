from services.dnd_rules import get_effective_derived
"""
api.combat.info — 战斗状态查询 / 技能栏 / 命中率预测

从原 combat.py (单体 5368 行) 按功能域拆出，逻辑未改动。
"""
from typing import Optional
from fastapi import APIRouter, HTTPException, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from pydantic import BaseModel

from database import get_db
from models import Character, CombatState, SessionMember
from api.deps import (
    assert_character_access,
    assert_character_in_session,
    assert_session_access,
    get_session_or_404,
    get_user_id,
)
from services.combat_prediction_service import build_combat_prediction
from services.combat_ammunition_service import choose_attack_weapon
from services.combat_grid_service import distance_with_elevation
from services.combat_skill_bar_service import build_skill_bar
from services.dnd_rules import get_effective_hp_max
from services.combat_attack_modifier_service import apply_ranged_close_penalty, calculate_cover_info
from services.combat_condition_service import (
    get_attack_modifier_sources,
    get_defense_modifier_sources,
)

from api.combat._shared import (
    _active_ai_control_prompt_payload,
    _build_combat_snapshot,
    _viewer_character_ids_by_user,
    _project_ai_control_prompts_for_user,
    svc,
)

from api.combat.mutation_route import CombatMutationRoute

router = APIRouter(prefix="/game", tags=["combat"], route_class=CombatMutationRoute)


# ── 获取战斗状态 ──────────────────────────────────────────

from schemas.game_responses import CombatStateResponse, SkillBarResponse


@router.get("/combat/{session_id}", response_model=CombatStateResponse)
async def get_combat_state(
    session_id: str,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """获取当前战斗状态（含完整实体数据）"""
    result = await db.execute(select(CombatState).where(CombatState.session_id == session_id))
    combat = result.scalars().first()
    if not combat:
        raise HTTPException(404, "当前没有进行中的战斗")

    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    await db.refresh(session)  # 确保读取最新的 game_state
    snapshot = await _build_combat_snapshot(
        db,
        session,
        combat,
        viewer_character_id=await _viewer_character_id(db, session, user_id),
    )
    snapshot.update(_active_ai_control_prompt_payload(session))
    return await _project_ai_control_prompts_for_user(db, session, user_id, snapshot)


async def _viewer_character_id(db: AsyncSession, session, user_id: str) -> set[str]:
    return (await _viewer_character_ids_by_user(db, session)).get(str(user_id), set())


# ═══════════════════════════════════════════════════════════
# v0.10 新增：技能栏 + 命中率预测
# ═══════════════════════════════════════════════════════════

class PredictRequest(BaseModel):
    attacker_id: str
    target_id:   str
    action_key:  str = "atk"      # atk / smite / shove / bless / heal / lay / dash / disg / pot / ...
    is_ranged:   bool = False
    weapon_name: Optional[str] = None


@router.get("/combat/{session_id}/skill-bar", response_model=SkillBarResponse)
async def get_skill_bar_endpoint(
    session_id: str,
    entity_id: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """
    获取当前玩家的 10 格技能栏配置（v0.10 新增）。
    entity_id 可选，默认使用当前用户绑定的角色。
    """
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)

    # 解析目标角色
    if entity_id:
        player = await db.get(Character, entity_id)
        if player:
            await assert_character_access(player, user_id, db)
            await assert_character_in_session(player, session, db)
    elif session.is_multiplayer:
        from models import SessionMember
        mem = await db.execute(
            select(SessionMember).where(
                SessionMember.session_id == session_id,
                SessionMember.user_id == user_id,
            )
        )
        m = mem.scalar_one_or_none()
        if m and m.character_id:
            player = await db.get(Character, m.character_id)
        else:
            player = None
    else:
        player = await db.get(Character, session.player_character_id)

    if not player:
        raise HTTPException(404, "未找到角色")

    return {
        "entity_id":  player.id,
        # 字段名改为 char_class（与 ORM 一致；前端只读 .bar，不受影响）
        "char_class": player.char_class,
        "level":      player.level,
        "bar":        build_skill_bar(player),
    }


# ── 命中率预测 ──────────────────────────────────────────

@router.post("/combat/{session_id}/predict")
async def predict_action_endpoint(
    session_id: str,
    req: PredictRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """
    预测一次行动的命中率 / 暴击率 / 期望伤害（v0.10 新增）。
    纯算数，不掷骰、不消耗资源、不改状态。
    仅作为 UI 参考值展示；实际战斗仍以 /attack-roll / /spell-roll 为准。
    """
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    attacker = await db.get(Character, req.attacker_id)
    if not attacker:
        raise HTTPException(404, "攻击者不存在")

    await assert_character_access(attacker, user_id, db)
    await assert_character_in_session(attacker, session, db)

    a_derived = get_effective_derived(attacker)
    combat_result = await db.execute(select(CombatState).where(CombatState.session_id == session_id))
    combat = combat_result.scalars().first()

    # 解析目标（角色 or 敌人）
    state = session.game_state or {}
    enemies = state.get("enemies", [])
    target_ac = 10
    target_name = "?"
    target_hp = target_hp_max = 0
    target_conditions: list[str] = []

    tgt_char = await db.get(Character, req.target_id)
    if tgt_char:
        await assert_character_in_session(tgt_char, session, db)
        target_ac = get_effective_derived(tgt_char).get("ac", 10)
        target_name = tgt_char.name
        target_hp = tgt_char.hp_current
        target_hp_max = get_effective_hp_max(tgt_char)
        target_conditions = tgt_char.conditions or []
    else:
        enemy = next((e for e in enemies if e.get("id") == req.target_id), None)
        if enemy:
            target_ac = (enemy.get("derived") or {}).get("ac", enemy.get("ac", 10))
            target_name = enemy.get("name", "敌人")
            target_hp = enemy.get("hp_current", 0)
            target_hp_max = (enemy.get("derived") or {}).get("hp_max", target_hp)
            target_conditions = enemy.get("conditions", [])

    cover_info = calculate_cover_info(
        grid_data=dict(combat.grid_data or {}) if combat else {},
        positions=dict(combat.entity_positions or {}) if combat else {},
        attacker_id=req.attacker_id,
        target_id=req.target_id,
        attacker_derived=a_derived,
        is_ranged=req.is_ranged,
    )

    attacker_conditions = attacker.conditions or []
    from services.combat_fear_service import fear_in_sight
    attack_advantage_sources, attack_disadvantage_sources = get_attack_modifier_sources(
        attacker_conditions,
        attacker,
        target_id=req.target_id,
        fear_visible=await fear_in_sight(db, attacker, combat=combat, session=session),
    )
    attack_disadvantage, ranged_penalty = apply_ranged_close_penalty(
        atk_dis=bool(attack_disadvantage_sources),
        is_ranged=req.is_ranged,
        attacker_id=req.attacker_id,
        enemies=list(enemies or []),
        positions=dict(combat.entity_positions or {}) if combat else {},
        attacker_derived=a_derived,
        caster=attacker,
        grid=combat.grid_data if combat else None,
        session=session,
    )
    if ranged_penalty and "attacker ranged close" not in attack_disadvantage_sources:
        attack_disadvantage_sources = [*attack_disadvantage_sources, "attacker ranged close"]
    from services.combat_distracting_service import distracting_advantage, REASON
    if await distracting_advantage(db, target_id=req.target_id, attacker_id=req.attacker_id, enemies=enemies or [], combat=combat):
        attack_advantage_sources.append(REASON)
    attack_modifiers = (bool(attack_advantage_sources), bool(attack_disadvantage))
    from services.combat_feinting_service import eligible_feint, REASON as FEINT_REASON
    if eligible_feint(attacker, req.target_id, combat):
        attack_advantage_sources.append(FEINT_REASON)
        attack_modifiers = (True, bool(attack_disadvantage))
    defense_modifiers = svc.get_defense_modifiers(target_conditions)
    defense_sources = get_defense_modifier_sources(target_conditions)

    weapon_profile = None
    reach_preview = {}
    if req.action_key == "atk":
        from services.wild_shape_service import natural_weapon
        from services.combat_weapon_profile_service import with_weapon_profile
        from services.combat_attack_roll_service import CombatAttackRollError
        weapon = choose_attack_weapon(attacker.equipment, is_ranged=req.is_ranged, weapon_name=req.weapon_name)
        weapon = natural_weapon(attacker) or weapon
        if req.weapon_name and (not weapon or weapon.get("name") != req.weapon_name):
            raise HTTPException(400, "所选武器不可用，请刷新角色装备")
        try:
            from services.weapon_grip_service import attack_hand_extras
            a_derived = {**a_derived, '_attack_extra_hands': await attack_hand_extras(db, session, combat, attacker)}
            a_derived = with_weapon_profile(a_derived, weapon, is_ranged=req.is_ranged,
                equipment=attacker.equipment or {}, actor=attacker)
        except CombatAttackRollError as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc
        profile = a_derived['_weapon_profile']
        from services.armor_proficiency_service import ARMOR_ROLL_REASON, armor_roll_disadvantage
        if armor_roll_disadvantage(attacker, profile.get('ability')):
            attack_disadvantage_sources.append(ARMOR_ROLL_REASON)
            attack_modifiers = (attack_modifiers[0], True)
        weapon_profile = {'name': profile['name'], 'dice': profile['dice'],
            'modifier': profile['modifier'], 'type': profile['damage_type'], 'dueling_bonus': profile.get('dueling_bonus', 0),
            'grip': profile.get('grip'), 'great_weapon_fighting': profile.get('great_weapon_fighting', False)}
        from services.combat_ammunition_service import melee_weapon_reach
        from services.combat_weapon_range_service import check_weapon_range, weapon_range_details, weapon_ranges
        reach = melee_weapon_reach(weapon)
        if not req.is_ranged:
            reach_preview['melee_reach_ft'] = reach
        positions = (combat.entity_positions or {}) if combat else {}
        origin, destination = positions.get(str(req.attacker_id)), positions.get(str(req.target_id))
        if origin is not None and destination is not None:
            in_range, distance, _ = check_weapon_range(origin, destination, req.is_ranged, weapon=weapon, melee_reach=reach)
            reach_preview.update(in_range=in_range, distance_ft=distance * 5)
            if distance_with_elevation(distance, origin, destination) > 1 and 'target prone' in defense_sources[0]:
                defense_sources = ([source for source in defense_sources[0] if source != 'target prone'],
                    [*defense_sources[1], 'target prone at range'])
                defense_modifiers = (bool(defense_sources[0]), bool(defense_sources[1]))
            if req.is_ranged:
                details = weapon_range_details(attacker, *weapon_ranges(weapon), distance, derived=a_derived)
                reach_preview['weapon_range'] = details
                if details['disadvantage']:
                    attack_disadvantage_sources.append('long range')
                    attack_modifiers = (attack_modifiers[0], True)

    prediction = build_combat_prediction(
        attacker_derived=a_derived,
        attacker_conditions=attacker_conditions,
        target={
            "name": target_name,
            "hp": target_hp,
            "hp_max": target_hp_max,
            "ac": target_ac,
        },
        action_key=req.action_key,
        is_ranged=req.is_ranged,
        attack_modifiers=attack_modifiers,
        defense_modifiers=defense_modifiers,
        target_conditions=target_conditions,
        attack_modifier_sources=(attack_advantage_sources, attack_disadvantage_sources),
        defense_modifier_sources=defense_sources,
        cover_bonus=cover_info.bonus,
        cover_detail=cover_info.to_prediction_detail(),
        weapon_profile=weapon_profile,
    )
    return {**prediction, **reach_preview}


# ── 玩家战斗行动 ──────────────────────────────────────────
