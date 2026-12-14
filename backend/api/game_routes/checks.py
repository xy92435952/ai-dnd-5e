from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import assert_can_act, assert_session_access, get_session_or_404, get_user_id
from database import get_db
from models import Character, GameLog
from schemas.game_requests import CheckHelpRequest, CheckReactionRequest, SkillCheckRequest
from schemas.gameplay import TableCheckCeremony
from services.multiplayer_dice_ceremony_service import (
    announce_check, assist_check, ceremony_recipients, reaction_lock, react_to_check,
    scoped_visibility, send_ceremony, table_snapshot,
)
from services.player_action_text import public_check_context
from schemas.game_responses import SkillCheckResult
from services.armor_proficiency_service import armor_roll_context
from services.adjudication_service import adopt_legacy_check, require_check, store_check_result
from services.bardic_inspiration_service import BardicInspirationError, apply_bardic_inspiration_to_skill_check, spend_bardic_inspiration
from services.dnd_rules import roll_dice, roll_skill_check
from services.gameplay_domain import apply_ability_check_profile, read_gameplay_state
from services.gameplay_lock import gameplay_session_lock
from services.lucky_feat_service import LuckyFeatError, apply_lucky_to_skill_check, spend_lucky_point
from services.state_revision_service import commit_revisioned
from services.skill_names import normalize_skill_name
from services.character_control_service import reconcile_pending_control

router = APIRouter(prefix="/game", tags=["game"])


@router.post("/sessions/{session_id}/checks/{check_id}/help", response_model=TableCheckCeremony)
async def help_check(session_id: str, check_id: str, req: CheckHelpRequest,
                     db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    async with gameplay_session_lock(session_id):
        session = await get_session_or_404(session_id, db)
        await assert_session_access(session, user_id, db)
        await reconcile_pending_control(db, session)
        record = await assist_check(db, session, check_id, user_id, req)
        recipients = await ceremony_recipients(db, session, record)
        snapshot = table_snapshot(record)
        stamp = await commit_revisioned(db, session, session_changed=True, combat_changed=False)
    await send_ceremony(session_id, recipients, snapshot, revision=stamp.session_revision)
    return snapshot


@router.post("/sessions/{session_id}/checks/{check_id}/react", response_model=TableCheckCeremony)
async def react_check(session_id: str, check_id: str, req: CheckReactionRequest,
                      db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    # Serialize only the small JSON write. Never hold the gameplay lock for reaction delivery.
    async with reaction_lock(session_id, check_id) as window:
        session = await get_session_or_404(session_id, db)
        await assert_session_access(session, user_id, db)
        record, snapshot = await react_to_check(db, session, check_id, user_id, req)
        recipients = await ceremony_recipients(db, session, record)
        await db.commit()
        if window:
            window.latest = snapshot
    await send_ceremony(session_id, recipients, snapshot.model_dump(), reaction=True)
    return snapshot


@router.post("/skill-check", response_model=SkillCheckResult)
async def skill_check(req: SkillCheckRequest, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    async with gameplay_session_lock(req.session_id):
        return await resolve_skill_check_locked(req, db, user_id)


async def resolve_skill_check_locked(req, db, user_id):
    session = await get_session_or_404(req.session_id, db)
    await assert_session_access(session,user_id,db)
    character = await db.get(Character,req.character_id)
    if not character:
        raise HTTPException(404,"角色不存在")
    if character.session_id != session.id:
        raise HTTPException(403,"角色不属于该会话")
    await assert_can_act(session,user_id,character.id,db,require_current_turn=False)
    await reconcile_pending_control(db, session)
    if any(value is not None for value in (req.d20_value,req.second_d20_value,req.lucky_d20_value,req.bardic_inspiration_roll)):
        raise HTTPException(400,"检定骰子由服务端生成，请更新客户端后重试")
    record = (
        require_check(session,req.check_id,user_id=user_id,character_id=character.id)
        if req.check_id else adopt_legacy_check(session,user_id=user_id,character_id=character.id)
    )
    if (req.skill is not None and normalize_skill_name(req.skill) != record.check_type) or (req.dc is not None and req.dc != record.dc):
        raise HTTPException(409,"检定参数与 DM 裁决不一致，请刷新后重试")
    if record.phase in {"resolved","completed"}:
        return {**record.result,"replayed":True}
    if session.combat_active:
        raise HTTPException(409,"当前处于战斗，不能结算旧的探索检定")
    if (session.game_state or {}).get("pending_exploration_reaction"):
        raise HTTPException(409,"请先处理当前反应")
    result = roll_skill_check(
        character={**armor_roll_context(character), "derived":character.derived or {},"ability_scores":character.ability_scores or {},
                   "proficient_skills":character.proficient_skills or [],"conditions":character.conditions or [],
                   "condition_durations":character.condition_durations or {}},
        skill=record.check_type,dc=record.dc,advantage=record.advantage,disadvantage=record.disadvantage,
        ability_override=record.ability,
    )
    try:
        if req.use_lucky:
            rolled = roll_dice("1d20")["total"]
            lucky = spend_lucky_point(character,d20_before=result["d20"],lucky_d20_value=max(result["d20"],rolled),context="skill_check")
            lucky["rolled_d20"] = rolled
            result = apply_lucky_to_skill_check(result,lucky=lucky,dc=record.dc)
        if req.use_bardic_inspiration:
            die = str(((character.class_resources or {}).get("bardic_inspiration") or {}).get("die") or "d6").lower()
            if die not in {"d6","d8","d10","d12"}:
                raise HTTPException(400,"诗人激励骰无效")
            bardic = spend_bardic_inspiration(character,bardic_roll=roll_dice("1"+die)["total"],context="skill_check")
            result = apply_bardic_inspiration_to_skill_check(result,bardic_inspiration=bardic,dc=record.dc)
    except (LuckyFeatError,BardicInspirationError) as exc:
        raise HTTPException(exc.status_code,exc.detail) from exc
    result = apply_ability_check_profile(result,read_gameplay_state(session).rules)
    result.update(check_id=record.id, character_id=character.id, context=public_check_context(record.context),
                  actor_name=character.name, actor_user_id=record.actor_user_id, check_type=record.check_type,
                  critical_outcomes=bool(read_gameplay_state(session).rules.house_rules.ability_check_critical_outcomes),
                  replayed=False)
    if record.help_assist:
        result["help_assist"] = record.help_assist.model_dump()
    store_check_result(session,record,result)
    db.add(GameLog(
        session_id=session.id,role="system",log_type="dice",dice_result=result,
        visibility=scoped_visibility(session, record.visibility, user_id) if session.is_multiplayer else None,
        content=f"🎲 {character.name}【{record.check_type}】d20={result['d20']}，总值 {result['total']} vs DC {record.dc} → {'成功' if result['success'] else '失败'}",
    ))
    stamp = await commit_revisioned(db,session,session_changed=True,combat_changed=False)
    if session.is_multiplayer:
        await announce_check(db, session, read_gameplay_state(session).adjudication.checks[record.id])
    return {**result,"session_revision":stamp.session_revision}
