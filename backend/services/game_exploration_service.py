import asyncio
import json
from datetime import datetime
from typing import Optional

from config import settings
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from models import Character, CombatState, Module, Session
from services.context_builder import ContextBuilder
from services.dm_thinking_service import clear_dm_thinking, clear_dm_thinking_state
from services.game_combat_setup_service import init_combat
from services.game_multiplayer_service import send_dm_responded_with_visibility
from services.multiplayer_dice_ceremony_service import announce_check, narrating_check, scoped_visibility
from services.langgraph_client import langgraph_client
from services.exploration_reaction_service import project_exploration_reaction_prompt
from services.state_applicator import StateApplicator
from services.state_revision_service import commit_revisioned
from services.adjudication_service import check_prompt, choice_check_proposal, register_pending_check, require_check
from services.dm_timing import timed_stage, timing_stage


@timed_stage('exploration_action')
async def execute_exploration_action(
    *,
    db: AsyncSession,
    session: Session,
    module: Optional[Module],
    characters: list[Character],
    actor: Optional[Character],
    actor_user_id: str,
    action_text: str,
    public_action_text: str | None = None,
    action_source: str = "human_input",
    combat_state: Optional[CombatState] = None,
    is_takeover: bool = False,
    takeover_by_user_id: Optional[str] = None,
    after_success=None,
    after_commit=None,
    before_commit=None,
    continuation_check_id: str | None = None,
    turn_user_id: str | None = None,
    activity_origin: dict | None = None,
    room_decision: dict | None = None,
) -> dict:
    """Run the shared exploration DM flow used by /game/action and AI takeover."""
    from fastapi import HTTPException
    from services.banishment_world_service import present_in_scene
    if actor is not None and not present_in_scene(actor, session):
        raise HTTPException(409, '该角色不在当前场景，请切换至在场队员继续冒险；离场不会删除角色。')
    from api.game_routes.action_stream import current_action_stream
    stream = current_action_stream.get()
    displayed_action = action_text if public_action_text is None else public_action_text
    proposal = choice_check_proposal(session, displayed_action) if action_source == 'ai_generated_choice' else None
    multiplayer_visibility = getattr(after_success, 'multiplayer_visibility', {}) if after_success else {}
    if continuation_check_id:
        record = require_check(session, continuation_check_id, user_id=actor_user_id)
        multiplayer_visibility = scoped_visibility(session, record.visibility, actor_user_id)

    builder = ContextBuilder(session=session, module=module, characters=characters, combat_state=combat_state)
    inputs = None if stream else await builder.build(player_action=action_text, current_actor_id=actor.id if actor else None)
    session_id = session.id
    is_multiplayer = bool(session.is_multiplayer)
    thinking_cleared_for_success = False
    try:
        try:
            if proposal:
                dm_result = {"success":True,"result":json.dumps({
                    "action_type":"skill_check","narrative":f"你准备尝试：{displayed_action}。请进行{proposal['check_type']}检定。",
                    "needs_check":proposal,"state_delta":{},"player_choices":[],
                },ensure_ascii=False)}
            else:
                if inputs is None:
                    inputs = await builder.build(player_action=action_text, current_actor_id=actor.id if actor else None)
                inputs.update(action_source=action_source, conversation_id=session.id)
                if stream and stream.started:
                    await stream.announce()
                    operation = langgraph_client.call_dm_agent_stream(
                        on_narrative_beat=stream.beat, committed_history=stream.history, **inputs,
                    )
                else:
                    operation = langgraph_client.call_dm_agent(**inputs)
                async with narrating_check(session, continuation_check_id):
                    dm_result = await asyncio.wait_for(operation, timeout=max(0.1, float(settings.dm_agent_timeout_seconds)))
        except asyncio.TimeoutError as exc:
            await db.rollback()
            return _build_llm_failure_response(
                exc,
                code="llm_timeout",
                message="AI DM 回应超时，当前行动尚未写入剧情。请稍后重试同一个行动。",
            )
        except Exception as exc:
            await db.rollback()
            return _build_llm_failure_response('Model response failed.' if stream else exc)
        if not dm_result.get("success", True):
            await db.rollback()
            return _build_llm_failure_response('Model response failed validation.' if stream else
                                               dm_result.get("error", "Unknown DM agent error"))
        if stream:
            try:
                payload = json.loads(dm_result.get('result') or '')
                narrative = payload.get('narrative') if isinstance(payload, dict) else None
                if not isinstance(narrative, str) or not narrative.strip():
                    raise ValueError('Invalid narrative')
            except (ValueError, TypeError):
                await db.rollback()
                return _build_llm_failure_response('Model response failed validation.', code='invalid_adjudication')

        if continuation_check_id:
            try:
                returned = json.loads(dm_result["result"])
                if (returned.get("needs_check") or {}).get("required"):
                    await db.rollback()
                    return _build_llm_failure_response("DM attempted to reroll a resolved check",code="invalid_adjudication",message="检定结果已保存，DM 尚未完成结果叙述，请重试续接。")
            except (ValueError,TypeError,AttributeError):
                await db.rollback()
                return _build_llm_failure_response("Invalid continuation output")
        if session.is_multiplayer and not continuation_check_id:
            try:
                proposal = json.loads(dm_result["result"]).get("needs_check")
            except (ValueError, TypeError, AttributeError):
                proposal = None
            if isinstance(proposal, dict) and proposal.get("required"):
                multiplayer_visibility = scoped_visibility(session, multiplayer_visibility, actor_user_id)
        multiplayer_table_reason = getattr(after_success, "multiplayer_table_reason", "") if after_success else ""
        multiplayer_table_decision = getattr(after_success, "multiplayer_table_decision", {}) if after_success else {}
        _attach_multiplayer_table_metadata(
            dm_result=dm_result,
            multiplayer_visibility=multiplayer_visibility,
            multiplayer_table_reason=multiplayer_table_reason,
            multiplayer_table_decision=multiplayer_table_decision,
        )

        from services.narrative_activity_service import stage_narrative_activity
        staged = await stage_narrative_activity(db=db, session=session, actor=actor, actor_user_id=actor_user_id,
            dm_result=dm_result, displayed_action=displayed_action, origin=activity_origin,
            multiplayer_visibility=multiplayer_visibility, multiplayer_table_reason=multiplayer_table_reason,
            multiplayer_table_decision=multiplayer_table_decision, room_decision=room_decision,
            is_takeover=is_takeover, takeover_by_user_id=takeover_by_user_id, turn_user_id=turn_user_id,
            before_commit=before_commit)
        if staged is not None:
            thinking_cleared_for_success = bool(session.is_multiplayer)
            return staged
        response = await apply_exploration_output(db=db, session=session, module=module, characters=characters,
            actor=actor, actor_user_id=actor_user_id, dm_result=dm_result, displayed_action=displayed_action,
            multiplayer_visibility=multiplayer_visibility, multiplayer_table_reason=multiplayer_table_reason,
            multiplayer_table_decision=multiplayer_table_decision, combat_state=combat_state,
            is_takeover=is_takeover, takeover_by_user_id=takeover_by_user_id, turn_user_id=turn_user_id,
            after_success=after_success, after_commit=after_commit, before_commit=before_commit,
            continuation_check_id=continuation_check_id, narrative_origin=activity_origin)
        thinking_cleared_for_success = bool(session.is_multiplayer)
        return response
    finally:
        if is_multiplayer and not stream and not thinking_cleared_for_success:
            try:
                await db.rollback()
                fresh_session = await db.get(Session, session_id)
                if fresh_session:
                    await clear_dm_thinking(
                        db,
                        fresh_session,
                        actor_user_id=actor_user_id,
                        broadcast_room=True,
                    )
            except Exception:
                pass


async def apply_exploration_output(*, db, session, module, characters, actor, actor_user_id,
        dm_result, displayed_action, multiplayer_visibility, multiplayer_table_reason,
        multiplayer_table_decision, combat_state=None, is_takeover=False, takeover_by_user_id=None,
        after_success=None, after_commit=None, before_commit=None, continuation_check_id=None,
        turn_user_id=None, time_paid_activity_id=None, narrative_origin=None):
    """Apply one saved or freshly generated result in its owning transaction."""
    applicator = StateApplicator(db)
    with timing_stage('state_apply'):
        applied = await applicator.apply(
            session=session,
            result_json=dm_result["result"],
            characters=characters,
            combat_state=combat_state,
            actor_user_id=actor_user_id,
            source_action_id=continuation_check_id or time_paid_activity_id,
            narrative_origin=narrative_origin,
            **({"time_paid_activity_id": time_paid_activity_id} if time_paid_activity_id else {}),
        )

    if applied.combat_triggered:
        await init_combat(
            session=session,
            initial_enemies=applied.initial_enemies,
            characters=characters,
            module=module,
            db=db,
        )

    if after_success:
        await after_success()

    if (applied.needs_check or {}).get("required"):
        if actor is None:
            raise ValueError("A pending check must belong to an acting character")
        record = register_pending_check(
            session,applied.needs_check,character_id=actor.id,user_id=actor_user_id,
            action_text=displayed_action, visibility=multiplayer_visibility, actor_name=actor.name,
        )
        applied.needs_check = check_prompt(record)

    _persist_last_turn(
        session=session,
        applied=applied,
        actor_user_id=actor_user_id,
        actor_character_id=actor.id if actor else None,
        is_takeover=is_takeover,
        takeover_by_user_id=takeover_by_user_id,
        visible_to_user_ids=multiplayer_visibility.get("visible_to_user_ids"),
    )
    next_speaker_user_id = None
    if (
        session.is_multiplayer
        and not session.combat_active
        and not applied.combat_triggered
        and not applied.exploration_reaction_prompt
        and not (applied.needs_check or {}).get("required")
    ):
        from api.ws import _advance_speaker

        next_speaker_user_id = await _advance_speaker(
            db,
            session.id,
            turn_user_id or actor_user_id,
            commit=False,
        )
    response = {
        "type": applied.action_type,
        "actor_character_id": str(actor.id) if actor else None,
        "narrative": applied.narrative,
        "companion_reactions": applied.companion_reactions,
        "dice_display": applied.dice_display,
        "player_choices": [] if is_takeover else applied.player_choices,
        "needs_check": applied.needs_check,
        "combat_triggered": applied.combat_triggered,
        "combat_ended": applied.combat_ended,
        "combat_end_result": applied.combat_end_result,
        "combat_update": None,
        "visibility": multiplayer_visibility,
        "table_reason": multiplayer_table_reason,
        "table_decision": multiplayer_table_decision,
        "exploration_reaction_prompt": project_exploration_reaction_prompt(
            applied.exploration_reaction_prompt,
            viewer_character_id=actor.id if actor else None,
            viewer_user_id=actor_user_id,
        ),
        "errors": applied.errors,
        "skill_whispers": applied.skill_whispers,
    }
    if applied.feather_fall_expiration_results:
        response['feather_fall_expiration_results'] = applied.feather_fall_expiration_results
    if session.is_multiplayer:
        clear_dm_thinking_state(session, actor_user_id=actor_user_id)
    if before_commit:
        await before_commit(response)
    with timing_stage('state_commit'):
        await commit_revisioned(
            db,
            session,
            session_changed=True,
            combat_changed=bool(applied.combat_triggered or applied.combat_ended),
        )

    if after_commit:
        await after_commit()

    if session.is_multiplayer:
        from services.passive_whisper_service import notify_passive_whisper_recipients
        if (applied.needs_check or {}).get("required"):
            await announce_check(db, session, record)
        await notify_passive_whisper_recipients(session, applied.skill_whispers, actor_user_id=actor_user_id)
        await _broadcast_exploration_result(
            db=db,
            session=session,
            actor_user_id=actor_user_id,
            applied=applied,
            multiplayer_visibility=multiplayer_visibility,
            multiplayer_table_reason=multiplayer_table_reason,
            multiplayer_table_decision=multiplayer_table_decision,
            next_speaker_user_id=next_speaker_user_id,
        )

    from services.exploration_reaction_service import project_exploration_logs
    return project_exploration_logs(response, viewer_user_id=actor_user_id)


def _attach_multiplayer_table_metadata(
    *,
    dm_result: dict,
    multiplayer_visibility: dict,
    multiplayer_table_reason: str,
    multiplayer_table_decision: dict,
) -> None:
    if not (multiplayer_visibility or multiplayer_table_reason or multiplayer_table_decision):
        return

    try:
        result_payload = json.loads(dm_result["result"])
        if not isinstance(result_payload, dict):
            return
        if multiplayer_visibility:
            result_payload["visibility"] = multiplayer_visibility
        if multiplayer_table_reason:
            result_payload["table_reason"] = multiplayer_table_reason
        if multiplayer_table_decision:
            result_payload["table_decision"] = multiplayer_table_decision
        dm_result["result"] = json.dumps(result_payload, ensure_ascii=False)
    except Exception:
        pass


def _build_llm_failure_response(
    error: object,
    *,
    code: str = "llm_unavailable",
    message: str = "AI DM 暂时没有完成回应，当前行动尚未写入剧情。请稍后重试同一个行动。",
) -> dict:
    detail = str(error or "Unknown AI service error")
    return {
        "type": "llm_error",
        "narrative": message,
        "companion_reactions": "",
        "dice_display": [],
        "player_choices": [],
        "needs_check": {"required": False},
        "combat_triggered": False,
        "combat_ended": False,
        "combat_end_result": None,
        "combat_update": None,
        "visibility": {},
        "table_reason": "",
        "table_decision": {},
        "errors": [{"code": code, "detail": detail}],
        "retryable": True,
    }


def _persist_last_turn(
    *,
    session: Session,
    applied,
    actor_user_id: str,
    actor_character_id: str | None,
    is_takeover: bool,
    takeover_by_user_id: Optional[str],
    visible_to_user_ids: list[str] | None,
) -> None:
    game_state = dict(session.game_state or {})
    last_turn = {
        "player_choices": applied.player_choices or [],
        "needs_check": applied.needs_check if (applied.needs_check and applied.needs_check.get("required")) else None,
        "last_actor_user_id": actor_user_id,
        "last_actor_character_id": actor_character_id,
        "action_type": applied.action_type,
        "ts": datetime.utcnow().isoformat(),
    }
    if visible_to_user_ids:
        last_turn["visible_to_user_ids"] = visible_to_user_ids
    if applied.exploration_reaction_prompt:
        last_turn["pending_exploration_reaction_id"] = applied.exploration_reaction_prompt.get("id")
    if is_takeover:
        last_turn["ai_takeover"] = True
        if takeover_by_user_id:
            last_turn["takeover_by"] = takeover_by_user_id
    game_state["last_turn"] = last_turn
    session.game_state = game_state
    flag_modified(session, "game_state")


async def _broadcast_exploration_result(
    *,
    db: AsyncSession,
    session: Session,
    actor_user_id: str,
    applied,
    multiplayer_visibility: dict,
    multiplayer_table_reason: str,
    multiplayer_table_decision: dict,
    next_speaker_user_id: Optional[str] = None,
) -> None:
    from api.game_routes.action_stream import current_action_stream
    from schemas.ws_events import DMResponded, DMSpeakTurn, RoomStateUpdated

    stream = current_action_stream.get()
    try:
        await send_dm_responded_with_visibility(
            session=session,
            visibility=multiplayer_visibility,
            event=DMResponded(
                by_user_id=actor_user_id,
                action_type=applied.action_type,
                narrative=applied.narrative,
                companion_reactions=applied.companion_reactions or "",
                dice_display=applied.dice_display or [],
                combat_triggered=applied.combat_triggered,
                combat_ended=applied.combat_ended,
                visibility=multiplayer_visibility,
                table_reason=multiplayer_table_reason,
                table_decision=multiplayer_table_decision,
                stream_id=stream.id if stream and stream.started else None,
            ),
        )
    except Exception:
        pass

    if applied.exploration_reaction_prompt:
        await _send_exploration_reaction_prompt(
            session=session,
            prompt=applied.exploration_reaction_prompt,
        )

    if next_speaker_user_id:
        try:
            from services.ws_manager import ws_manager
            await ws_manager.broadcast(
                session.id,
                DMSpeakTurn(user_id=next_speaker_user_id, auto=True).with_revisions(
                    session_revision=session.session_revision,
                ),
            )
            from services import room_service
            room_info = await room_service.get_room_info(db, session.id)
            await ws_manager.broadcast(
                session.id,
                RoomStateUpdated(room=room_info).with_revisions(
                    session_revision=session.session_revision,
                ),
            )
        except Exception:
            pass


async def _send_exploration_reaction_prompt(*, session: Session, prompt: dict | None) -> bool:
    if not isinstance(prompt, dict):
        return False
    reactor_user_id = prompt.get("reactor_user_id")
    if not reactor_user_id:
        return False
    try:
        from schemas.ws_events import ExplorationReactionPrompt
        from services.ws_manager import ws_manager

        return await ws_manager.send_to_user(
            session.id,
            str(reactor_user_id),
            ExplorationReactionPrompt(prompt=prompt).with_revisions(
                session_revision=session.session_revision,
            ),
        )
    except Exception:
        return False
