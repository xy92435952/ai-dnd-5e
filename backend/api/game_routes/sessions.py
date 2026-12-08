from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, literal_column
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import assert_character_access, assert_module_access, assert_session_access, can_user_see_log, char_brief, get_session_or_404, get_user_id, serialize_log
from database import get_db
from models import Character, CombatState, GameLog, Module, Session
from schemas.game_requests import CreateSessionRequest
from schemas.game_responses import CreateSessionResponse, SessionDetail, SessionListItem
from services.character_roster import CharacterRoster
from services.campaign_visibility_service import public_campaign_state, public_game_state, public_log_entry
from services.dm_styles import normalize_dm_style
from services.game_opening_service import build_opening_choices, generate_opening
from services.location_graph_service import (
    build_location_graph_from_module,
    ensure_location_graph_state,
    public_location_graph,
)
from services.loot_service import build_loot_pool_from_module, ensure_loot_state, public_loot_pool
from services.module_content import get_first_scene_description, get_module_content
from services.room_group_service import ensure_multiplayer_state
from services.combat_thrown_recovery_service import public_thrown_recovery_pool
from services.gameplay_domain import initialize_gameplay, public_gameplay_state
from services.world_state_service import initialize_module_world
from services.progression_service import initialize_module_progression

router = APIRouter(prefix="/game", tags=["game"])


@router.post("/sessions", response_model=CreateSessionResponse)
async def create_session(
    req: CreateSessionRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """创建游戏会话（开始新冒险）"""
    mod_result = await db.execute(select(Module).where(Module.id == req.module_id))
    module = mod_result.scalar_one_or_none()
    if not module:
        raise HTTPException(404, "模组不存在")

    assert_module_access(module, user_id)
    await _assert_session_roster_access(db, req, user_id)
    from services.spell_source_policy_service import effective_spell_sources
    player = await db.get(Character, req.player_character_id)
    rules = req.rules
    if 'spell_sources' not in rules.model_fields_set:
        rules = rules.model_copy(update={'spell_sources': effective_spell_sources(character=player)})

    parsed = get_module_content(module)
    raw_scene = get_first_scene_description(parsed)
    dm_style = normalize_dm_style(req.dm_style)
    first_scene = await _generate_opening_with_legacy_patch(parsed, raw_scene, dm_style)

    location_graph = build_location_graph_from_module(parsed)
    loot_pool = build_loot_pool_from_module(parsed)
    opening_choices = build_opening_choices(parsed, location_graph)
    session = Session(
        user_id=user_id,
        module_id=req.module_id,
        player_character_id=req.player_character_id,
        current_scene=first_scene,
        session_history="",
        game_state={
            "companion_ids": req.companion_ids,
            "scene_index": 0,
            "flags": {},
            "dm_style": dm_style,
            "location_graph": location_graph,
            "loot_pool": loot_pool,
            "last_turn": {
                "player_choices": opening_choices,
                "needs_check": None,
                "last_actor_user_id": None,
            },
        },
        save_name=req.save_name or f"冒险-{module.name}",
    )
    db.add(session)
    await db.flush()

    roster = CharacterRoster(db, session)
    await roster.bind_companions(req.companion_ids)
    player = await db.get(Character, req.player_character_id)
    if player:
        player.session_id = session.id

    initialize_gameplay(session, await roster.party(), rules=rules)
    from services.physical_space_service import bind_authored_physical_scene, is_authored_module
    initialize_module_world(session, parsed, authored_physical=is_authored_module(module))
    bind_authored_physical_scene(session, module, await roster.party())
    initialize_module_progression(session, parsed, await roster.party())

    db.add(GameLog(
        session_id=session.id,
        role="dm",
        content=f"[开场] {first_scene}",
        log_type="narrative",
    ))
    await db.commit()
    await db.refresh(session)
    return {"session_id": session.id, "opening_scene": first_scene}


@router.get("/sessions", response_model=list[SessionListItem])
async def list_sessions(
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """获取当前用户的存档"""
    result = await db.execute(select(Session).where(Session.user_id == user_id).order_by(Session.updated_at.desc()))
    sessions = result.scalars().all()
    out = []
    for session in sessions:
        module = await db.get(Module, session.module_id)
        player = await db.get(Character, session.player_character_id) if session.player_character_id else None
        out.append({
            "id": session.id,
            "save_name": session.save_name,
            "module_name": module.name if module else "未知模组",
            "combat_active": session.combat_active,
            "updated_at": session.updated_at.isoformat() if session.updated_at else None,
            "player_name": player.name if player else None,
            "player_class": player.char_class if player else None,
            "player_level": player.level if player else None,
            "player_race": player.race if player else None,
            "is_multiplayer": session.is_multiplayer,
            "room_code": session.room_code,
            "host_user_id": session.host_user_id,
        })
    return out


@router.get("/sessions/{session_id}", response_model=SessionDetail)
async def get_session(
    session_id: str,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """获取会话完整状态（用于恢复游戏）"""
    session = await get_session_or_404(session_id, db)
    member = await assert_session_access(session, user_id, db)
    if session.is_multiplayer:
        await ensure_multiplayer_state(db, session.id)
    roster = CharacterRoster(db, session)
    player = await roster.player()
    controlled_player = player
    if session.is_multiplayer:
        controlled_player = await db.get(Character, member.character_id) if member and member.character_id else None
    module = await db.get(Module, session.module_id) if session.module_id else None
    from services.character_control_service import character_operator, pending_control_projection
    from services.gameplay_domain import controller_for
    party = await roster.party()
    from services.character_preparation_service import preparation_status
    from services.banishment_world_service import public_presence
    from services.combat_disguise_service import public_disguise_concentration
    controlled_ids = [character.id for character in party if await character_operator(db, session, character) == user_id]

    def party_brief(character):
        brief = char_brief(character)
        if character.id not in controlled_ids:
            brief['concentration'] = public_disguise_concentration(brief.get('concentration'))
        return {**brief, "session_id": session.id, "presence": public_presence(character, session),
            "preparation": preparation_status(session, character)}

    companions = [party_brief(character) for character in party if not controlled_player or character.id != controlled_player.id]
    parsed = get_module_content(module)

    # Old SQLite saves have second-resolution timestamps. rowid preserves their
    # insertion order; UUIDs cannot recover causality from timestamp ties.
    log_tiebreaker = literal_column("game_logs.rowid") if db.bind.dialect.name == "sqlite" else GameLog.id
    log_result = await db.execute(
        select(GameLog)
        .where(GameLog.session_id == session_id)
        .order_by(GameLog.created_at.desc(), log_tiebreaker.desc())
        .limit(50)
    )
    logs = list(reversed(log_result.scalars().all()))
    game_state = ensure_location_graph_state(
        await pending_control_projection(db, session),
        parsed,
    )
    game_state = ensure_loot_state(
        game_state,
        parsed,
    )
    public_state = dict(game_state or {})
    public_state["location_graph"] = public_location_graph(public_state.get("location_graph"))
    public_state["loot_pool"] = public_loot_pool(public_state.get("loot_pool"))
    public_state["thrown_weapon_recovery_pool"] = public_thrown_recovery_pool(
        public_state.get("thrown_weapon_recovery_pool")
    )
    public_state = public_game_state(
        public_state,
        session.campaign_state,
        viewer_character_id=set(controlled_ids),
        viewer_user_id=user_id,
    )
    if prompt := public_state.get("pending_exploration_reaction"):
        from services.exploration_reaction_service import refresh_exploration_spell_prompt
        public_state["pending_exploration_reaction"] = await refresh_exploration_spell_prompt(db, session, prompt)
    if (session.game_state or {}).get('_feather_fall_motion'):
        from services.feather_fall_motion_service import public_feather_fall_descents
        public_state['feather_fall_descents'] = public_feather_fall_descents(session, set(controlled_ids))
    public_state["gameplay"] = public_gameplay_state(
        session, viewer_character_id=set(controlled_ids),
    )
    public_state["gameplay"]["controllers"] = {
        str(character.id): controller_for(session, character).model_dump(mode="json") for character in party
    }
    from services.entity_visual_service import public_npc_portraits
    public_state["npcs"] = public_npc_portraits(parsed, public_state["gameplay"],
        viewer_character_id=set(controlled_ids))
    from services.exploration_activity_service import current_activity, activity_summary
    timed_activity = current_activity(session)
    visible_logs = [public_log_entry(serialize_log(log), session.campaign_state,
        viewer_character_id=set(controlled_ids)) for log in logs if can_user_see_log(log, user_id)]
    return {
        "pending_activity": activity_summary(timed_activity) if timed_activity and timed_activity.phase in {'running', 'waiting'} else None,
        "session_id": session.id,
        "session_revision": int(session.session_revision or 0),
        "combat_revision": int(session.combat_revision or 0),
        "save_name": session.save_name,
        "is_multiplayer": bool(session.is_multiplayer),
        "controlled_character_ids": controlled_ids,
        "module_id": session.module_id,
        "module_name": module.name if module else None,
        "current_scene": session.current_scene,
        "combat_active": session.combat_active,
        "game_state": public_state,
        "player": party_brief(controlled_player) if controlled_player else None,
        "companions": companions,
        "logs": visible_logs,
        "skill_whispers": [log for log in visible_logs if log.get('log_type') == 'skill_whisper'],
        "campaign_state": public_campaign_state(session.campaign_state),
    }


@router.delete("/sessions/{session_id}")
async def delete_session(
    session_id: str,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """删除游戏存档及关联数据"""
    result = await db.execute(select(Session).where(Session.id == session_id))
    session = result.scalar_one_or_none()
    if not session:
        raise HTTPException(404, "存档不存在")
    if session.is_multiplayer:
        raise HTTPException(400, "Use the room leave endpoint for multiplayer sessions")
    if session.user_id and session.user_id != user_id:
        raise HTTPException(403, "无权删除他人的存档")

    from sqlalchemy import delete as sql_delete
    from sqlalchemy import update as sql_update

    await db.execute(sql_update(Character).where(Character.session_id == session_id).values(session_id=None))
    await db.execute(sql_delete(CombatState).where(CombatState.session_id == session_id))
    await db.execute(sql_delete(GameLog).where(GameLog.session_id == session_id))

    roster = CharacterRoster(db, session)
    await roster.delete_ai_companions()
    await db.delete(session)
    await db.commit()
    return {"ok": True}


async def _generate_opening_with_legacy_patch(parsed: dict, raw_scene: str, dm_style: str | None = None) -> str:
    """Honor historical tests/tools that monkeypatch api.game._generate_opening."""
    try:
        import api.game as game_module
        patched = getattr(game_module, "_generate_opening", None)
        if patched and patched is not generate_opening:
            try:
                return await patched(parsed, raw_scene, dm_style)
            except TypeError:
                return await patched(parsed, raw_scene)
    except Exception:
        pass
    return await generate_opening(parsed, raw_scene, dm_style)


async def _assert_session_roster_access(
    db: AsyncSession,
    req: CreateSessionRequest,
    user_id: str,
) -> None:
    player = await db.get(Character, req.player_character_id)
    if not player:
        raise HTTPException(404, "Player character not found")
    await assert_character_access(player, user_id, db, allow_room_ai=False)

    for companion_id in req.companion_ids or []:
        companion = await db.get(Character, companion_id)
        if not companion:
            raise HTTPException(404, "Companion character not found")
        if companion.user_id and companion.user_id != user_id:
            raise HTTPException(403, "Cannot bind another user's character")
        if companion.is_player and companion.user_id != user_id:
            raise HTTPException(403, "Cannot bind player character as companion")
        if companion.session_id:
            owner_session = await get_session_or_404(companion.session_id, db)
            await assert_session_access(owner_session, user_id, db)
