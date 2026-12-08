import asyncio

from services.combat_reaction_command_service import assert_no_pending_reaction
from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import assert_can_act, assert_session_access, get_session_or_404, get_user_id
from api.game_routes.action_multiplayer import (
    assert_current_speaker as _assert_current_speaker,
    handle_multiplayer_table_only_result as _handle_multiplayer_table_only_result,
    resolve_multiplayer_player as _resolve_multiplayer_player,
    run_multiplayer_table_gate as _run_multiplayer_table_gate,
)
from api.game_routes.action_runtime import (
    broadcast_dm_thinking as _broadcast_dm_thinking,
    load_latest_combat_state as _load_latest_combat_state,
    maybe_block_combat_input as _maybe_block_combat_input,
)
from database import get_db
from models import Character, GameLog, Module, Session
from schemas.game_requests import AITakeoverRequest, PlayerActionRequest
from schemas.game_responses import PlayerActionResponse
from services.character_roster import CharacterRoster
from services.game_action_source_service import normalize_action_source
from services.game_combat_action_service import execute_natural_language_combat_action
from services.game_exploration_service import execute_exploration_action
from services.adjudication_service import assert_no_pending_adjudication, continuation_text, finish_check, require_check
from services.gameplay_lock import gameplay_session_lock
from services.rest_service import close_hit_dice_window
from services.game_multiplayer_service import (
    apply_multiplayer_room_decision,
    broadcast_multiplayer_room_state,
)
from services.smoke_scenario_seed import (
    is_stage8_public_combat_sync_action,
    try_execute_stage7_5_seed_action,
    try_execute_stage8_public_combat_sync_action,
)
from services import room_service
from services.dm_thinking_service import clear_dm_thinking, clear_dm_thinking_state, start_dm_thinking
from services.game_action_idempotency_service import (
    action_idempotency_lock,
    action_payload_fingerprint,
    clear_pending_record,
    get_cached_action_response,
    mark_action_completed,
    normalize_idempotency_key,
    persist_completed_record,
    persist_pending_record,
)

router = APIRouter(prefix="/game", tags=["game"])


@router.get("/sessions/{session_id}/action-receipt")
async def get_action_receipt(
    session_id: str,
    key: str,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
) -> dict[str, str]:
    from services.game_action_idempotency_service import action_receipt_status
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    status = action_receipt_status(session, key=key, user_id=user_id)
    if status == "unknown":
        # Expiration alone cannot prove the worker stopped. Wait for the shared
        # writer queue, then re-read before allowing manual review of an orphan.
        async with gameplay_session_lock(session_id):
            await db.refresh(session)
            status = action_receipt_status(session, key=key, user_id=user_id)
    return {"status": status}


@router.post("/action", response_model=PlayerActionResponse)
async def player_action(
    req: PlayerActionRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """玩家行动统一入口：战斗自然语言分支 + 探索 DM Agent 分支。"""
    from services.exploration_reaction_service import project_exploration_logs

    async with gameplay_session_lock(req.session_id):
        response = await _player_action_locked(req, db, user_id)
        return project_exploration_logs(response, viewer_user_id=user_id)


async def _player_action_locked(req, db, user_id):
    try:
        session = await get_session_or_404(req.session_id,db)
        await assert_session_access(session,user_id,db)
        from services.character_control_service import reconcile_pending_control
        await reconcile_pending_control(db, session)
        key = normalize_idempotency_key(req.idempotency_key)
        if not key and not session.combat_active:
            from services.narrative_activity_service import has_coordinated_casting
            if has_coordinated_casting(session):
                raise HTTPException(422, '与持续施法并行的行动需要原请求编号，请刷新后重试。')
        if key and not req.resolution_id:
            cached = get_cached_action_response(session, key=key, viewer_user_id=user_id, fingerprint=action_payload_fingerprint(
                session_id=session.id, user_id=user_id, action_text=req.action_text,
                action_source=req.action_source, character_id=req.character_id,
                combat_id=req.combat_id, expected_turn_token=req.expected_turn_token,
            ))
            if cached is not None:
                cached_actor = cached.get('actor_character_id') or req.character_id
                if cached_actor:
                    await assert_can_act(session, user_id, cached_actor, db,
                                         require_current_turn=False, allow_incapacitated=True)
                from services.counterspell_cutting_words_service import CHECK_CHOICES
                if (cached.get('exploration_reaction_prompt') or {}).get('type') in CHECK_CHOICES:
                    from services.exploration_reaction_service import refresh_exploration_spell_prompt
                    cached = {**cached, 'exploration_reaction_prompt': await refresh_exploration_spell_prompt(
                        db, session, cached['exploration_reaction_prompt'])}
                if cached.get('awaiting_resolution'):
                    from services.game_action_idempotency_service import action_attack_receipt
                    from services.game_combat_action_service import replay_text_attack

                    linked = action_attack_receipt(session, key=key, user_id=user_id)
                    if linked is not None:
                        return await replay_text_attack(db, session, user_id, req, cached, linked)
                return cached
        if session.combat_active:
            from services.combat_boss_command_service import assert_no_pending_boss_window
            assert_no_pending_boss_window(session)
            from services.combat_command_service import assert_no_pending_smite, assert_no_pending_attack, assert_no_pending_spell
            current_combat = await _load_latest_combat_state(db, session.id)
            if current_combat:
                assert_no_pending_attack(current_combat)
                assert_no_pending_smite(current_combat)
                await assert_no_pending_reaction(db, current_combat)
                assert_no_pending_spell(current_combat)
                if not key or not req.combat_id or not req.expected_turn_token:
                    raise HTTPException(422, "战斗文字行动需要请求 ID、战斗 ID 和回合令牌")
                from api.combat._shared import _assert_expected_turn_token
                if str(current_combat.id) != req.combat_id:
                    raise HTTPException(409, "行动所属战斗已经变化，请刷新")
                _assert_expected_turn_token(current_combat, req.expected_turn_token, detail_prefix="Combat intent")
        elif req.combat_id:
            raise HTTPException(409, "原战斗已经结束，请刷新")

        key = normalize_idempotency_key(req.idempotency_key)
        if req.resolution_id:
            record = require_check(session,req.resolution_id,user_id=user_id)
            if req.character_id and req.character_id != record.actor_character_id:
                raise HTTPException(409, "续接角色与原检定不一致")
            await assert_can_act(session,user_id,record.actor_character_id,db,require_current_turn=False,
                                 allow_incapacitated=record.phase == 'completed')
            if record.phase == "completed":
                from services.exploration_reaction_service import (
                    project_saved_exploration_response, refresh_exploration_spell_prompt,
                )
                response = project_saved_exploration_response(session, record.response, viewer_user_id=user_id)
                from services.counterspell_cutting_words_service import CHECK_CHOICES
                if (response.get('exploration_reaction_prompt') or {}).get('type') in CHECK_CHOICES:
                    response['exploration_reaction_prompt'] = await refresh_exploration_spell_prompt(
                        db, session, response['exploration_reaction_prompt'])
                return response
            if record.phase != "resolved":
                raise HTTPException(409,"请先投掷并结算当前检定")
            req = req.model_copy(update={"action_text":continuation_text(record),"action_source":"system_action"})
        elif not session.combat_active:
            if key:
                cached = get_cached_action_response(session, key=key, viewer_user_id=user_id, fingerprint=action_payload_fingerprint(
                    session_id=session.id,user_id=user_id,action_text=req.action_text,action_source=req.action_source,
                    character_id=req.character_id, combat_id=req.combat_id, expected_turn_token=req.expected_turn_token,
                ))
                if cached is not None:
                    return cached
            if req.action_source == "system_action":
                raise HTTPException(400,"检定续接必须提供服务端的 resolution_id")
            assert_no_pending_adjudication(session)
        key = normalize_idempotency_key(req.idempotency_key)
        if key:
            return await _run_player_action_idempotently(req=req, db=db, user_id=user_id, key=key)
        return await _run_player_action(req=req, db=db, user_id=user_id)
    except asyncio.CancelledError:
        await asyncio.shield(_clear_failed_action_dm_thinking(db, req.session_id, user_id))
        raise
    except Exception:
        await _clear_failed_action_dm_thinking(db, req.session_id, user_id)
        raise


async def _clear_failed_action_dm_thinking(
    db: AsyncSession,
    session_id: str,
    actor_user_id: str,
) -> None:
    """Clear a separately committed thinking snapshot after any action failure."""
    try:
        await db.rollback()
        session = await db.get(Session, session_id)
        multiplayer = ((session.game_state or {}).get("multiplayer") or {}) if session else {}
        current = multiplayer.get("dm_thinking")
        if not current or current.get("by_user_id") not in {None, actor_user_id}:
            return
        await clear_dm_thinking(
            db,
            session,
            actor_user_id=actor_user_id,
            broadcast_room=True,
        )
    except Exception:
        # Cleanup must not replace the original action error.
        pass


async def _run_player_action_idempotently(
    *,
    req: PlayerActionRequest,
    db: AsyncSession,
    user_id: str,
    key: str,
):
    session = await get_session_or_404(req.session_id, db)
    await assert_session_access(session, user_id, db)
    session_id = session.id
    fingerprint = action_payload_fingerprint(
        session_id=session_id,
        user_id=user_id,
        action_text=req.action_text,
        action_source=req.action_source,
        character_id=req.character_id, combat_id=req.combat_id, expected_turn_token=req.expected_turn_token,
    )

    async with action_idempotency_lock(session_id, user_id, key):
        await db.refresh(session)
        if req.resolution_id:
            from services.character_control_service import reconcile_pending_control
            await reconcile_pending_control(db, session)
        cached = get_cached_action_response(session, key=key, fingerprint=fingerprint, viewer_user_id=user_id)
        if cached is not None:
            return cached
        await persist_pending_record(db, session, key=key, fingerprint=fingerprint, user_id=user_id)
    completed_in_business_transaction = False

    async def complete_in_business_transaction(response: dict, *, combat_attack_receipt=None) -> None:
        nonlocal completed_in_business_transaction
        normalized_response = PlayerActionResponse.model_validate(response).model_dump(mode="json")
        target_session = await db.get(Session, session_id)
        if target_session is None:
            raise HTTPException(404, "Session not found while completing idempotent action")
        mark_action_completed(
            target_session,
            key=key,
            fingerprint=fingerprint,
            response=normalized_response,
            combat_attack_receipt=combat_attack_receipt,
        )
        completed_in_business_transaction = True

    try:
        result = await _run_player_action(
            req=req,
            db=db,
            user_id=user_id,
            before_commit=complete_in_business_transaction,
        )
        if result.get("retryable"):
            await clear_pending_record(db, session_id, key=key, fingerprint=fingerprint)
            return result
        if completed_in_business_transaction:
            return result
        normalized_result = PlayerActionResponse.model_validate(result).model_dump(mode="json")
        await persist_completed_record(
            db,
            session,
            key=key,
            fingerprint=fingerprint,
            response=normalized_result,
        )
        return result
    except Exception:
        await clear_pending_record(db, session_id, key=key, fingerprint=fingerprint)
        raise


async def _run_player_action(
    *,
    req: PlayerActionRequest,
    db: AsyncSession,
    user_id: str,
    before_commit=None,
):
    session = await get_session_or_404(req.session_id, db)
    await assert_session_access(session, user_id, db)
    module = await db.get(Module, session.module_id)
    action_source = normalize_action_source(session, req.action_text, req.action_source)
    effective_action_text = req.action_text
    multiplayer_decision = None

    async def prepare_action_commit(response: dict, *, combat_attack_receipt=None) -> None:
        close_hit_dice_window(session)
        if req.resolution_id and not response.get('pending_activity'):
            finish_check(session,req.resolution_id,response)
        if session.is_multiplayer:
            clear_dm_thinking_state(session, actor_user_id=user_id)
        if before_commit:
            if combat_attack_receipt is not None:
                await before_commit(response, combat_attack_receipt=combat_attack_receipt)
            else:
                await before_commit(response)

    if session.is_multiplayer:
        await room_service.update_heartbeat(db, session.id, user_id)
        player = (
            await db.get(Character, require_check(session, req.resolution_id, user_id=user_id).actor_character_id)
            if req.resolution_id else await db.get(Character, req.character_id) if req.character_id
            else await _resolve_multiplayer_player(db, session, user_id)
        )
        if not session.combat_active:
            if player:
                await assert_can_act(session, user_id, player.id, db, require_current_turn=False)
            if not req.resolution_id:
                _assert_current_speaker(session, user_id)
            if not req.resolution_id and not is_stage8_public_combat_sync_action(req.action_text):
                multiplayer_decision = await _run_multiplayer_table_gate(
                    db=db,
                    session=session,
                    user_id=user_id,
                    req=req,
                )
                if not multiplayer_decision.should_call_base_dm:
                    return await _handle_multiplayer_table_only_result(
                        db=db,
                        session=session,
                        req=req,
                        user_id=user_id,
                        multiplayer_decision=multiplayer_decision,
                        before_commit=prepare_action_commit,
                    )
                effective_action_text = multiplayer_decision.effective_action_text or req.action_text
        dm_thinking = await start_dm_thinking(
            db,
            session,
            actor_user_id=user_id,
            action_text=req.action_text,
        )
        party_groups = ((session.game_state or {}).get("multiplayer", {}) or {}).get("party_groups") or []
        await _broadcast_dm_thinking(
            session.id,
            user_id,
            req.action_text,
            dm_thinking=dm_thinking,
            party_groups=party_groups,
        )
    else:
        player = await db.get(Character, (
            require_check(session, req.resolution_id, user_id=user_id).actor_character_id
            if req.resolution_id else req.character_id or session.player_character_id
        ))
        if not session.combat_active and player:
            await assert_can_act(session, user_id, player.id, db, require_current_turn=False)

    roster = CharacterRoster(db, session)
    characters = await roster.party()
    if player is None or player.id not in {c.id for c in characters}:
        raise HTTPException(403, "行动角色不在本队伍中")
    if action_source == "ai_generated_choice":
        choice_actor = ((session.game_state or {}).get("last_turn") or {}).get("last_actor_character_id")
        if choice_actor and choice_actor != player.id:
            raise HTTPException(409, "这些选项属于上一位行动角色，请为当前角色重新声明行动")
    combat_state = await _load_latest_combat_state(db, session.id) if session.combat_active else None

    db.add(GameLog(
        session_id=req.session_id,
        role="player",
        content=req.action_text,
        visibility=(require_check(session,req.resolution_id,user_id=user_id).visibility if req.resolution_id else None),
        log_type="narrative" if not session.combat_active else "combat",
    ))

    if session.combat_active:
        blocked = await _maybe_block_combat_input(
            db=db,
            session=session,
            action_text=req.action_text,
            action_source=action_source,
            before_commit=prepare_action_commit,
        )
        if blocked:
            await clear_dm_thinking(db, session, actor_user_id=user_id, broadcast_room=True)
            return blocked

    if session.combat_active and combat_state and player:
        await assert_can_act(session, user_id, player.id, db)
        try:
            result = await execute_natural_language_combat_action(
                db=db,
                session=session,
                combat_state=combat_state,
                player=player,
                characters=characters,
                action_text=req.action_text,
                user_id=user_id,
                before_commit=prepare_action_commit,
            )
            await clear_dm_thinking(db, session, actor_user_id=user_id, broadcast_room=True)
            return result
        except Exception:
            await db.rollback()
            fresh_session = await get_session_or_404(req.session_id, db)
            await clear_dm_thinking(db, fresh_session, actor_user_id=user_id, broadcast_room=True)
            raise

    multiplayer_room_state_changed = False

    async def after_multiplayer_success():
        nonlocal multiplayer_room_state_changed
        multiplayer_room_state_changed = await apply_multiplayer_room_decision(
            db=db,
            session=session,
            actor_user_id=user_id,
            multiplayer_decision=multiplayer_decision,
            commit=False,
            broadcast=False,
        )

    async def after_multiplayer_commit():
        if multiplayer_room_state_changed:
            await broadcast_multiplayer_room_state(db=db, session=session)

    after_multiplayer_success.multiplayer_visibility = (
        multiplayer_decision.visibility if multiplayer_decision else {}
    )
    after_multiplayer_success.multiplayer_table_reason = (
        multiplayer_decision.table_reason if multiplayer_decision else ""
    )
    after_multiplayer_success.multiplayer_table_decision = (
        multiplayer_decision.table_decision if multiplayer_decision else {}
    )

    stage7_5_result = await try_execute_stage7_5_seed_action(
        db=db,
        session=session,
        module=module,
        characters=characters,
        actor_user_id=user_id,
        action_text=effective_action_text,
        action_source=action_source,
        before_commit=prepare_action_commit,
    )
    if stage7_5_result is not None:
        await clear_dm_thinking(db, session, actor_user_id=user_id, broadcast_room=True)
        return stage7_5_result

    stage8_public_result = await try_execute_stage8_public_combat_sync_action(
        db=db,
        session=session,
        module=module,
        characters=characters,
        actor_user_id=user_id,
        action_text=effective_action_text,
        action_source=action_source,
        before_commit=prepare_action_commit,
    )
    if stage8_public_result is not None:
        await clear_dm_thinking(db, session, actor_user_id=user_id, broadcast_room=True)
        await _broadcast_deterministic_action_result(
            db,
            session,
            user_id,
            stage8_public_result,
        )
        return stage8_public_result

    return await execute_exploration_action(
        db=db,
        session=session,
        module=module,
        characters=characters,
        actor=player,
        actor_user_id=user_id,
        action_text=effective_action_text,
        public_action_text=req.action_text,
        action_source=action_source,
        combat_state=combat_state,
        after_success=after_multiplayer_success if multiplayer_decision else None,
        after_commit=after_multiplayer_commit if multiplayer_decision else None,
        before_commit=prepare_action_commit,
        continuation_check_id=req.resolution_id,
        activity_origin={'kind': 'action', 'key': normalize_idempotency_key(req.idempotency_key),
            'user_id': user_id, 'check_id': req.resolution_id,
            'fingerprint': action_payload_fingerprint(session_id=session.id, user_id=user_id,
                action_text=req.action_text, action_source=req.action_source, character_id=req.character_id,
                combat_id=req.combat_id, expected_turn_token=req.expected_turn_token)},
        room_decision={name: getattr(multiplayer_decision, name, default) for name, default in (
            ('clear_pending_group_ids', []), ('room_updates', {}))} if multiplayer_decision else None,
    )


@router.post("/sessions/{session_id}/ai-takeover", response_model=PlayerActionResponse)
async def ai_takeover_action(
    session_id: str,
    req: AITakeoverRequest = Body(default_factory=AITakeoverRequest),
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    from services.exploration_reaction_service import project_exploration_logs
    from services.exploration_takeover_service import execute_takeover

    async with gameplay_session_lock(session_id):
        session = await get_session_or_404(session_id, db)
        response = await execute_takeover(db=db, session=session, user_id=user_id, request=req)
        return project_exploration_logs(response, viewer_user_id=user_id)


async def _broadcast_deterministic_action_result(
    db: AsyncSession,
    session: Session,
    actor_user_id: str,
    result: dict,
) -> None:
    if not session.is_multiplayer:
        return
    try:
        from schemas.ws_events import DMResponded
        from services.game_multiplayer_service import send_dm_responded_with_visibility

        visibility = result.get("visibility") or {}
        await send_dm_responded_with_visibility(
            session=session,
            visibility=visibility,
            event=DMResponded(
                by_user_id=actor_user_id,
                action_type=result.get("type") or "deterministic_action",
                narrative=result.get("narrative") or "",
                companion_reactions=result.get("companion_reactions") or "",
                dice_display=result.get("dice_display") or [],
                combat_triggered=bool(result.get("combat_triggered")),
                combat_ended=bool(result.get("combat_ended")),
                visibility=visibility,
                table_reason=result.get("table_reason") or "",
                table_decision=result.get("table_decision") or {},
            ),
        )

        from api.combat._shared import _broadcast_combat
        from schemas.ws_events import CombatUpdate

        combat_state = await _load_latest_combat_state(db, session.id)
        await _broadcast_combat(
            session,
            combat_state,
            CombatUpdate(
                combat=result.get("combat_update"),
                combat_over=bool(result.get("combat_ended")),
                outcome=result.get("combat_end_result"),
                narration=result.get("narrative") or "",
                action=result.get("type") or "deterministic_action",
            ).with_revisions(
                combat_revision=session.combat_revision,
            ),
            db=db,
        )
    except Exception:
        pass
