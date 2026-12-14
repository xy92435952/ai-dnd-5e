from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.character_create import create_player_character as _create_player_character
from api.character_party import generate_ai_party as _generate_ai_party
from api.character_progression import (
    level_up_character as _level_up_character,
    update_character_exhaustion as _update_character_exhaustion,
    update_character_prepared_spells as _update_character_prepared_spells,
)
from api.deps import assert_character_access, get_user_id
from database import get_db
from services.character_mutation_service import campaign_character_write
from models import Character, CombatState, Session
from services.gameplay_lock import gameplay_session_lock
from services.combat_death_save_service import turn_token
from services.progression_service import character_advancement
from schemas.chronicle import VeteranSummary, legacy_entries
from schemas.quick_character import QuickCharacterDraftRequest, QuickCharacterDraftResponse
from services.quick_character_builder_service import quick_draft
from schemas.character_requests import (
    CreateCharacterRequest,
    EldritchInvocationLearningCommand,
    ExhaustionRequest,
    GeneratePartyRequest,
    LevelUpRequest,
    MetamagicLearningCommand,
    RacialCantripLearningCommand,
    IllusionCantripLearningCommand,
    PactTomeLearningCommand,
    MagicalSecretsLearningCommand,
    PreparedSpellsRequest,
)
from schemas.game_responses import (
    CharacterDetail,
    CharacterOptionsResponse,
    ExhaustionUpdateResult,
    GeneratePartyResponse,
    LevelUpResult,
    PlayerActionResponse,
    PreparedSpellsResult,
)
from services.character_options_service import build_character_options
from services.character_serializer import serialize_character
from services.spell_service import spell_service
from schemas.exploration_activity import CancelExplorationActivity, ContinueNarrativeActivity

router = APIRouter(prefix="/characters", tags=["characters"])


@router.post('/{character_id}/magical-secrets')
async def learn_character_magical_secrets(character_id: str, req: MagicalSecretsLearningCommand,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    from api.character_magical_secrets import learn_magical_secrets
    return await learn_magical_secrets(character_id, req, db, user_id)


@router.post('/{character_id}/pact-tome')
async def learn_character_pact_tome(character_id: str, req: PactTomeLearningCommand,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    from api.character_pact_tome import learn_pact_tome
    return await learn_pact_tome(character_id, req, db, user_id)


@router.get("/options", response_model=CharacterOptionsResponse)
async def get_character_options():
    """获取角色创建所有可选项，含种族加值/职业技能选择等元数据"""
    return build_character_options(spell_service)


@router.post('/quick-draft', response_model=QuickCharacterDraftResponse)
async def draft_character(req: QuickCharacterDraftRequest, db: AsyncSession = Depends(get_db),
                          user_id: str = Depends(get_user_id)):
    return await quick_draft(db, req, user_id)


@router.post("/create", response_model=CharacterDetail)
async def create_character(
    req: CreateCharacterRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """创建玩家角色（含种族加值、熟练校验）"""
    async with gameplay_session_lock('portrait-assets'):
        return await _create_player_character(db=db, req=req, user_id=user_id)


@router.post("/generate-party", response_model=GeneratePartyResponse)
async def generate_party(
    req: GeneratePartyRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """生成 AI 队友，自动应用种族加值和熟练。"""
    return await _generate_ai_party(db=db, req=req, user_id=user_id)


@router.get("/veterans", response_model=list[VeteranSummary])
async def list_veterans(db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    characters = await db.scalars(select(Character).where(Character.user_id == user_id)
        .order_by(Character.created_at.desc(), Character.id))
    veterans = []
    for char in characters:
        legacy = legacy_entries(char)
        if legacy or char.session_id:
            veterans.append(VeteranSummary(
                id=char.id, name=char.name, race=char.race, char_class=char.char_class,
                level=char.level, background=char.background, chronicle_legacy=legacy,
            ))
    return veterans


@router.get("/{character_id}", response_model=CharacterDetail)
async def get_character(
    character_id: str,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    result = await db.execute(select(Character).where(Character.id == character_id))
    char = result.scalar_one_or_none()
    if not char:
        raise HTTPException(404, "角色不存在")
    await assert_character_access(char, user_id, db)
    async with gameplay_session_lock(char.session_id or f"character:{character_id}"):
        await db.refresh(char)
        await assert_character_access(char, user_id, db)
        session = await db.get(Session, char.session_id) if char.session_id else None
        if session:
            await db.refresh(session)
        advancement = character_advancement(session, char)
        if session and not advancement.get("configured"):
            from models import Module
            from services.module_content import get_module_content
            content = get_module_content(await db.get(Module, session.module_id))
            advancement["can_import"] = bool(content.get("gameplay_milestones")) and user_id == (session.host_user_id if session.is_multiplayer else session.user_id)
        combat = await db.scalar(select(CombatState).where(CombatState.session_id == session.id)
                                 .order_by(CombatState.created_at.desc())) if session and session.combat_active else None
        context = {"expected_session_revision": int(session.session_revision or 0),
                   "combat_id": str(combat.id) if combat else None,
                   "expected_turn_token": turn_token(combat) if combat else None,
                   "combat_active": bool(session.combat_active)} if session else None
        from services.character_preparation_service import preparation_status
        from services.spell_source_policy_service import effective_spell_sources
        from services.exploration_activity_service import pending_activity_command
        return {**serialize_character(char), "advancement": advancement, "command_context": context,
                "spell_source_policy": effective_spell_sources(session, char).model_dump(),
                "pending_activity_command": await pending_activity_command(db, session, char, user_id) if session else None,
                "preparation": preparation_status(session, char)}


@router.post('/{character_id}/metamagic')
async def learn_character_metamagic(character_id: str, req: MetamagicLearningCommand,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    """Fill unchosen 2014 slots; never respec or grant spell execution support."""
    from api.deps import assert_character_write_access, assert_can_act, broadcast_to_session
    from services.character_level_up_receipt_service import replay_level_up, remember_level_up
    from services.metamagic_learning_service import learn_options, learning_view
    from services.adjudication_service import assert_no_pending_adjudication
    from services.gameplay_domain import read_gameplay_state
    from schemas.ws_events import GameplayUpdated
    char = await db.get(Character, character_id)
    if char is None:
        raise HTTPException(404, '角色不存在。')
    bound = char.session_id
    async with gameplay_session_lock(bound or f'character:{character_id}'):
        await db.refresh(char)
        if char.session_id != bound:
            raise HTTPException(409, '角色所在战役已变化，请刷新。')
        await assert_character_write_access(char, user_id, db)
        key = 'metamagic:' + req.request_id
        payload = {'kind': 'metamagic_learning', 'character_id': character_id, **req.model_dump()}
        cached = replay_level_up(char, key, payload)
        if cached is not None:
            return cached
        session = await db.get(Session, bound) if bound else None
        if bound and session is None:
            raise HTTPException(409, '角色所属战役不存在。')
        if session:
            await db.refresh(session)
            if req.expected_session_revision != int(session.session_revision or 0):
                raise HTTPException(409, '战役状态已变化，请刷新后重新补选。')
            if session.combat_active:
                raise HTTPException(409, '请先结束战斗再补选超魔。')
            assert_no_pending_adjudication(session)
            if any(row.caster_id == str(char.id) and row.phase in {'casting', 'ready'}
                   for row in read_gameplay_state(session).adjudication.long_castings.values()):
                raise HTTPException(409, '请先完成或停止当前施法。')
            await assert_can_act(session, user_id, char.id, db, require_current_turn=False)
        if req.expected_level != char.level or req.combat_id or req.expected_turn_token:
            raise HTTPException(409, '角色等级或战斗状态已变化，请刷新。')
        selected = learn_options(char.char_class, char.level, req.metamagic_choices,
            resources=char.class_resources, old_level=char.level)
        try:
            char.class_resources = {**(char.class_resources or {}), 'metamagic_known': selected}
            result = {'request_id': req.request_id, **learning_view(char)}
            if session:
                from services.state_revision_service import advance_revisions
                await advance_revisions(db, session, session_changed=True, combat_changed=False)
                result.update(session_revision=session.session_revision, combat_revision=session.combat_revision)
            remember_level_up(char, key, payload, result)
            await db.commit()
        except BaseException:
            await db.rollback()
            raise
        if session and session.is_multiplayer:
            await broadcast_to_session(session, GameplayUpdated(reason='character_changed').with_revisions(
                session_revision=session.session_revision, combat_revision=session.combat_revision))
        return result


@router.post('/{character_id}/illusion-cantrip')
@campaign_character_write()
async def learn_character_illusion_cantrip(character_id: str, req: IllusionCantripLearningCommand,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    """Settle a legacy Illusion wizard's one unused subclass grant."""
    from services.character_level_up_receipt_service import replay_level_up, remember_level_up
    from services.gameplay_domain import read_gameplay_state
    from services.improved_minor_illusion_learning_service import KEY, grant_for, learning_view
    from services.spell_source_policy_service import effective_spell_sources

    char = await db.get(Character, character_id)
    key = 'illusion-cantrip:' + req.request_id
    payload = req.model_dump()
    if not char.session_id:
        cached = replay_level_up(char, key, payload)
        if cached is not None:
            return cached
    if req.expected_level != char.level or req.combat_id or req.expected_turn_token:
        raise HTTPException(409, '角色等级或战斗状态已变化，请刷新。')
    session = await db.get(Session, char.session_id) if char.session_id else None
    if session and any(row.caster_id == str(char.id) and row.phase in {'casting', 'ready'}
            for row in read_gameplay_state(session).adjudication.long_castings.values()):
        raise HTTPException(409, '请先完成或停止当前施法。')
    record = grant_for(char, req.illusion_cantrip, policy=effective_spell_sources(session, char))
    char.class_resources = {**(char.class_resources or {}), KEY: record}
    result = {'request_id': req.request_id, **learning_view(char)}
    if not session:
        remember_level_up(char, key, payload, result)
    return result


@router.post('/{character_id}/eldritch-invocations')
@campaign_character_write()
async def learn_character_eldritch_invocation(character_id: str, req: EldritchInvocationLearningCommand,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    from services.character_level_up_receipt_service import replay_level_up, remember_level_up
    from services.eldritch_invocation_service import learn_mask_of_many_faces, learning_view
    from services.gameplay_domain import read_gameplay_state
    from services.spell_source_policy_service import effective_spell_sources

    char = await db.get(Character, character_id)
    key = 'eldritch-invocations:' + req.request_id
    payload = req.model_dump()
    if not char.session_id:
        cached = replay_level_up(char, key, payload)
        if cached is not None:
            return cached
    if req.expected_level != char.level or req.combat_id or req.expected_turn_token:
        raise HTTPException(409, '角色等级或战斗状态已变化，请刷新。')
    session = await db.get(Session, char.session_id) if char.session_id else None
    if session and any(row.caster_id == str(char.id) and row.phase in {'casting', 'ready'}
            for row in read_gameplay_state(session).adjudication.long_castings.values()):
        raise HTTPException(409, '请先完成或停止当前施法。')
    learn_mask_of_many_faces(char, effective_spell_sources(session, char))
    result = {'request_id': req.request_id, **learning_view(char)}
    if not session:
        remember_level_up(char, key, payload, result)
    return result


@router.post('/{character_id}/racial-cantrip')
async def learn_character_racial_cantrip(character_id: str, req: RacialCantripLearningCommand,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    """Fill one missing High Elf grant without rewriting class lists or legacy saves."""
    from api.deps import assert_character_write_access, assert_can_act, broadcast_to_session
    from services.character_level_up_receipt_service import replay_level_up, remember_level_up
    from services.racial_cantrip_service import learn, learned, learning_view
    from services.spell_source_policy_service import effective_spell_sources
    from services.adjudication_service import assert_no_pending_adjudication
    from services.gameplay_domain import read_gameplay_state
    from schemas.ws_events import GameplayUpdated
    char = await db.get(Character, character_id)
    if char is None:
        raise HTTPException(404, '角色不存在。')
    bound = char.session_id
    async with gameplay_session_lock(bound or f'character:{character_id}'):
        await db.refresh(char)
        if char.session_id != bound:
            raise HTTPException(409, '角色所在战役已变化，请刷新。')
        await assert_character_write_access(char, user_id, db)
        key = 'racial-cantrip:' + req.request_id
        payload = {'kind': 'racial_cantrip_learning', 'character_id': character_id, **req.model_dump()}
        cached = replay_level_up(char, key, payload)
        if cached is not None:
            return cached
        session = await db.get(Session, bound) if bound else None
        if bound and session is None:
            raise HTTPException(409, '角色所属战役不存在。')
        if session:
            await db.refresh(session)
            if req.expected_session_revision != int(session.session_revision or 0):
                raise HTTPException(409, '战役状态已变化，请刷新后重新补选。')
            if session.combat_active:
                raise HTTPException(409, '请先结束战斗再补选种族戏法。')
            assert_no_pending_adjudication(session)
            if any(row.caster_id == str(char.id) and row.phase in {'casting', 'ready'}
                   for row in read_gameplay_state(session).adjudication.long_castings.values()):
                raise HTTPException(409, '请先完成或停止当前施法。')
            await assert_can_act(session, user_id, char.id, db, require_current_turn=False)
        if req.expected_level != char.level or req.combat_id or req.expected_turn_token:
            raise HTTPException(409, '角色等级或战斗状态已变化，请刷新。')
        if learned(char) is not None:
            raise HTTPException(409, '种族戏法已选定，2014规则不允许在此任意替换。')
        selected = learn(char.race, req.racial_cantrip, policy=effective_spell_sources(session, char))
        try:
            char.class_resources = {**(char.class_resources or {}), 'racial_cantrip': selected}
            result = {'request_id': req.request_id, **learning_view(char)}
            if session:
                from services.state_revision_service import advance_revisions
                await advance_revisions(db, session, session_changed=True, combat_changed=False)
                result.update(session_revision=session.session_revision, combat_revision=session.combat_revision)
            remember_level_up(char, key, payload, result)
            await db.commit()
        except BaseException:
            await db.rollback()
            raise
        if session and session.is_multiplayer:
            await broadcast_to_session(session, GameplayUpdated(reason='character_changed').with_revisions(
                session_revision=session.session_revision, combat_revision=session.combat_revision))
        return result


@router.post('/{character_id}/narrative-activity', response_model=PlayerActionResponse)
async def continue_character_narrative(character_id: str, req: ContinueNarrativeActivity,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    from api.deps import assert_character_write_access, assert_can_act
    from services.exploration_activity_service import current_activity
    from services.narrative_activity_service import continue_narrative_activity
    char = await db.get(Character, character_id)
    if char is None:
        raise HTTPException(404, '角色不存在')
    session_id = char.session_id
    async with gameplay_session_lock(session_id or f'character:{character_id}'):
        await db.refresh(char)
        if not session_id or char.session_id != session_id:
            raise HTTPException(409, '角色所在战役已变化，请刷新。')
        await assert_character_write_access(char, user_id, db)
        session = await db.get(Session, session_id)
        if session is None:
            raise HTTPException(409, '角色所属战役不存在。')
        await db.refresh(session)
        await assert_can_act(session, user_id, character_id, db, require_current_turn=False, allow_incapacitated=True)
        row = current_activity(session)
        if not row or row.id != req.activity_id or row.character_id != character_id or row.kind != 'narrative':
            raise HTTPException(409, '原叙事活动已不存在，请刷新当前结果。')
        try:
            return await continue_narrative_activity(db, session, char, row, user_id=user_id)
        except BaseException:
            await db.rollback()
            raise


@router.post('/{character_id}/activity/cancel')
async def cancel_character_activity(character_id: str, req: CancelExplorationActivity,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    from api.deps import assert_character_write_access, assert_can_act, broadcast_to_session
    from services.exploration_activity_service import current_activity, interrupt_activity
    from services.combat_command_service import combat_receipt
    from services.state_revision_service import commit_revisioned
    from schemas.ws_events import GameplayUpdated
    char = await db.get(Character, character_id)
    if char is None:
        raise HTTPException(404, '角色不存在')
    session_id = char.session_id
    async with gameplay_session_lock(session_id or f'character:{character_id}'):
        await db.refresh(char)
        if not session_id or char.session_id != session_id:
            raise HTTPException(409, '角色所在战役已变化，请刷新。')
        await assert_character_write_access(char, user_id, db)
        session = await db.get(Session, session_id)
        if session is None:
            raise HTTPException(409, '角色所属战役不存在。')
        await db.refresh(session)
        await assert_can_act(session, user_id, character_id, db, require_current_turn=False, allow_incapacitated=True)
        row = current_activity(session)
        if not row or row.id != req.activity_id or row.character_id != character_id:
            raise HTTPException(409, '这次活动已不存在或已被新的活动替代。')
        key = f'character-command:{character_id}:{row.request_id}'
        if row.phase not in {'running', 'waiting'}:
            receipt = combat_receipt(session, key)
            return receipt.response if receipt else {'status': row.phase, 'pending_activity': None}
        interrupt_activity(session, reason='cancelled')
        await commit_revisioned(db, session, session_changed=True, combat_changed=False)
        response = combat_receipt(session, key)
        result = response.response if response else {'status': 'interrupted', 'pending_activity': None}
    if session.is_multiplayer:
        await broadcast_to_session(session, GameplayUpdated(reason='activity_cancelled').with_revisions(
            session_revision=session.session_revision, combat_revision=session.combat_revision))
    return result


@router.patch("/{character_id}/prepared-spells", response_model=PreparedSpellsResult)
@campaign_character_write()
async def update_prepared_spells(
    character_id: str,
    req: PreparedSpellsRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """更新已准备法术（法师/牧师/德鲁伊专用，上限 = 等级 + 施法调整值）"""
    return await _update_character_prepared_spells(
        db=db,
        character_id=character_id,
        req=req,
        user_id=user_id,
    )


@router.post("/{character_id}/level-up", response_model=LevelUpResult)
async def level_up(
    character_id: str,
    req: LevelUpRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """角色升级：递增等级，重算衍生属性、HP、法术位和 ASI/专长。"""
    return await _level_up_character(
        db=db,
        character_id=character_id,
        req=req,
        user_id=user_id,
    )


@router.patch("/{character_id}/exhaustion", response_model=ExhaustionUpdateResult)
@campaign_character_write("manual")
async def update_exhaustion(
    character_id: str,
    req: ExhaustionRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """Increase or decrease exhaustion level (0-6). Level 6 = death."""
    return await _update_character_exhaustion(
        db=db,
        character_id=character_id,
        req=req,
        user_id=user_id,
    )
