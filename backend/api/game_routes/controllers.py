from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import assert_session_access, broadcast_to_session, get_session_or_404, get_user_id
from database import get_db
from models import GameLog
from schemas.game_requests import CharacterControlRequest
from schemas.ws_events import GameplayUpdated
from services.character_control_service import reconcile_control_change, set_character_control
from services.character_roster import CharacterRoster
from services.gameplay_domain import controller_for, read_gameplay_state
from services.gameplay_lock import serialized_gameplay_mutation
from services.state_revision_service import commit_revisioned

router = APIRouter(prefix="/game", tags=["game"])


@router.post("/sessions/{session_id}/characters/{character_id}/controller")
@serialized_gameplay_mutation
async def change_controller(session_id: str, character_id: str, request: CharacterControlRequest,
                            db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    session = await get_session_or_404(session_id, db)
    member = await assert_session_access(session, user_id, db)
    party = await CharacterRoster(db, session).party()
    character = next((c for c in party if c.id == character_id), None)
    if not character:
        raise HTTPException(404, "角色不在本队伍中")
    if session.is_multiplayer and (not member or member.character_id != character_id):
        raise HTTPException(403, "只能切换自己认领角色的托管方式；接手其他角色请先在房间认领")
    previous = controller_for(session, character)
    requested_user = user_id if request.kind == "human" else None
    requested_policy = "manual" if request.kind == "human" else request.policy
    control_changed = (previous.kind, previous.user_id, previous.policy) != (request.kind, requested_user, requested_policy)
    adjudication = read_gameplay_state(session).adjudication
    waiting_ai_cast = request.kind == 'ai' and (
        any(row.counter_window and row.counter_window.reactor_id == str(character_id)
            for row in adjudication.long_castings.values())
        or any(window.mode == 'exploration' and window.reactor_id == str(character_id) and not window.outcome
            for window in adjudication.instant_counter_windows.values()))
    if control_changed or waiting_ai_cast:
        if control_changed:
            set_character_control(session, character, user_id=requested_user, policy=requested_policy)
        combat_changed = await reconcile_control_change(db, session)
        if control_changed:
            db.add(GameLog(session_id=session.id, role="system", log_type="system",
                           content=f"{character.name} 已切换为{'真人控制' if request.kind == 'human' else 'AI 托管'}。"))
        await commit_revisioned(db, session, session_changed=True, combat_changed=combat_changed)
        await broadcast_to_session(session, GameplayUpdated(reason="controller").with_revisions(
            session_revision=session.session_revision,
            combat_revision=session.combat_revision if combat_changed else None,
        ))
    return {"character_id": character_id, "controller": controller_for(session, character).model_dump(mode="json"),
            "session_revision": session.session_revision, "combat_revision": session.combat_revision}
