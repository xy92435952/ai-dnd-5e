from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from api.deps import assert_session_access, can_user_see_log, get_session_or_404, get_user_id
from database import get_db
from models import GameLog, Module
from schemas.game_responses import RestResponse
from schemas.game_requests import RestRequest, RestHitDieRequest
from services.gameplay_lock import gameplay_session_lock
from services.rest_service import take_party_rest, spend_rest_hit_die
from services.character_rest_service import spend_hit_dice
from services.character_roster import CharacterRoster
from services.bardic_inspiration_service import BARDIC_RESOURCE_KEY
from services.dnd_rules import (
    HIT_DICE,
    _normalize_class,
    get_effective_hp_base,
    get_effective_hp_max,
    apply_character_healing,
    can_receive_ordinary_healing,
    get_class_resource_defaults,
    roll_dice,
)
from services.character_feat_service import feat_resource_defaults
from services.langgraph_client import langgraph_client
from services.module_content import get_module_content

router = APIRouter(prefix="/game", tags=["game"])

LONG_REST_REDUCED_CONDITIONS = {
    "exhaustion",
}
LONG_REST_PERSISTENT_CONDITIONS = {
    "blinded",
    "deafened",
    "petrified",
    "invisible",
}
LONG_REST_TRANSIENT_RESOURCE_FLAGS = {
    "raging",
    "wild_shape_active",
    "wild_shape_hp",
    "symbiotic_entity_active",
    "portent_value",
}
SPELL_SLOT_LEVEL_KEYS = ["1st", "2nd", "3rd", "4th", "5th", "6th", "7th", "8th", "9th"]


@router.post("/sessions/{session_id}/journal")
async def generate_journal(
    session_id: str,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """生成本次冒险的叙事日志摘要（调用 DM Agent Chatflow，独立新对话）"""
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    module = await db.get(Module, session.module_id)
    log_result = await db.execute(
        select(GameLog)
        .where(GameLog.session_id == session_id)
        .order_by(GameLog.created_at.asc())
        .limit(80)
    )
    logs = [log for log in log_result.scalars().all() if can_user_see_log(log, user_id)]
    if not logs:
        return {"journal": "还没有冒险记录可以生成日志。"}

    log_text = "\n".join(f"[{log.role}] {log.content}" for log in logs if log.content)
    module_summary = get_module_content(module).get("plot_summary", "")
    try:
        from langchain_core.messages import HumanMessage as _HM, SystemMessage as _SM
        from services.llm import get_llm

        llm = get_llm(temperature=0.8, max_tokens=800)
        resp = await llm.ainvoke([
            _SM(content="你是一位文笔出众的 DnD 5e 编年史作者，擅长将冒险记录改写为史诗般的战役日志。"),
            _HM(content=(
                f"## 模组背景\n{module_summary}\n\n"
                f"## 冒险记录\n{log_text[-3000:]}\n\n"
                "请以第三人称叙事风格，为这段冒险旅程写一篇简短的战役日志（300字左右）。"
                "包含：英雄们的行动、遭遇的危险、关键事件和转折。"
                "语气史诗而充满感情，像一部奇幻小说的章节摘要。"
                "直接输出日志正文，不要有任何前缀、标签或JSON格式。"
            )),
        ])
        journal_text = resp.content.strip()
        if not journal_text or len(journal_text) < 20:
            journal_text = "日志生成失败"
    except Exception as exc:
        journal_text = f"（AI日志生成失败：{exc}）\n\n以下为原始记录节选：\n\n{log_text[:800]}"

    state = dict(session.game_state or {})
    state["last_journal"] = journal_text
    session.game_state = state
    flag_modified(session, "game_state")
    await db.commit()
    return {"journal": journal_text, "log_count": len(logs)}


@router.post("/sessions/{session_id}/checkpoint")
async def save_checkpoint(
    session_id: str,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """将当前会话的冒险记录压缩为结构化 Campaign State JSON 并存档。"""
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    module = await db.get(Module, session.module_id)
    log_result = await db.execute(
        select(GameLog)
        .where(GameLog.session_id == session_id)
        .where(GameLog.log_type.in_(["narrative", "companion", "combat"]))
        .order_by(GameLog.created_at.asc())
        .limit(120)
    )
    logs = [log for log in log_result.scalars().all() if can_user_see_log(log, user_id)]
    if not logs:
        return {"ok": False, "message": "没有可以存档的内容"}

    log_text = "\n".join(f"[{log.role}] {log.content}" for log in logs if log.content)
    module_summary = get_module_content(module).get("plot_summary", "")
    try:
        new_campaign_state = await langgraph_client.generate_campaign_state(
            log_text=log_text[-4000:],
            module_summary=module_summary,
            existing_state=session.campaign_state or {},
        )
    except Exception as exc:
        raise HTTPException(502, f"档案生成失败: {exc}") from exc

    session.campaign_state = new_campaign_state
    await db.commit()
    return {"ok": True, "campaign_state": new_campaign_state}


@router.get("/sessions/{session_id}/checkpoint")
async def get_checkpoint(
    session_id: str,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """获取当前战役档案（用于前端展示存档详情）"""
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    return {
        "session_id": session_id,
        "campaign_state": session.campaign_state or {},
        "has_checkpoint": session.campaign_state is not None,
    }


@router.post("/sessions/{session_id}/rest", response_model=RestResponse)
async def take_rest(
    session_id: str,
    request: RestRequest | None = None,
    rest_type: str = "long",
    interrupted: bool = False,
    interruption_reason: str | None = None,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """Agree to a rest, then advance shared time and apply each character's choices."""
    if rest_type not in ("long", "short"):
        raise HTTPException(400, "rest_type 必须为 'long' 或 'short'")
    async with gameplay_session_lock(session_id):
        session = await get_session_or_404(session_id, db)
        await assert_session_access(session, user_id, db)
        result = await take_party_rest(
            db=db, session=session, user_id=user_id, rest_type=rest_type,
            request=request or RestRequest(), interrupted=interrupted,
            interruption_reason=interruption_reason,
        )
        if session.is_multiplayer:
            from schemas.ws_events import GameplayUpdated
            from services.ws_manager import ws_manager
            await ws_manager.broadcast(session.id, GameplayUpdated(reason="rest").with_revisions(session_revision=session.session_revision))
        return result


@router.post("/sessions/{session_id}/progression/import")
async def import_progression(session_id: str, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    """Explicitly adopt authored milestones for an existing save, preserving its level."""
    from services.adjudication_service import assert_no_pending_adjudication
    from services.gameplay_domain import read_gameplay_state, public_gameplay_state
    from services.progression_service import initialize_module_progression, evaluate_milestones
    from services.state_revision_service import commit_revisioned
    async with gameplay_session_lock(session_id):
        session = await get_session_or_404(session_id, db)
        await assert_session_access(session, user_id, db)
        owner = session.host_user_id if session.is_multiplayer else session.user_id
        if owner != user_id:
            raise HTTPException(403, "只有房主可以载入成长里程碑")
        state = read_gameplay_state(session)
        if state.progression.milestones:
            return {"imported": False}
        if session.combat_active:
            raise HTTPException(409, "请先结束战斗")
        assert_no_pending_adjudication(session)
        module = await db.get(Module, session.module_id)
        content = get_module_content(module)
        if not content.get("gameplay_milestones"):
            raise HTTPException(409, "模组尚未定义成长里程碑，请先完善模组")
        party = await CharacterRoster(db, session).party()
        initialize_module_progression(session, content, party)
        evaluate_milestones(session, party)
        db.add(GameLog(session_id=session.id, role="system", log_type="system", content="战役已载入模组定义的成长里程碑；后续按达成条件开放等级。"))
        await commit_revisioned(db, session, session_changed=True, combat_changed=False)
        if session.is_multiplayer:
            from schemas.ws_events import GameplayUpdated
            from services.ws_manager import ws_manager
            await ws_manager.broadcast(session.id, GameplayUpdated(reason="progression_import").with_revisions(session_revision=session.session_revision))
        return {"imported": True, "progression": public_gameplay_state(session)["progression"]}


@router.post("/sessions/{session_id}/rest/{rest_id}/hit-die")
async def rest_hit_die(session_id: str, rest_id: str, request: RestHitDieRequest,
                       db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    async with gameplay_session_lock(session_id):
        session = await get_session_or_404(session_id, db)
        await assert_session_access(session, user_id, db)
        result = await spend_rest_hit_die(db=db, session=session, user_id=user_id, rest_id=rest_id, request=request)
        if session.is_multiplayer:
            from schemas.ws_events import GameplayUpdated
            from services.ws_manager import ws_manager
            await ws_manager.broadcast(session.id, GameplayUpdated(reason="hit_die").with_revisions(session_revision=session.session_revision))
        return result


def _interrupted_rest_result(character, rest_type: str) -> dict:
    derived = character.derived or {}
    base_hp_max = get_effective_hp_base(character, derived)
    hp_max = get_effective_hp_max(character, base_hp_max)
    durations = dict(character.condition_durations or {})
    exhaustion_level = int(durations.get("exhaustion_level", 0) or 0)
    return {
        "name": character.name,
        "hp_recovered": 0,
        "hp_current": character.hp_current,
        "hp_max": hp_max,
        "base_hp_max": base_hp_max,
        "slots_restored": {},
        "hit_dice_remaining": character.hit_dice_remaining,
        "hit_dice_total": character.level,
        "hit_dice_spent": 0,
        "hit_dice_restored": 0,
        "conditions_removed": [],
        "exhaustion_level_before": exhaustion_level,
        "exhaustion_level_after": exhaustion_level,
        "death_saves_reset": False,
        "ordinary_healing_blocked": False,
        "class_resources": character.class_resources or {},
        "rest_interrupted": True,
        "rest_type": rest_type,
    }


def _apply_rest_to_character(character, rest_type: str, *, hit_dice_to_spend: int = 0, reduce_exhaustion: bool = True) -> dict:
    derived = character.derived or {}
    base_hp_max = get_effective_hp_base(character, derived)
    hp_max = get_effective_hp_max(character, base_hp_max)
    hit_die = derived.get("hit_die", HIT_DICE.get(_normalize_class(character.char_class), 8))
    con_mod = derived.get("ability_modifiers", {}).get("con", 0)
    caster_type = derived.get("caster_type")
    slots_max = dict(derived.get("spell_slots_max", {}))
    old_hp = character.hp_current
    if character.hit_dice_remaining is None:
        character.hit_dice_remaining = character.level

    if rest_type == "long":
        return _apply_long_rest_to_character(
            character=character,
            old_hp=old_hp,
            hp_max=hp_max,
            base_hp_max=base_hp_max,
            slots_max=slots_max,
            reduce_exhaustion=reduce_exhaustion,
        )

    return _apply_short_rest_to_character(
        character=character,
        old_hp=old_hp,
        hp_max=hp_max,
        base_hp_max=base_hp_max,
        hit_die=hit_die,
        hit_dice_to_spend=hit_dice_to_spend,
        con_mod=con_mod,
        caster_type=caster_type,
        slots_max=slots_max,
    )


def _apply_long_rest_to_character(
    *,
    character,
    old_hp: int,
    hp_max: int,
    base_hp_max: int,
    slots_max: dict,
    reduce_exhaustion: bool = True,
) -> dict:
    cls_key = _normalize_class(character.char_class)
    hit_dice_before = character.hit_dice_remaining or 0
    restored_dice_budget = max(1, character.level // 2)
    hit_dice_after = min(character.level, hit_dice_before + restored_dice_budget)
    conditions_before = list(character.conditions or [])
    durations_before = dict(character.condition_durations or {})
    exhaustion_before = int(durations_before.get("exhaustion_level", 0) or 0)
    death_saves_before = dict(character.death_saves or {})
    healing_blocked = not can_receive_ordinary_healing(character)

    exhaustion_after = max(0, exhaustion_before - int(reduce_exhaustion))
    durations_after = dict(durations_before)
    if exhaustion_before:
        durations_after["exhaustion_level"] = exhaustion_after
    if exhaustion_after == 0:
        durations_after.pop("exhaustion_level", None)

    conditions_after = _long_rest_conditions_after(
        conditions_before=conditions_before,
        exhaustion_after=exhaustion_after,
    )

    if healing_blocked and "unconscious" in conditions_before and "unconscious" not in conditions_after:
        conditions_after.append("unconscious")

    conditions_removed = [cond for cond in conditions_before if cond not in conditions_after]
    for condition in conditions_removed:
        if condition != "exhaustion":
            durations_after.pop(condition, None)

    character.conditions = conditions_after
    character.condition_durations = durations_after
    effective_hp_max = get_effective_hp_max(character, base_hp_max)
    if healing_blocked:
        character.hp_current = old_hp
    else:
        character.hp_current = effective_hp_max
    character.spell_slots = slots_max
    character.concentration = None
    if not healing_blocked:
        character.death_saves = None
    character.hit_dice_remaining = hit_dice_after
    character.class_resources = _long_rest_class_resources(character, cls_key)
    _flag_character_json_fields(character)

    return {
        "name": character.name,
        "hp_recovered": character.hp_current - old_hp,
        "hp_current": character.hp_current,
        "hp_max": effective_hp_max,
        "base_hp_max": base_hp_max,
        "slots_restored": slots_max,
        "hit_dice_remaining": character.hit_dice_remaining,
        "hit_dice_total": character.level,
        "hit_dice_restored": hit_dice_after - hit_dice_before,
        "conditions_removed": conditions_removed,
        "exhaustion_level_before": exhaustion_before,
        "exhaustion_level_after": exhaustion_after,
        "death_saves_reset": bool(death_saves_before) and not healing_blocked,
        "ordinary_healing_blocked": healing_blocked,
        "class_resources": character.class_resources,
    }


def _long_rest_conditions_after(*, conditions_before: list[str], exhaustion_after: int) -> list[str]:
    result = []
    for condition in conditions_before:
        if condition == "exhaustion":
            if exhaustion_after > 0:
                result.append(condition)
            continue
        if condition in LONG_REST_REDUCED_CONDITIONS:
            continue
        if condition in LONG_REST_PERSISTENT_CONDITIONS:
            result.append(condition)
            continue
        # Unknown conditions are usually exploration/encounter effects; keep them
        # until a rule, item, or scene explicitly removes them.
        result.append(condition)
    return result


def _long_rest_class_resources(character, cls_key: str) -> dict:
    resources = get_class_resource_defaults(cls_key, character.level, subclass=character.subclass)
    resources.update(feat_resource_defaults(character.feats))
    resources.update(_rest_calculated_resource_values(character, cls_key))
    for key in LONG_REST_TRANSIENT_RESOURCE_FLAGS:
        resources.pop(key, None)
    return resources


def _apply_short_rest_to_character(
    *,
    character,
    old_hp: int,
    hp_max: int,
    base_hp_max: int,
    hit_die: int,
    hit_dice_to_spend: int,
    con_mod: int,
    caster_type: str | None,
    slots_max: dict,
) -> dict:
    hd_remaining = character.hit_dice_remaining or 0
    healing_blocked = not can_receive_ordinary_healing(character)
    healing = spend_hit_dice(character, hit_dice_to_spend, roller=roll_dice)

    if caster_type == "pact":
        character.spell_slots = slots_max

    class_resources = dict(character.class_resources or {})
    changed, class_slots_restored = _restore_short_rest_class_resources(character, class_resources)
    if changed:
        character.class_resources = class_resources
    _flag_character_json_fields(character)

    slots_restored = slots_max if caster_type == "pact" else class_slots_restored
    return {
        "name": character.name,
        "hit_die_roll": healing["hit_die_roll"],
        "hit_die_rolls": healing["hit_die_rolls"],
        "con_mod": con_mod,
        "hp_recovered": character.hp_current - old_hp,
        "hp_current": character.hp_current,
        "hp_max": hp_max,
        "base_hp_max": base_hp_max,
        "slots_restored": slots_restored,
        "hit_dice_remaining": character.hit_dice_remaining,
        "hit_dice_total": character.level,
        "hit_dice_spent": healing["hit_dice_spent"],
        "no_hit_dice": not healing_blocked and hd_remaining <= 0 and character.hp_current < hp_max,
        "no_healing_needed": old_hp >= hp_max,
        "ordinary_healing_blocked": healing_blocked,
        "class_resources": class_resources if changed else None,
    }


def _restore_short_rest_class_resources(character, class_resources: dict) -> tuple[bool, dict]:
    cls_key = _normalize_class(character.char_class)
    changed = _expire_granted_bardic_inspiration(class_resources)
    if cls_key == "Fighter":
        class_resources["second_wind_used"] = False
        if character.level >= 2:
            class_resources["action_surge_used"] = False
        sub_effects = (character.derived or {}).get("subclass_effects", {})
        if sub_effects.get("battle_master"):
            class_resources["superiority_dice_remaining"] = sub_effects.get("superiority_dice_max", 4)
        if sub_effects.get("samurai"):
            class_resources["fighting_spirit_remaining"] = sub_effects.get("fighting_spirit_uses", 1)
        return True, {}

    if cls_key == "Monk" and character.level >= 2:
        class_resources["ki_remaining"] = (character.derived or {}).get("subclass_effects", {}).get("ki_max", character.level)
        return True, {}

    if cls_key == "Bard" and character.level >= 5:
        cha_mod = (character.derived or {}).get("ability_modifiers", {}).get("cha", 3)
        class_resources["bardic_inspiration_remaining"] = max(1, cha_mod)
        return True, {}

    if cls_key in {"Cleric", "Paladin"}:
        class_resources["channel_divinity_used"] = False
        return True, {}

    if cls_key == "Druid":
        class_resources["wild_shape_remaining"] = 2
        class_resources.pop("wild_shape_active", None)
        class_resources.pop("wild_shape_hp", None)
        class_resources.pop("symbiotic_entity_active", None)
        slots_restored = _restore_druid_natural_recovery(character)
        return True, slots_restored

    if cls_key == "Wizard":
        slots_restored = _restore_wizard_arcane_recovery(character, class_resources)
        return changed or bool(slots_restored), slots_restored

    if cls_key == "Warlock":
        return changed, {}

    return changed, {}


def _expire_granted_bardic_inspiration(class_resources: dict) -> bool:
    if BARDIC_RESOURCE_KEY not in class_resources:
        return False
    class_resources.pop(BARDIC_RESOURCE_KEY, None)
    return True


def _restore_druid_natural_recovery(character) -> dict:
    sub_effects = (character.derived or {}).get("subclass_effects", {})
    if not (sub_effects.get("circle_of_land") and sub_effects.get("natural_recovery")):
        return {}

    max_slot_level = (character.level + 1) // 2
    recovery_budget = (character.level + 1) // 2
    return _restore_expended_spell_slots(
        character,
        recovery_budget=recovery_budget,
        max_slot_level=min(max_slot_level, 5),
    )


def _restore_wizard_arcane_recovery(character, class_resources: dict) -> dict:
    if character.level < 1 or class_resources.get("arcane_recovery_used"):
        return {}

    slots_restored = _restore_expended_spell_slots(
        character,
        recovery_budget=max(1, (character.level + 1) // 2),
        max_slot_level=5,
    )
    if slots_restored:
        class_resources["arcane_recovery_used"] = True
    return slots_restored


def _restore_expended_spell_slots(
    character,
    *,
    recovery_budget: int,
    max_slot_level: int,
) -> dict:
    slots_max = (character.derived or {}).get("spell_slots_max", {})
    current_slots = dict(character.spell_slots or {})
    recovered: dict[str, int] = {}
    budget = max(0, int(recovery_budget or 0))
    highest_slot_level = min(max_slot_level, len(SPELL_SLOT_LEVEL_KEYS))
    for level in range(highest_slot_level, 0, -1):
        slot_key = SPELL_SLOT_LEVEL_KEYS[level - 1]
        cap = int(slots_max.get(slot_key, 0) or 0)
        current = int(current_slots.get(slot_key, 0) or 0)
        while current < cap and budget >= level:
            current += 1
            budget -= level
            recovered[slot_key] = recovered.get(slot_key, 0) + 1
        if recovered.get(slot_key):
            current_slots[slot_key] = current
    if recovered:
        character.spell_slots = current_slots
    return recovered


def _rest_calculated_resource_values(character, cls_key: str) -> dict:
    sub_effects = (character.derived or {}).get("subclass_effects", {})
    ability_mods = (character.derived or {}).get("ability_modifiers", {})
    values = {}
    if cls_key == "Fighter" and sub_effects.get("samurai"):
        values["fighting_spirit_remaining"] = sub_effects.get(
            "fighting_spirit_uses",
            max(1, ability_mods.get("wis", 1)),
        )
    if cls_key == "Bard":
        values["bardic_inspiration_remaining"] = max(1, ability_mods.get("cha", 3))
    if cls_key == "Cleric" and sub_effects.get("war_domain"):
        values["war_priest_remaining"] = max(1, ability_mods.get("wis", 1))
    if cls_key == "Wizard" and sub_effects.get("divination"):
        values["portent_remaining"] = sub_effects.get("portent_count", 3 if character.level >= 14 else 2)
    return values


def _flag_character_json_fields(character) -> None:
    for field in (
        "spell_slots",
        "conditions",
        "condition_durations",
        "death_saves",
        "class_resources",
    ):
        flag_modified(character, field)
