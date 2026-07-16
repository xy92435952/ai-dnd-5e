import asyncio
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.orm.exc import StaleDataError

from database import Base
from models import Character, GameLog, Module, Session, SessionMember, User
from services import room_service
from services import room_member_service
from services import ws_cleanup_service
from services.ws_cleanup_service import (
    cleanup_abandoned_waiting_rooms,
    cleanup_stale_ws_connections,
)
from services.ws_manager import ws_manager


@pytest.fixture(autouse=True)
def _clear_ws_manager():
    ws_manager.rooms.clear()
    ws_manager.user_ws.clear()
    ws_manager.ws_meta.clear()
    yield
    ws_manager.rooms.clear()
    ws_manager.user_ws.clear()
    ws_manager.ws_meta.clear()


class FakeWebSocket:
    def __init__(self):
        self.closed = []
        self.sent = []

    async def send_json(self, event):
        self.sent.append(event)

    async def close(self, code=1000, reason=None):
        self.closed.append({"code": code, "reason": reason})


class FakePresenceDb:
    def __init__(self):
        self.rolled_back = False

    async def get(self, *_args):
        return None

    async def commit(self):
        raise StaleDataError("member already removed")

    async def rollback(self):
        self.rolled_back = True


class FakeAutoflushPresenceDb(FakePresenceDb):
    async def get(self, *_args):
        raise StaleDataError("member already removed during autoflush")


class FakePresenceMember:
    def __init__(self):
        self.last_seen_at = datetime.utcnow()


async def _create_abandoned_room(db, module_id, user_id, name):
    session = await room_service.create_room(
        db,
        user_id=user_id,
        module_id=module_id,
        save_name=name,
        max_players=4,
    )
    member = (await room_service._list_members_raw(db, session.id))[0]
    member.last_seen_at = datetime.utcnow() - timedelta(seconds=300)
    state = dict(session.game_state or {})
    multiplayer = dict(state.get("multiplayer") or {})
    multiplayer["last_offline_at_by_user_id"] = {
        user_id: (datetime.utcnow() - timedelta(seconds=300)).isoformat() + "Z",
    }
    state["multiplayer"] = multiplayer
    session.game_state = state
    flag_modified(session, "game_state")
    await db.commit()
    await db.refresh(session)
    return session


@pytest.mark.asyncio
async def test_cleanup_abandoned_waiting_room_dissolves_stale_empty_lobby(
    db_session,
    sample_module,
    sample_user,
    monkeypatch,
):
    session = await room_service.create_room(
        db_session,
        user_id=sample_user.id,
        module_id=sample_module.id,
        save_name="Abandoned waiting room",
        max_players=4,
    )
    guest = User(username="abandoned_guest", password_hash="x", display_name="Guest")
    db_session.add(guest)
    await db_session.flush()
    guest_member = SessionMember(session_id=session.id, user_id=guest.id, role="player")
    db_session.add(guest_member)
    await db_session.flush()

    character = Character(
        session_id=session.id,
        user_id=guest.id,
        is_player=True,
        name="Claimed Guest",
        race="Human",
        char_class="Fighter",
        level=1,
        ability_scores={"str": 14, "dex": 12, "con": 13, "int": 10, "wis": 10, "cha": 10},
        hp_current=10,
    )
    db_session.add(character)
    await db_session.flush()
    guest_member.character_id = character.id

    state = dict(session.game_state or {})
    multiplayer = dict(state.get("multiplayer") or {})
    multiplayer.update({
        "online_user_ids": [sample_user.id, guest.id],
        "start_ready_user_ids": [guest.id],
        "current_speaker_user_id": guest.id,
        "pending_actions": [{"user_id": guest.id, "text": "Wait here."}],
        "pending_actions_by_group": {
            "main": [{"user_id": guest.id, "text": "Search the lobby."}],
        },
        "group_readiness": {"main": {sample_user.id: "ready", guest.id: "waiting"}},
        "last_offline_at_by_user_id": {
            sample_user.id: (datetime.utcnow() - timedelta(seconds=300)).isoformat() + "Z",
            guest.id: (datetime.utcnow() - timedelta(seconds=300)).isoformat() + "Z",
        },
        "room_votes": [{"id": "kick:guest", "type": "kick"}],
        "dm_thinking": {"active": True, "by_user_id": guest.id},
    })
    state["multiplayer"] = multiplayer
    session.game_state = state

    stale_seen_at = datetime.utcnow() - timedelta(seconds=300)
    for member in await room_service._list_members_raw(db_session, session.id):
        member.last_seen_at = stale_seen_at
    await db_session.commit()

    await db_session.refresh(session)
    session_id = session.id
    before_revision = session.session_revision
    lock_held = False
    broadcast_events = []
    disconnected_rooms = []
    original_lock = ws_manager.presence_lock(session_id)
    original_online_users = ws_manager.online_users

    class TrackedPresenceLock:
        async def __aenter__(self):
            nonlocal lock_held
            await original_lock.acquire()
            lock_held = True
            return self

        async def __aexit__(self, _exc_type, _exc, _tb):
            nonlocal lock_held
            lock_held = False
            original_lock.release()

    def tracked_presence_lock(candidate_session_id):
        assert candidate_session_id == session_id
        return TrackedPresenceLock()

    async def checked_online_users(candidate_session_id):
        assert lock_held is True
        return await original_online_users(candidate_session_id)

    async def capture_broadcast(candidate_session_id, event, **_kwargs):
        assert lock_held is True
        broadcast_events.append((candidate_session_id, event.model_dump(mode="json")))
        return 0

    async def capture_disconnect(candidate_session_id, **_kwargs):
        assert lock_held is True
        disconnected_rooms.append(candidate_session_id)
        return 0

    monkeypatch.setattr(ws_manager, "presence_lock", tracked_presence_lock)
    monkeypatch.setattr(ws_manager, "online_users", checked_online_users)
    monkeypatch.setattr(ws_manager, "broadcast", capture_broadcast)
    monkeypatch.setattr(ws_manager, "disconnect_room", capture_disconnect)

    dissolved = await cleanup_abandoned_waiting_rooms(
        db_session,
        abandoned_after_seconds=120,
    )

    assert dissolved == [session.id]
    await db_session.refresh(session)
    await db_session.refresh(character)
    assert session.room_code is None
    assert session.host_user_id is None
    assert character.user_id is None
    assert character.is_player is False

    members = (
        await db_session.execute(
            select(SessionMember).where(SessionMember.session_id == session.id)
        )
    ).scalars().all()
    assert members == []

    mp = (session.game_state or {})["multiplayer"]
    assert mp["online_user_ids"] == []
    assert mp["start_ready_user_ids"] == []
    assert mp["current_speaker_user_id"] is None
    assert mp["pending_actions"] == []
    assert mp["pending_actions_by_group"] == {"main": []}
    assert mp["group_readiness"] == {"main": {}}
    assert mp["party_groups"][0]["member_user_ids"] == []
    assert "last_offline_at_by_user_id" not in mp
    assert "room_votes" not in mp
    assert "dm_thinking" not in mp

    audit = (
        await db_session.execute(
            select(GameLog).where(GameLog.session_id == session.id)
        )
    ).scalars().one()
    payload = audit.table_decision["audit"]
    assert payload["event_type"] == "room_dissolved"
    assert payload["actor_user_id"] == "system"
    assert payload["details"] == {
        "reason": "abandoned_room_cleanup",
        "member_count": 2,
    }
    assert session.session_revision == before_revision + 1
    assert session.combat_revision == 0
    assert disconnected_rooms == [session.id]
    assert len(broadcast_events) == 1
    event_session_id, event = broadcast_events[0]
    assert event_session_id == session.id
    assert event["type"] == "room_dissolved"
    assert event["by_user_id"] == "system"
    assert event["session_revision"] == session.session_revision
    assert event["combat_revision"] is None


@pytest.mark.asyncio
async def test_cleanup_abandoned_waiting_room_skips_started_campaign(
    db_session,
    sample_module,
    sample_user,
):
    session = await room_service.create_room(
        db_session,
        user_id=sample_user.id,
        module_id=sample_module.id,
        save_name="Started room",
        max_players=4,
    )
    session.current_scene = "The adventure is already underway."
    session.game_state["multiplayer"]["last_offline_at_by_user_id"] = {
        sample_user.id: (datetime.utcnow() - timedelta(seconds=300)).isoformat() + "Z",
    }
    member = (await room_service._list_members_raw(db_session, session.id))[0]
    member.last_seen_at = datetime.utcnow() - timedelta(seconds=300)
    await db_session.commit()

    dissolved = await cleanup_abandoned_waiting_rooms(
        db_session,
        abandoned_after_seconds=120,
    )

    assert dissolved == []
    await db_session.refresh(session)
    assert session.room_code is not None
    assert session.host_user_id == sample_user.id
    assert len(await room_service._list_members_raw(db_session, session.id)) == 1


@pytest.mark.asyncio
async def test_cleanup_abandoned_waiting_room_skips_active_websocket(
    db_session,
    sample_module,
    sample_user,
):
    session = await room_service.create_room(
        db_session,
        user_id=sample_user.id,
        module_id=sample_module.id,
        save_name="Active WS room",
        max_players=4,
    )
    session.game_state["multiplayer"]["last_offline_at_by_user_id"] = {
        sample_user.id: (datetime.utcnow() - timedelta(seconds=300)).isoformat() + "Z",
    }
    member = (await room_service._list_members_raw(db_session, session.id))[0]
    member.last_seen_at = datetime.utcnow() - timedelta(seconds=300)
    await db_session.commit()

    ws = FakeWebSocket()
    await ws_manager.connect(session.id, sample_user.id, ws)

    dissolved = await cleanup_abandoned_waiting_rooms(
        db_session,
        abandoned_after_seconds=120,
    )

    assert dissolved == []
    assert ws.closed == []
    await db_session.refresh(session)
    assert session.room_code is not None
    assert session.host_user_id == sample_user.id
    assert await ws_manager.online_users(session.id) == [sample_user.id]


@pytest.mark.asyncio
async def test_join_room_cannot_cross_abandoned_cleanup_final_recheck(
    tmp_path,
    monkeypatch,
):
    database_path = tmp_path / "join_cleanup_race.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{database_path.as_posix()}",
        echo=False,
    )
    SessionFactory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    async with SessionFactory() as setup_db:
        host = User(username="join_race_host", password_hash="x")
        guest = User(username="join_race_guest", password_hash="x")
        module = Module(
            name="Join race module",
            file_path="",
            file_type="md",
            parsed_content={"scenes": []},
            parse_status="done",
        )
        setup_db.add_all([host, guest, module])
        await setup_db.commit()
        room = await _create_abandoned_room(
            setup_db,
            module.id,
            host.id,
            "Join cleanup transaction race",
        )
        session_id = room.id
        room_code = room.room_code
        guest_id = guest.id

    cleanup_rechecked = asyncio.Event()
    allow_cleanup = asyncio.Event()
    join_requested_lock = asyncio.Event()
    original_list_room_members = ws_cleanup_service._list_room_members
    original_presence_lock = ws_manager.presence_lock

    async def pause_after_member_reload(db, candidate_session_id):
        members = await original_list_room_members(db, candidate_session_id)
        cleanup_rechecked.set()
        await allow_cleanup.wait()
        return members

    def track_presence_lock(candidate_session_id):
        current_task = asyncio.current_task()
        if current_task is not None and current_task.get_name() == "join-room-race":
            join_requested_lock.set()
        return original_presence_lock(candidate_session_id)

    monkeypatch.setattr(
        ws_cleanup_service,
        "_list_room_members",
        pause_after_member_reload,
    )
    monkeypatch.setattr(ws_manager, "presence_lock", track_presence_lock)

    cleanup_task = None
    join_task = None
    try:
        async with SessionFactory() as cleanup_db, SessionFactory() as join_db:
            cleanup_task = asyncio.create_task(
                cleanup_abandoned_waiting_rooms(
                    cleanup_db,
                    abandoned_after_seconds=120,
                ),
                name="abandoned-cleanup-race",
            )
            await asyncio.wait_for(cleanup_rechecked.wait(), timeout=1)
            join_task = asyncio.create_task(
                room_service.join_room(join_db, guest_id, room_code),
                name="join-room-race",
            )
            await asyncio.wait_for(join_requested_lock.wait(), timeout=1)
            assert join_task.done() is False

            allow_cleanup.set()
            assert await cleanup_task == [session_id]
            with pytest.raises(HTTPException) as exc_info:
                await join_task
            assert exc_info.value.status_code == 404

        async with SessionFactory() as verify_db:
            dissolved = await verify_db.get(Session, session_id)
            members = await room_member_service.list_members_raw(verify_db, session_id)
            assert dissolved.room_code is None
            assert members == []
    finally:
        allow_cleanup.set()
        pending = [
            task
            for task in (cleanup_task, join_task)
            if task is not None and not task.done()
        ]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        await engine.dispose()


@pytest.mark.asyncio
async def test_start_game_waits_for_room_presence_lock(
    db_session,
    sample_module,
    sample_user,
    sample_character,
    monkeypatch,
):
    session = await room_service.create_room(
        db_session,
        user_id=sample_user.id,
        module_id=sample_module.id,
        save_name="Start versus abandoned cleanup",
        max_players=4,
    )
    await room_service.claim_character(
        db_session,
        sample_user.id,
        session.id,
        sample_character.id,
    )
    await room_service.set_start_ready(
        db_session,
        sample_user.id,
        session.id,
        True,
    )
    lock_requested = asyncio.Event()
    allow_start = asyncio.Event()

    class GatePresenceLock:
        async def __aenter__(self):
            lock_requested.set()
            await allow_start.wait()
            return self

        async def __aexit__(self, _exc_type, _exc, _tb):
            return None

    def gate_presence_lock(candidate_session_id):
        assert candidate_session_id == session.id
        return GatePresenceLock()

    monkeypatch.setattr(ws_manager, "presence_lock", gate_presence_lock)
    start_task = asyncio.create_task(
        room_service.start_game(db_session, sample_user.id, session.id)
    )
    try:
        await asyncio.wait_for(lock_requested.wait(), timeout=0.25)
        assert start_task.done() is False
    finally:
        allow_start.set()

    started = await start_task
    assert started.id == session.id
    assert started.current_scene


@pytest.mark.asyncio
async def test_abandoned_cleanup_commit_failure_isolated_to_one_room(
    db_session,
    sample_module,
    sample_user,
    monkeypatch,
):
    first = await _create_abandoned_room(
        db_session, sample_module.id, sample_user.id, "Failed abandoned cleanup"
    )
    second = await _create_abandoned_room(
        db_session, sample_module.id, sample_user.id, "Successful abandoned cleanup"
    )
    first_id = first.id
    second_id = second.id
    before = {
        first_id: first.session_revision,
        second_id: second.session_revision,
    }
    original_commit_revisioned = ws_cleanup_service.commit_revisioned

    async def fail_first_room(db, session, **kwargs):
        if session.id == first_id:
            raise RuntimeError("injected abandoned cleanup commit failure")
        return await original_commit_revisioned(db, session, **kwargs)

    monkeypatch.setattr(
        ws_cleanup_service,
        "commit_revisioned",
        fail_first_room,
    )

    dissolved = await cleanup_abandoned_waiting_rooms(
        db_session,
        abandoned_after_seconds=120,
    )

    await db_session.refresh(first)
    await db_session.refresh(second)
    assert dissolved == [second_id]
    assert first.room_code is not None
    assert first.session_revision == before[first_id]
    assert second.room_code is None
    assert second.session_revision == before[second_id] + 1


@pytest.mark.asyncio
async def test_abandoned_cleanup_broadcast_failure_keeps_commit_and_disconnects(
    db_session,
    sample_module,
    sample_user,
    monkeypatch,
):
    session = await _create_abandoned_room(
        db_session, sample_module.id, sample_user.id, "Post-commit abandoned cleanup"
    )
    before_revision = session.session_revision
    disconnects = []

    async def fail_broadcast(*_args, **_kwargs):
        raise RuntimeError("injected abandoned cleanup broadcast failure")

    async def capture_disconnect(session_id, **_kwargs):
        disconnects.append(session_id)
        return 0

    monkeypatch.setattr(ws_manager, "broadcast", fail_broadcast)
    monkeypatch.setattr(ws_manager, "disconnect_room", capture_disconnect)

    dissolved = await cleanup_abandoned_waiting_rooms(
        db_session,
        abandoned_after_seconds=120,
    )

    await db_session.refresh(session)
    assert dissolved == [session.id]
    assert session.room_code is None
    assert session.session_revision == before_revision + 1
    assert disconnects == [session.id]


@pytest.mark.asyncio
async def test_online_presence_ignores_preserved_offline_marker_and_next_disconnect_overwrites(
    db_session,
    sample_module,
    sample_user,
):
    session = await room_service.create_room(
        db_session,
        user_id=sample_user.id,
        module_id=sample_module.id,
        save_name="Reconnect grace room",
        max_players=4,
    )

    await room_service.mark_offline(db_session, session.id, sample_user.id)

    dissolved = await cleanup_abandoned_waiting_rooms(
        db_session,
        abandoned_after_seconds=120,
    )

    assert dissolved == []
    await db_session.refresh(session)
    assert session.room_code is not None
    state = dict(session.game_state or {})
    multiplayer = dict(state.get("multiplayer") or {})
    offline_at = dict(multiplayer.get("last_offline_at_by_user_id") or {})
    offline_at[sample_user.id] = (
        datetime.utcnow() - timedelta(seconds=300)
    ).isoformat() + "Z"
    multiplayer["last_offline_at_by_user_id"] = offline_at
    state["multiplayer"] = multiplayer
    session.game_state = state
    flag_modified(session, "game_state")
    await db_session.commit()
    first_offline_at = session.game_state["multiplayer"]["last_offline_at_by_user_id"][sample_user.id]

    await room_service.update_heartbeat(db_session, session.id, sample_user.id)
    await db_session.refresh(session)
    assert session.game_state["multiplayer"]["last_offline_at_by_user_id"][sample_user.id] == first_offline_at

    dissolved = await cleanup_abandoned_waiting_rooms(
        db_session,
        abandoned_after_seconds=120,
    )
    assert dissolved == []

    await room_service.mark_offline(db_session, session.id, sample_user.id)
    await db_session.refresh(session)
    next_offline_at = session.game_state["multiplayer"]["last_offline_at_by_user_id"][sample_user.id]
    assert next_offline_at != first_offline_at


@pytest.mark.asyncio
async def test_reconnecting_heartbeat_does_not_overwrite_concurrent_game_state(
    engine,
    db_session,
    sample_module,
    sample_user,
    monkeypatch,
):
    session = await room_service.create_room(
        db_session,
        user_id=sample_user.id,
        module_id=sample_module.id,
        save_name="Heartbeat JSON isolation room",
        max_players=4,
    )
    await room_service.mark_offline(db_session, session.id, sample_user.id)
    await db_session.refresh(session)
    assert session.game_state["multiplayer"]["last_offline_at_by_user_id"][sample_user.id]

    heartbeat_loaded = asyncio.Event()
    allow_heartbeat_commit = asyncio.Event()
    original_commit_revisioned = room_member_service.commit_revisioned

    async def gated_commit_revisioned(db, loaded_session, **kwargs):
        heartbeat_loaded.set()
        await allow_heartbeat_commit.wait()
        return await original_commit_revisioned(db, loaded_session, **kwargs)

    monkeypatch.setattr(
        room_member_service,
        "commit_revisioned",
        gated_commit_revisioned,
    )
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def reconnect():
        async with session_factory() as heartbeat_db:
            return await room_service.update_heartbeat(
                heartbeat_db,
                session.id,
                sample_user.id,
            )

    heartbeat_task = asyncio.create_task(reconnect())
    await asyncio.wait_for(heartbeat_loaded.wait(), timeout=1)

    async with session_factory() as action_db:
        action_session = await action_db.get(Session, session.id)
        action_state = dict(action_session.game_state or {})
        action_state["enemy_knowledge"] = {
            "private-stalker": {"revealed_stats": ["actions"]},
        }
        action_session.game_state = action_state
        flag_modified(action_session, "game_state")
        await action_db.commit()

    allow_heartbeat_commit.set()
    await asyncio.wait_for(heartbeat_task, timeout=1)

    async with session_factory() as verify_db:
        persisted = await verify_db.get(Session, session.id)
        assert persisted.game_state["enemy_knowledge"] == {
            "private-stalker": {"revealed_stats": ["actions"]},
        }


@pytest.mark.asyncio
async def test_presence_transitions_advance_once_but_online_heartbeat_does_not(
    db_session,
    sample_module,
    sample_user,
):
    session = await room_service.create_room(
        db_session,
        user_id=sample_user.id,
        module_id=sample_module.id,
        save_name="Presence revision room",
        max_players=4,
    )
    initial_revision = session.session_revision

    offline_stamp = await room_service.mark_offline(
        db_session,
        session.id,
        sample_user.id,
    )
    await db_session.refresh(session)
    assert offline_stamp.session_revision == session.session_revision == initial_revision + 1

    repeated_offline_stamp = await room_service.mark_offline(
        db_session,
        session.id,
        sample_user.id,
    )
    await db_session.refresh(session)
    assert repeated_offline_stamp.session_revision == session.session_revision == initial_revision + 1

    online_stamp = await room_service.update_heartbeat(
        db_session,
        session.id,
        sample_user.id,
    )
    await db_session.refresh(session)
    assert online_stamp.session_revision == session.session_revision == initial_revision + 2

    second_heartbeat_stamp = await room_service.update_heartbeat(
        db_session,
        session.id,
        sample_user.id,
    )
    await db_session.refresh(session)
    assert second_heartbeat_stamp.session_revision == session.session_revision == initial_revision + 2


@pytest.mark.asyncio
async def test_stale_cleanup_batches_room_presence_revision_before_broadcast(
    db_session,
    sample_module,
    sample_user,
):
    session = await room_service.create_room(
        db_session,
        user_id=sample_user.id,
        module_id=sample_module.id,
        save_name="Batched stale presence room",
        max_players=4,
    )
    guests = [
        User(username=f"stale_batch_guest_{index}", password_hash="x")
        for index in range(2)
    ]
    db_session.add_all(guests)
    await db_session.flush()
    stale_at = datetime.utcnow() - timedelta(seconds=120)
    for guest in guests:
        db_session.add(SessionMember(
            session_id=session.id,
            user_id=guest.id,
            role="player",
            last_seen_at=stale_at,
        ))
    await db_session.commit()
    await db_session.refresh(session)
    before_revision = session.session_revision

    observer = FakeWebSocket()
    await ws_manager.connect(session.id, sample_user.id, observer)

    removed = await cleanup_stale_ws_connections(
        db_session,
        stale_after_seconds=30,
    )

    assert set(removed) == {(session.id, guest.id) for guest in guests}
    await db_session.refresh(session)
    assert session.session_revision == before_revision + 1
    offline_events = [
        event for event in observer.sent
        if event["type"] == "member_offline"
    ]
    room_events = [
        event for event in observer.sent
        if event["type"] == "room_state_updated"
    ]
    assert {event["user_id"] for event in offline_events} == {guest.id for guest in guests}
    assert {event["session_revision"] for event in offline_events} == {session.session_revision}
    assert len(room_events) == 1
    assert room_events[0]["session_revision"] == session.session_revision


@pytest.mark.asyncio
async def test_stale_cleanup_revalidates_after_fresh_heartbeat(
    db_session,
    sample_module,
    sample_user,
    monkeypatch,
):
    session = await room_service.create_room(
        db_session,
        user_id=sample_user.id,
        module_id=sample_module.id,
        save_name="Stale selection heartbeat race",
        max_players=4,
    )
    member = (await room_service._list_members_raw(db_session, session.id))[0]
    member.last_seen_at = datetime.utcnow() - timedelta(seconds=120)
    await db_session.commit()
    await db_session.refresh(session)
    before_revision = session.session_revision

    socket = FakeWebSocket()
    await ws_manager.connect(session.id, sample_user.id, socket)
    original_list_stale_members = ws_cleanup_service.list_stale_members

    async def select_then_refresh(db, *, stale_after_seconds):
        selected = await original_list_stale_members(
            db,
            stale_after_seconds=stale_after_seconds,
        )
        await room_service.update_heartbeat(db, session.id, sample_user.id)
        return selected

    monkeypatch.setattr(
        ws_cleanup_service,
        "list_stale_members",
        select_then_refresh,
    )

    removed = await cleanup_stale_ws_connections(db_session, stale_after_seconds=30)

    await db_session.refresh(member)
    await db_session.refresh(session)
    assert removed == []
    assert member.last_seen_at is not None
    assert session.session_revision == before_revision + 1
    assert socket.closed == []
    assert socket.sent == []
    assert ws_manager.user_ws[(session.id, sample_user.id)] is socket


@pytest.mark.asyncio
async def test_stale_cleanup_commits_different_rooms_independently(
    db_session,
    sample_module,
    sample_user,
):
    first = await room_service.create_room(
        db_session,
        user_id=sample_user.id,
        module_id=sample_module.id,
        save_name="Independent stale room one",
        max_players=4,
    )
    second = await room_service.create_room(
        db_session,
        user_id=sample_user.id,
        module_id=sample_module.id,
        save_name="Independent stale room two",
        max_players=4,
    )
    guests = []
    for index, room in enumerate((first, second)):
        guest = User(username=f"independent_stale_guest_{index}", password_hash="x")
        db_session.add(guest)
        await db_session.flush()
        await room_service.join_room(db_session, guest.id, room.room_code)
        guests.append(guest)
    extra_guest = User(username="independent_stale_extra", password_hash="x")
    db_session.add(extra_guest)
    await db_session.flush()
    await room_service.join_room(db_session, extra_guest.id, second.room_code)

    stale_at = datetime.utcnow() - timedelta(seconds=120)
    for room, guest in zip((first, second), guests):
        member = await room_member_service.get_member(db_session, room.id, guest.id)
        member.last_seen_at = stale_at
    await db_session.commit()
    await db_session.refresh(first)
    await db_session.refresh(second)
    before = {first.id: first.session_revision, second.id: second.session_revision}

    observers = {first.id: FakeWebSocket(), second.id: FakeWebSocket()}
    for room in (first, second):
        await ws_manager.connect(room.id, sample_user.id, observers[room.id])

    removed = await cleanup_stale_ws_connections(db_session, stale_after_seconds=30)

    assert set(removed) == {
        (first.id, guests[0].id),
        (second.id, guests[1].id),
    }
    await db_session.refresh(first)
    await db_session.refresh(second)
    assert first.session_revision == before[first.id] + 1
    assert second.session_revision == before[second.id] + 1
    assert first.session_revision != second.session_revision
    for room in (first, second):
        stamped = {
            event["session_revision"]
            for event in observers[room.id].sent
            if event["type"] in {"member_offline", "room_state_updated"}
        }
        assert stamped == {room.session_revision}


@pytest.mark.asyncio
async def test_stale_cleanup_commit_failure_isolated_to_failed_room(
    db_session,
    sample_module,
    sample_user,
    monkeypatch,
):
    rooms = []
    guests = []
    for index in range(2):
        room = await room_service.create_room(
            db_session,
            user_id=sample_user.id,
            module_id=sample_module.id,
            save_name=f"Stale failure isolation {index}",
            max_players=4,
        )
        guest = User(username=f"stale_failure_guest_{index}", password_hash="x")
        db_session.add(guest)
        await db_session.flush()
        await room_service.join_room(db_session, guest.id, room.room_code)
        rooms.append(room)
        guests.append(guest)

    stale_at = datetime.utcnow() - timedelta(seconds=120)
    for room, guest in zip(rooms, guests):
        member = await room_member_service.get_member(db_session, room.id, guest.id)
        member.last_seen_at = stale_at
    await db_session.commit()
    before = {}
    observers = {}
    stale_sockets = []
    for room in rooms:
        await db_session.refresh(room)
        before[room.id] = room.session_revision
        observers[room.id] = FakeWebSocket()
        await ws_manager.connect(room.id, sample_user.id, observers[room.id])
    for room, guest in zip(rooms, guests):
        socket = FakeWebSocket()
        stale_sockets.append(socket)
        await ws_manager.connect(room.id, guest.id, socket)

    original_commit_revisioned = ws_cleanup_service.commit_revisioned
    room_ids = [room.id for room in rooms]
    guest_ids = [guest.id for guest in guests]

    async def fail_first_room(db, session, **kwargs):
        if session.id == room_ids[0]:
            raise RuntimeError("injected per-room commit failure")
        return await original_commit_revisioned(db, session, **kwargs)

    monkeypatch.setattr(
        ws_cleanup_service,
        "commit_revisioned",
        fail_first_room,
    )

    removed = await cleanup_stale_ws_connections(db_session, stale_after_seconds=30)

    assert removed == [(room_ids[1], guest_ids[1])]
    for room in rooms:
        await db_session.refresh(room)
    assert rooms[0].session_revision == before[rooms[0].id]
    assert observers[rooms[0].id].sent == []
    assert stale_sockets[0].closed == []
    assert ws_manager.user_ws[(room_ids[0], guest_ids[0])] is stale_sockets[0]
    assert rooms[1].session_revision == before[rooms[1].id] + 1
    assert stale_sockets[1].closed == [{
        "code": 4001,
        "reason": "Stale websocket connection",
    }]
    assert (room_ids[1], guest_ids[1]) not in ws_manager.user_ws
    assert {
        event["session_revision"]
        for event in observers[rooms[1].id].sent
    } == {rooms[1].session_revision}


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_stage", ["prune", "snapshot", "broadcast"])
async def test_stale_cleanup_post_commit_failure_does_not_block_later_room(
    db_session,
    sample_module,
    sample_user,
    monkeypatch,
    failure_stage,
):
    rooms = []
    guests = []
    for index in range(2):
        room = await room_service.create_room(
            db_session,
            user_id=sample_user.id,
            module_id=sample_module.id,
            save_name=f"Post-commit cleanup isolation {failure_stage} {index}",
            max_players=4,
        )
        guest = User(
            username=f"post_commit_cleanup_{failure_stage}_{index}",
            password_hash="x",
        )
        db_session.add(guest)
        await db_session.flush()
        await room_service.join_room(db_session, guest.id, room.room_code)
        rooms.append(room)
        guests.append(guest)

    stale_at = datetime.utcnow() - timedelta(seconds=120)
    for room, guest in zip(rooms, guests):
        member = await room_member_service.get_member(db_session, room.id, guest.id)
        member.last_seen_at = stale_at
    await db_session.commit()

    room_ids = [room.id for room in rooms]
    guest_ids = [guest.id for guest in guests]
    before = {}
    observers = {}
    stale_sockets = []
    for room, guest in zip(rooms, guests):
        await db_session.refresh(room)
        before[room.id] = room.session_revision
        observer = FakeWebSocket()
        observers[room.id] = observer
        await ws_manager.connect(room.id, sample_user.id, observer)
        socket = FakeWebSocket()
        stale_sockets.append(socket)
        await ws_manager.connect(room.id, guest.id, socket)

    if failure_stage == "prune":
        original_prune = ws_manager.prune_stale_connections

        async def fail_first_room_prune(stale_members, **kwargs):
            members = list(stale_members)
            if members and members[0][0] == room_ids[0]:
                raise RuntimeError("injected post-commit prune failure")
            return await original_prune(members, **kwargs)

        monkeypatch.setattr(
            ws_manager,
            "prune_stale_connections",
            fail_first_room_prune,
        )
    elif failure_stage == "snapshot":
        original_get_room_info = ws_cleanup_service.get_room_info

        async def fail_first_room_snapshot(db, session_id):
            if session_id == room_ids[0]:
                raise RuntimeError("injected post-commit snapshot failure")
            return await original_get_room_info(db, session_id)

        monkeypatch.setattr(
            ws_cleanup_service,
            "get_room_info",
            fail_first_room_snapshot,
        )
    else:
        original_broadcast = ws_manager.broadcast

        async def fail_first_room_broadcast(session_id, event, **kwargs):
            if session_id == room_ids[0]:
                raise RuntimeError("injected post-commit broadcast failure")
            return await original_broadcast(session_id, event, **kwargs)

        monkeypatch.setattr(ws_manager, "broadcast", fail_first_room_broadcast)

    removed = await cleanup_stale_ws_connections(db_session, stale_after_seconds=30)

    assert set(removed) == {
        (room_ids[0], guest_ids[0]),
        (room_ids[1], guest_ids[1]),
    }
    for room in rooms:
        await db_session.refresh(room)
        assert room.session_revision == before[room.id] + 1

    if failure_stage == "prune":
        assert stale_sockets[0].closed == []
        assert ws_manager.user_ws[(room_ids[0], guest_ids[0])] is stale_sockets[0]
    else:
        assert stale_sockets[0].closed == [{
            "code": 4001,
            "reason": "Stale websocket connection",
        }]
        assert (room_ids[0], guest_ids[0]) not in ws_manager.user_ws
    assert observers[room_ids[0]].sent == []

    assert stale_sockets[1].closed == [{
        "code": 4001,
        "reason": "Stale websocket connection",
    }]
    assert (room_ids[1], guest_ids[1]) not in ws_manager.user_ws
    assert {
        event["session_revision"]
        for event in observers[room_ids[1]].sent
    } == {rooms[1].session_revision}


@pytest.mark.asyncio
async def test_presence_update_rolls_back_when_room_cleanup_removed_member(monkeypatch):
    fake_member = FakePresenceMember()
    fake_db = FakePresenceDb()

    async def fake_get_member(_db, _session_id, _user_id):
        return fake_member

    monkeypatch.setattr(room_member_service, "get_member", fake_get_member)

    await room_service.mark_offline(fake_db, "session-1", "user-1")

    assert fake_member.last_seen_at is None
    assert fake_db.rolled_back is True

    reconnecting_member = FakePresenceMember()
    reconnecting_db = FakePresenceDb()

    async def fake_get_reconnecting_member(_db, _session_id, _user_id):
        return reconnecting_member

    monkeypatch.setattr(room_member_service, "get_member", fake_get_reconnecting_member)

    await room_service.update_heartbeat(reconnecting_db, "session-1", "user-1")

    assert reconnecting_member.last_seen_at is not None
    assert reconnecting_db.rolled_back is True

    autoflush_member = FakePresenceMember()
    autoflush_db = FakeAutoflushPresenceDb()

    async def fake_get_autoflush_member(_db, _session_id, _user_id):
        return autoflush_member

    monkeypatch.setattr(room_member_service, "get_member", fake_get_autoflush_member)

    await room_service.mark_offline(autoflush_db, "session-1", "user-1")

    assert autoflush_member.last_seen_at is not None
    assert autoflush_db.rolled_back is True
