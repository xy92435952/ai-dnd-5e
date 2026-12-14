"""Resumable AI exploration: declare, roll, narrate, react under the session lock."""
from datetime import datetime, timedelta
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from api.deps import assert_can_act, assert_session_access, can_user_see_log, char_brief
from models import Character, GameLog, Module, SessionMember
from schemas.game_requests import ExplorationReactionRequest, SkillCheckRequest
from services.adjudication_service import continuation_text, finish_check, require_check
from services.character_control_service import character_operator, reconcile_control_change, reconcile_pending_control, set_character_control
from services.character_roster import CharacterRoster
from services.combat_ai_control_service import user_can_drive_ai_combat
from services.gameplay_domain import controller_for, read_gameplay_state, write_gameplay_state
from services.game_exploration_service import execute_exploration_action
from services.langgraph_client import langgraph_client
from services.rest_service import close_hit_dice_window
from services.state_revision_service import commit_revisioned


async def execute_takeover(*, db, session, user_id, request):
    """Caller holds gameplay_session_lock; every committed intermediate is resumable."""
    from services.room_member_service import OFFLINE_THRESHOLD_SECONDS, get_member, update_heartbeat
    await assert_session_access(session, user_id, db)
    if session.combat_active:
        raise HTTPException(400, "战斗中请按先攻处理 AI 回合")
    if session.is_multiplayer:
        await update_heartbeat(db, session.id, user_id)
    if not await user_can_drive_ai_combat(db, session, user_id):
        raise HTTPException(403, "只有当前 AI 操作者可以触发代演")
    await reconcile_pending_control(db, session)
    state = read_gameplay_state(session)
    receipt = state.adjudication.takeovers.get(request.request_id or "")
    if receipt and (receipt["user_id"] != user_id or (request.character_id and request.character_id != receipt["character_id"])):
        raise HTTPException(409, "代演编号已用于另一位操作者或角色")
    if receipt and receipt["phase"] == "completed":
        if receipt['response'].get('actor_character_id'):
            # A saved narrative may have followed the character to a new
            # controller. Being the AI driver does not grant its private result.
            await assert_can_act(session, user_id, receipt['response']['actor_character_id'], db,
                                 require_current_turn=False, allow_incapacitated=True)
        from services.exploration_reaction_service import project_saved_exploration_response
        return project_saved_exploration_response(session, receipt['response'], viewer_user_id=user_id)
    from services.exploration_activity_service import current_activity, assert_activity_available
    activity = current_activity(session)
    if activity and activity.phase in {'running', 'waiting'}:
        origin = activity.context.get('origin') or {}
        if (origin.get('kind'), origin.get('key')) == ('takeover', request.request_id):
            await assert_can_act(session, user_id, activity.character_id, db, require_current_turn=False, allow_incapacitated=True)
            return receipt['response']
        assert_activity_available(session)
    if state.rests.pending:
        raise HTTPException(409, "请先确认或取消队伍休息")

    active = state.adjudication.checks.get(state.adjudication.active_check_id or "")
    reaction = (session.game_state or {}).get("pending_exploration_reaction")
    speaker_uid = ((session.game_state or {}).get("multiplayer") or {}).get("current_speaker_user_id")
    speaker_member = await get_member(db, session.id, speaker_uid) if speaker_uid else None
    character_id = (receipt or {}).get("character_id") or request.character_id
    if not character_id:
        if not session.is_multiplayer:
            raise HTTPException(400, "请选择要代演的 AI 角色")
        character_id = ((reaction or {}).get("reactor_character_id") or (active.actor_character_id if active else None)
                        or (speaker_member.character_id if speaker_member else None))
    if not character_id:
        raise HTTPException(400, "当前没有可代演的角色")
    party = await CharacterRoster(db, session).party()
    character = next((c for c in party if c.id == character_id), None)
    if not character:
        raise HTTPException(403, "角色不在本队伍中")
    control = controller_for(session, character)
    members = (await db.execute(select(SessionMember).where(SessionMember.session_id == session.id))).scalars().all() if session.is_multiplayer else []
    seat = next((member for member in members if member.character_id == character.id), None)
    turn_user_id = seat.user_id if seat else user_id
    if control.kind == "human":
        if control.user_id == user_id:
            raise HTTPException(400, "请先把角色切换为 AI 托管，或直接声明行动")
        threshold = datetime.utcnow() - timedelta(seconds=OFFLINE_THRESHOLD_SECONDS)
        if not seat or (seat.last_seen_at and seat.last_seen_at >= threshold):
            raise HTTPException(409, "该玩家仍在线，不能替他决定行动")
    if active and active.actor_character_id != character.id:
        raise HTTPException(409, "请先完成当前行动角色的检定")
    if reaction and reaction.get("reactor_character_id") != character.id and (receipt or {}).get("pending_reaction_id") != reaction.get("id"):
        raise HTTPException(409, "请由当前反应角色处理反应")
    if session.is_multiplayer and not active and not reaction and speaker_uid not in {turn_user_id, user_id}:
        raise HTTPException(403, "请等待该角色或操作者的发言时机")
    if control.kind == "human":
        set_character_control(session, character, user_id=None, policy="assist")
        await reconcile_control_change(db, session)
    await reconcile_pending_control(db, session)
    await assert_can_act(session, user_id, character.id, db, require_current_turn=False,
                         allow_incapacitated=bool(reaction))

    request_id = request.request_id or str(uuid4())
    receipt = receipt or {"character_id": character.id, "user_id": user_id, "phase": "pending"}
    state = read_gameplay_state(session)
    state.adjudication.takeovers[request_id] = receipt
    # Never evict unfinished work; completed receipts have a bounded retry window.
    completed = [key for key, value in state.adjudication.takeovers.items() if value["phase"] == "completed"]
    for key in completed[:-31]:
        del state.adjudication.takeovers[key]
    write_gameplay_state(session, state)
    await commit_revisioned(db, session, session_changed=True, combat_changed=False)

    async def remember(response):
        close_hit_dice_window(session)
        pending_reaction = (session.game_state or {}).get("pending_exploration_reaction")
        if pending_reaction:
            # Speaker rotation follows the character's seat, not the driver seat.
            session.game_state = {**session.game_state, "pending_exploration_reaction": {
                **pending_reaction, "trigger_actor_user_id": turn_user_id,
            }}
            flag_modified(session, "game_state")
        current = read_gameplay_state(session)
        item = current.adjudication.takeovers[request_id]
        item["response"] = response
        item["pending_reaction_id"] = pending_reaction.get("id") if pending_reaction else None
        item["phase"] = "pending" if (response.get("needs_check") or {}).get("required") or pending_reaction or response.get('pending_activity') else "completed"
        write_gameplay_state(session, current)

    module = await db.get(Module, session.module_id)
    response = receipt.get("response")
    # At most declaration + check continuation + reaction. A DM cannot force an
    # unbounded loop of checks; execute_exploration_action rejects rerolled checks.
    for _ in range(3):
        current = read_gameplay_state(session)
        active = current.adjudication.checks.get(current.adjudication.active_check_id or "")
        reaction = (session.game_state or {}).get("pending_exploration_reaction")
        if reaction:
            reactor = await db.get(Character, reaction.get("reactor_character_id"))
            if not reactor or controller_for(session, reactor).kind != "ai" or await character_operator(db, session, reactor) != user_id:
                return response or _waiting_response()
            from api.game_routes.exploration_reactions import resolve_exploration_reaction_locked
            from services.feather_fall_service import build_feather_fall_reaction_options
            from services.exploration_reaction_service import has_saved_feather_fall_injury
            target = await db.get(Character, reaction.get("target_character_id"))
            groups = reaction.get('falling_targets', []) if reaction.get('_feather_fall_group') else []
            explicit_source = bool(groups or has_saved_feather_fall_injury(reaction))
            options = build_feather_fall_reaction_options(reactor, {
                **(reaction.get("trap") or {}), "final_damage": (reaction.get("trap_resolution") or {}).get("final_damage", 0),
            }, targets=groups[:5] or ([target] if target else []), session=session,
                component_others=[*party, *((session.game_state or {}).get('enemies') or [])]) if reaction.get('type') == 'feather_fall' else []
            option = next((row for row in options if not row.get('metamagic') and
                (explicit_source or not row.get('feather_fall_source'))), None)
            decision = "feather_fall" if option else "decline"
            if reaction.get('type') == 'indomitable':
                from services.indomitable_service import can_reroll_save
                save = (reaction.get('_concentration_check') or {}).get('roll_result', {}) if reaction.get('save_kind') == 'concentration' else (reaction.get('trap_resolution') or {}).get('save', {})
                decision = 'indomitable' if can_reroll_save(reactor, save) else 'decline'
            selection = {}
            if decision == 'feather_fall':
                if groups:
                    selection['target_ids'] = option['target_ids']
                if option.get('feather_fall_source'):
                    selection['feather_fall_source'] = option['feather_fall_source']
                    if 'spell_slot_level' in option:
                        selection['spell_slot_level'] = option['spell_slot_level']
            return await resolve_exploration_reaction_locked(session.id, ExplorationReactionRequest(
                prompt_id=reaction["id"], character_id=reactor.id, reaction_type=decision, **selection,
            ), db, user_id, before_commit=remember)
        continuation_id = None
        if active:
            if active.actor_character_id != character.id:
                return response or _waiting_response()
            from api.game_routes.checks import resolve_skill_check_locked
            await resolve_skill_check_locked(SkillCheckRequest(session_id=session.id, character_id=character.id,
                                                               check_id=active.id), db, user_id)
            active = require_check(session, active.id, user_id=user_id)
            action_text = continuation_text(active)
            continuation_id = active.id
        else:
            if response:
                return response
            action_text = current.adjudication.takeovers[request_id].get("action_text")
            if not action_text:
                rows = await db.execute(select(GameLog).where(GameLog.session_id == session.id)
                                         .order_by(GameLog.created_at.desc()).limit(20))
                recent = [log.content for log in reversed(list(rows.scalars().all()))
                          if can_user_see_log(log, turn_user_id)
                          and (log.role != 'whisper' or can_user_see_log(log, None))]
                action_text = await langgraph_client.generate_takeover_action(
                    character=char_brief(character), scene=session.current_scene or "", recent_logs=recent,
                )
                current.adjudication.takeovers[request_id]["action_text"] = action_text
                write_gameplay_state(session, current)
                db.add(GameLog(session_id=session.id, role="player", log_type="narrative",
                               content=f"[AI 代演] {character.name}：{action_text}"))
                await commit_revisioned(db, session, session_changed=True, combat_changed=False)

        async def complete_step(result):
            if continuation_id and not result.get('pending_activity'):
                finish_check(session, continuation_id, result)
            await remember(result)

        if session.is_multiplayer:
            from services.dm_thinking_service import start_dm_thinking
            from api.game_routes.action_runtime import broadcast_dm_thinking
            preview = "继续行动" if continuation_id else action_text
            thinking = await start_dm_thinking(db, session, actor_user_id=user_id, action_text=preview)
            await broadcast_dm_thinking(session.id, user_id, preview, dm_thinking=thinking,
                                        party_groups=((session.game_state or {}).get("multiplayer") or {}).get("party_groups") or [])
        response = await execute_exploration_action(
            db=db, session=session, module=module, characters=party, actor=character, actor_user_id=user_id,
            turn_user_id=turn_user_id, action_text=action_text, action_source="system_action" if continuation_id else "ai_takeover",
            is_takeover=True, takeover_by_user_id=user_id, continuation_check_id=continuation_id, before_commit=complete_step,
            activity_origin={'kind': 'takeover', 'key': request_id, 'user_id': user_id, 'check_id': continuation_id},
        )
        if response.get("retryable") or response.get("combat_triggered") or response.get('pending_activity'):
            return response
        if read_gameplay_state(session).adjudication.takeovers[request_id]["phase"] == "completed":
            return response
    return response or _waiting_response()


def _waiting_response():
    return {"type": "waiting_for_reaction", "narrative": "正在等待反应角色决定。", "needs_check": {"required": False}}
