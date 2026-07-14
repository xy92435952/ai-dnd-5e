import pytest
from sqlalchemy.orm.attributes import flag_modified

from api.game_routes.exploration_reactions import _broadcast_exploration_reaction_result
from models import Session, User
from services import room_service
from services.ws_manager import ws_manager


@pytest.mark.asyncio
async def test_exploration_reaction_speak_turn_uses_committed_room_revision(
    db_session,
    sample_module,
    sample_user,
    monkeypatch,
):
    session = await room_service.create_room(
        db_session,
        user_id=sample_user.id,
        module_id=sample_module.id,
        save_name="Exploration reaction revision room",
        max_players=4,
    )
    guest = User(username="exploration_reaction_revision_guest", password_hash="x")
    db_session.add(guest)
    await db_session.flush()
    await room_service.join_room(db_session, guest.id, session.room_code)

    state = dict(session.game_state or {})
    multiplayer = dict(state.get("multiplayer") or {})
    multiplayer["current_speaker_user_id"] = sample_user.id
    state["multiplayer"] = multiplayer
    session.game_state = state
    flag_modified(session, "game_state")
    await db_session.commit()
    await db_session.refresh(session)
    before_revision = session.session_revision

    broadcasts = []

    async def capture_broadcast(_session_id, event, **_kwargs):
        broadcasts.append(event.model_dump(mode="json"))
        return 0

    monkeypatch.setattr(ws_manager, "broadcast", capture_broadcast)

    await _broadcast_exploration_reaction_result(
        db=db_session,
        session=session,
        actor_user_id=guest.id,
        trigger_actor_user_id=sample_user.id,
        narrative="The falling hero is caught.",
        dice_display=[],
    )

    await db_session.refresh(session)
    turn = next(event for event in broadcasts if event["type"] == "dm_speak_turn")
    room_update = next(event for event in broadcasts if event["type"] == "room_state_updated")
    assert session.session_revision == before_revision + 1
    assert turn["user_id"] == guest.id
    assert turn["session_revision"] == room_update["session_revision"]
    assert room_update["session_revision"] == session.session_revision
