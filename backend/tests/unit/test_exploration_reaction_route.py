import pytest
from sqlalchemy import func, select
from sqlalchemy.orm.attributes import flag_modified

from api.game_routes.exploration_reactions import (
    _broadcast_exploration_reaction_result,
    use_exploration_reaction,
)
from api.ws import _advance_speaker
from models import Character, GameLog, Session, SessionMember, User
from schemas.game_requests import ExplorationReactionRequest
from services import room_service
from services.smoke_scenario_seed import seed_smoke_scenario
from services.state_revision_service import commit_revisioned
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

    next_user = await _advance_speaker(
        db_session,
        session.id,
        sample_user.id,
        commit=False,
    )
    stamp = await commit_revisioned(
        db_session,
        session,
        session_changed=True,
        combat_changed=False,
    )
    await _broadcast_exploration_reaction_result(
        db=db_session,
        session=session,
        actor_user_id=guest.id,
        next_user=next_user,
        session_revision=stamp.session_revision,
        narrative="The falling hero is caught.",
        dice_display=[],
    )

    await db_session.refresh(session)
    response = next(event for event in broadcasts if event["type"] == "dm_responded")
    turn = next(event for event in broadcasts if event["type"] == "dm_speak_turn")
    room_update = next(event for event in broadcasts if event["type"] == "room_state_updated")
    assert session.session_revision == before_revision + 1
    assert turn["user_id"] == guest.id
    assert response["session_revision"] == turn["session_revision"] == room_update["session_revision"]
    assert room_update["session_revision"] == session.session_revision


@pytest.mark.asyncio
async def test_exploration_reaction_commit_failure_rolls_back_state_and_emits_no_events(
    db_session,
    monkeypatch,
):
    seeded = await seed_smoke_scenario(
        db_session,
        slug="exploration reaction rollback",
        variant="feather-fall",
    )
    session = await db_session.get(Session, seeded.session_id)
    reactor = await db_session.get(Character, seeded.companion_ids[0])
    target = await db_session.get(Character, seeded.character_id)
    pending = dict(session.game_state["pending_exploration_reaction"])

    session.is_multiplayer = True
    session.room_code = "246824"
    session.host_user_id = seeded.user_id
    reactor.user_id = seeded.user_id
    reactor.is_player = True
    state = dict(session.game_state or {})
    state["multiplayer"] = {
        "current_speaker_user_id": seeded.user_id,
        "speak_round": 0,
        "online_user_ids": [seeded.user_id],
    }
    session.game_state = state
    flag_modified(session, "game_state")
    db_session.add(SessionMember(
        session_id=session.id,
        user_id=seeded.user_id,
        character_id=reactor.id,
        role="host",
    ))
    await db_session.commit()

    before_revision = session.session_revision
    before_hp = target.hp_current
    before_slots = dict(reactor.spell_slots or {})
    before_logs = await db_session.scalar(
        select(func.count(GameLog.id)).where(GameLog.session_id == session.id)
    )
    broadcasts = []

    async def capture_broadcast(*args, **kwargs):
        broadcasts.append((args, kwargs))
        return 0

    async def fail_commit():
        raise RuntimeError("simulated exploration reaction commit failure")

    monkeypatch.setattr(ws_manager, "broadcast", capture_broadcast)
    with monkeypatch.context() as commit_patch:
        commit_patch.setattr(db_session, "commit", fail_commit)
        with pytest.raises(RuntimeError, match="simulated exploration reaction commit failure"):
            await use_exploration_reaction(
                session.id,
                ExplorationReactionRequest(
                    reaction_type="feather_fall",
                    character_id=reactor.id,
                ),
                db=db_session,
                user_id=seeded.user_id,
            )

    await db_session.refresh(session)
    await db_session.refresh(reactor)
    await db_session.refresh(target)
    after_logs = await db_session.scalar(
        select(func.count(GameLog.id)).where(GameLog.session_id == session.id)
    )
    assert session.session_revision == before_revision
    assert session.game_state["pending_exploration_reaction"] == pending
    assert target.hp_current == before_hp
    assert reactor.spell_slots == before_slots
    assert after_logs == before_logs
    assert broadcasts == []
