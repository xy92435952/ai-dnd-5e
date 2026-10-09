from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import (
    assert_can_act,
    assert_session_access,
    char_brief,
    get_session_or_404,
    get_user_id,
)
from database import get_db
from models import Character, GameLog
from schemas.game_requests import ExplorationReactionRequest
from schemas.game_responses import PlayerActionResponse
from services.exploration_reaction_service import (
    pending_exploration_reaction,
    resolve_pending_exploration_reaction,
    user_can_answer_exploration_reaction,
)
from services.state_applicator import StateApplicator
from services.state_revision_service import commit_revisioned
from services.character_control_service import reconcile_pending_control
from services.gameplay_lock import serialized_gameplay_mutation
from services.gameplay_domain import read_gameplay_state, write_gameplay_state


router = APIRouter(prefix="/game", tags=["game"])


@router.post(
    "/sessions/{session_id}/exploration-reaction",
    response_model=PlayerActionResponse,
)
@serialized_gameplay_mutation
async def use_exploration_reaction(
    session_id: str,
    req: ExplorationReactionRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    return await resolve_exploration_reaction_locked(session_id, req, db, user_id)


async def resolve_exploration_reaction_locked(session_id, req, db, user_id, *, before_commit=None):
    session = await get_session_or_404(session_id, db)
    member = await assert_session_access(session, user_id, db)
    cached = read_gameplay_state(session).adjudication.reactions.get(req.prompt_id or "")
    if cached:
        reactor = await db.get(Character, cached["character_id"])
        if not reactor:
            raise HTTPException(404, "反应角色不存在")
        await assert_can_act(session, user_id, reactor.id, db, require_current_turn=False, allow_incapacitated=True)
        if cached["reaction_type"] != req.reaction_type or (req.character_id and req.character_id != reactor.id):
            raise HTTPException(409, "同一反应不能重复更改决定")
        return cached["response"]
    await reconcile_pending_control(db, session)
    pending = pending_exploration_reaction(session)
    if not pending:
        raise HTTPException(409, "No pending exploration reaction")
    if req.prompt_id and req.prompt_id != pending.get("id"):
        raise HTTPException(409, "反应提示已改变，请刷新后决定")

    controlled_character_id = (
        member.character_id
        if member and member.character_id
        else session.player_character_id
    )
    if not user_can_answer_exploration_reaction(
        pending,
        user_id=user_id,
        character_id=controlled_character_id,
        session=session,
    ):
        raise HTTPException(403, "Only the prompted character can answer this reaction")

    reactor_id = str(pending.get("reactor_character_id") or "")
    if req.character_id and str(req.character_id) != reactor_id:
        raise HTTPException(400, "Reaction character does not match the pending prompt")

    reactor = await db.get(Character, reactor_id)
    target = await db.get(Character, str(pending.get("target_character_id") or ""))
    if not reactor or not target:
        raise HTTPException(404, "Pending reaction character no longer exists")

    await assert_can_act(
        session,
        user_id,
        reactor.id,
        db,
        require_current_turn=False,
        allow_incapacitated=req.reaction_type == "decline",
    )

    accept = req.reaction_type == "feather_fall"
    try:
        result = resolve_pending_exploration_reaction(
            session=session,
            reactor=reactor,
            target=target,
            accept=accept,
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc

    applicator = StateApplicator(db)
    dice_display = applicator._trap_dice_display(result)
    applicator._record_trap_trigger_state(session, result)

    narrative = _reaction_narrative(
        result,
        reactor_name=reactor.name,
        target_name=target.name,
        accepted=accept,
    )
    db.add(GameLog(
        session_id=session.id,
        role="system",
        content=narrative,
        log_type="narrative",
        dice_result=dice_display or None,
    ))

    next_user = None
    if session.is_multiplayer:
        from api.ws import _advance_speaker

        next_user = await _advance_speaker(
            db,
            session.id,
            str(pending.get("trigger_actor_user_id") or user_id),
            commit=False,
        )

    reaction_effect = result.get("feather_fall") or result.get("reaction_declined")
    response = {
        "type": "exploration_reaction",
        "action": "reaction" if accept else "reaction_declined",
        "reaction_type": "feather_fall",
        "narrative": narrative,
        "companion_reactions": "",
        "dice_display": dice_display,
        "player_choices": [],
        "needs_check": {"required": False},
        "combat_triggered": False,
        "combat_ended": False,
        "combat_end_result": None,
        "combat_update": None,
        "reaction_effect": reaction_effect,
        "target_state": result.get("target_state"),
        "caster_state": char_brief(reactor),
        "exploration_reaction_prompt": None,
        "errors": [],
    }
    state = read_gameplay_state(session)
    state.adjudication.reactions[pending["id"]] = {
        "character_id": reactor_id, "reaction_type": req.reaction_type, "response": response,
    }
    for takeover in state.adjudication.takeovers.values():
        if takeover.get("pending_reaction_id") == pending["id"]:
            takeover.update(phase="completed", response=response, pending_reaction_id=None)
    for key in list(state.adjudication.reactions)[:-32]:
        del state.adjudication.reactions[key]
    write_gameplay_state(session, state)
    if before_commit:
        await before_commit(response)

    revision = await commit_revisioned(
        db,
        session,
        session_changed=True,
        combat_changed=False,
    )

    if session.is_multiplayer:
        await _broadcast_exploration_reaction_result(
            db=db,
            session=session,
            actor_user_id=user_id,
            next_user=next_user,
            session_revision=revision.session_revision,
            narrative=narrative,
            dice_display=dice_display,
        )

    return response


def _reaction_narrative(
    result: dict,
    *,
    reactor_name: str,
    target_name: str,
    accepted: bool,
) -> str:
    trap_name = result.get("name") or result.get("trap_id") or "the trap"
    if accepted:
        prevented = (result.get("feather_fall") or {}).get("damage_prevented", 0)
        return (
            f"{reactor_name} casts Feather Fall as {target_name} drops through "
            f"{trap_name}, preventing {prevented} fall damage."
        )
    damage = int(result.get("final_damage") or 0)
    return (
        f"{reactor_name} lets the Feather Fall window pass; "
        f"{trap_name} deals {damage} damage to {target_name}."
    )


async def _broadcast_exploration_reaction_result(
    *,
    db: AsyncSession,
    session,
    actor_user_id: str,
    next_user: str | None,
    session_revision: int,
    narrative: str,
    dice_display: list,
) -> None:
    from schemas.ws_events import DMResponded, DMSpeakTurn, RoomStateUpdated
    from services import room_service
    from services.ws_manager import ws_manager

    try:
        await ws_manager.broadcast(
            session.id,
            DMResponded(
                by_user_id=actor_user_id,
                action_type="exploration_reaction",
                narrative=narrative,
                companion_reactions="",
                dice_display=dice_display or [],
                combat_triggered=False,
                combat_ended=False,
            ).with_revisions(session_revision=session_revision),
        )
    except Exception:
        pass

    if not next_user:
        return
    try:
        room_info = await room_service.get_room_info(db, session.id)
        await ws_manager.broadcast(
            session.id,
            DMSpeakTurn(user_id=next_user, auto=True).with_revisions(
                session_revision=session_revision,
            ),
        )
        await ws_manager.broadcast(session.id, RoomStateUpdated(room=room_info))
    except Exception:
        pass
