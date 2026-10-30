import logging
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from models import Character, Session, SessionMember
from schemas.ws_events import MemberOffline, RoomDissolved, RoomStateUpdated
from services import room_group_state_utils
from services.room_audit_service import add_room_audit_log
from services.room_lifecycle_service import is_game_started
from services.room_info_service import get_room_info
from services.room_member_service import (
    _stage_mark_offline_if_stale,
    list_members,
    list_stale_members,
)
from services.state_revision_service import commit_revisioned
from services.gameplay_lock import gameplay_session_lock
from services.ws_manager import ws_manager


logger = logging.getLogger(__name__)


async def cleanup_stale_ws_connections(
    db: AsyncSession,
    *,
    stale_after_seconds: int = 30,
) -> list[tuple[str, str]]:
    """Disconnect sockets whose heartbeat is older than the stale window."""
    stale_before = datetime.utcnow() - timedelta(seconds=stale_after_seconds)
    stale_members = await list_stale_members(db, stale_after_seconds=stale_after_seconds)
    if not stale_members:
        return []

    unique_stale_members: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for session_id, user_id in stale_members:
        key = (session_id, user_id)
        if key in seen:
            continue
        seen.add(key)
        unique_stale_members.append(key)

    stale_user_ids_by_session: dict[str, list[str]] = {}
    for session_id, user_id in unique_stale_members:
        stale_user_ids_by_session.setdefault(session_id, []).append(user_id)

    transitioned_members: list[tuple[str, str]] = []
    for session_id, user_ids in stale_user_ids_by_session.items():
        async with ws_manager.presence_lock(session_id), gameplay_session_lock(session_id):
            commit_completed = False
            try:
                session = await db.get(Session, session_id)
                if session is None:
                    await db.commit()
                    continue

                # The cleanup DB may have loaded this room before an action
                # committed. Refresh under the same mutation lock as commands.
                await db.refresh(session)

                changed_user_ids = []
                for user_id in user_ids:
                    _session, presence_changed = await _stage_mark_offline_if_stale(
                        db,
                        session_id,
                        user_id,
                        stale_before=stale_before,
                    )
                    if presence_changed:
                        changed_user_ids.append(user_id)
                if not changed_user_ids:
                    await db.commit()
                    continue

                stamp = await commit_revisioned(
                    db,
                    session,
                    session_changed=True,
                    combat_changed=False,
                )
                commit_completed = True

                changed_members = [
                    (session_id, user_id)
                    for user_id in changed_user_ids
                ]
                transitioned_members.extend(changed_members)
                await ws_manager.prune_stale_connections(changed_members)

                offline_members = await list_members(db, session_id)
                room_info = await get_room_info(db, session_id)
                for user_id in changed_user_ids:
                    await ws_manager.broadcast(
                        session_id,
                        MemberOffline(
                            user_id=user_id,
                            members=offline_members,
                        ).with_revisions(session_revision=stamp.session_revision),
                    )
                await ws_manager.broadcast(
                    session_id,
                    RoomStateUpdated(room=room_info),
                )
            except Exception:
                if not commit_completed:
                    await db.rollback()
                logger.exception(
                    "Failed to complete stale websocket cleanup for session=%s",
                    session_id,
                )
                continue

    return transitioned_members


async def cleanup_abandoned_waiting_rooms(
    db: AsyncSession,
    *,
    abandoned_after_seconds: int = 120,
) -> list[str]:
    """Dissolve not-started multiplayer rooms after every member has gone stale."""
    threshold = datetime.utcnow() - timedelta(seconds=abandoned_after_seconds)
    result = await db.execute(
        select(Session.id)
        .where(Session.is_multiplayer.is_(True))
        .where(Session.room_code.is_not(None))
    )
    candidate_session_ids = list(result.scalars().all())
    await db.commit()
    dissolved_session_ids: list[str] = []

    for session_id in candidate_session_ids:
        async with ws_manager.presence_lock(session_id):
            commit_completed = False
            try:
                session = await db.get(Session, session_id, populate_existing=True)
                if (
                    session is None
                    or not session.is_multiplayer
                    or session.room_code is None
                    or is_game_started(session)
                ):
                    await db.commit()
                    continue
                if await ws_manager.online_users(session_id):
                    await db.commit()
                    continue

                members = await _list_room_members(db, session_id)
                if not members or not _all_members_abandoned(session, members, threshold):
                    await db.commit()
                    continue

                await _dissolve_waiting_room(db, session, members)
                stamp = await commit_revisioned(
                    db,
                    session,
                    session_changed=True,
                    combat_changed=False,
                )
                commit_completed = True
                dissolved_session_ids.append(session_id)

                event = RoomDissolved(by_user_id="system").with_revisions(
                    session_revision=stamp.session_revision,
                )
                try:
                    await ws_manager.broadcast(session_id, event)
                finally:
                    await ws_manager.disconnect_room(
                        session_id,
                        code=4002,
                        reason="Room abandoned",
                    )
            except Exception:
                if not commit_completed:
                    await db.rollback()
                logger.exception(
                    "Failed to complete abandoned room cleanup for session=%s",
                    session_id,
                )
                continue

    return dissolved_session_ids


async def _list_room_members(db: AsyncSession, session_id: str) -> list[SessionMember]:
    result = await db.execute(
        select(SessionMember)
        .where(SessionMember.session_id == session_id)
        .order_by(SessionMember.joined_at.asc())
    )
    return list(result.scalars().all())


def _all_members_abandoned(
    session: Session,
    members: list[SessionMember],
    threshold: datetime,
) -> bool:
    offline_at_by_user_id = (
        ((session.game_state or {}).get("multiplayer", {}) or {})
        .get("last_offline_at_by_user_id")
        or {}
    )

    for member in members:
        if member.last_seen_at is not None and member.last_seen_at >= threshold:
            return False
        if member.last_seen_at is None:
            offline_at = (
                _parse_iso_datetime(offline_at_by_user_id.get(member.user_id))
                or member.joined_at
            )
            if offline_at is None or offline_at >= threshold:
                return False
    return True


def _parse_iso_datetime(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    normalized = value[:-1] if value.endswith("Z") else value
    try:
        return datetime.fromisoformat(normalized)
    except ValueError:
        return None


async def _dissolve_waiting_room(
    db: AsyncSession,
    session: Session,
    members: list[SessionMember],
) -> None:
    for member in members:
        if member.character_id:
            character = await db.get(Character, member.character_id)
            if character:
                character.user_id = None
                character.is_player = False

    session.room_code = None
    session.host_user_id = None
    session.game_state = room_group_state_utils.prune_member_from_multiplayer_state(
        session.game_state,
        removed_user_id="",
        remaining_user_ids=[],
    )
    mp = dict((session.game_state or {}).get("multiplayer") or {})
    mp["party_groups"] = [{
        "id": room_group_state_utils.DEFAULT_GROUP_ID,
        "name": room_group_state_utils.DEFAULT_GROUP_NAME,
        "location": room_group_state_utils.DEFAULT_GROUP_LOCATION,
        "member_user_ids": [],
    }]
    mp["active_group_id"] = room_group_state_utils.DEFAULT_GROUP_ID
    mp["pending_actions_by_group"] = {room_group_state_utils.DEFAULT_GROUP_ID: []}
    mp["group_readiness"] = {room_group_state_utils.DEFAULT_GROUP_ID: {}}
    mp["pending_actions"] = []
    mp["online_user_ids"] = []
    mp["start_ready_user_ids"] = []
    mp["current_speaker_user_id"] = None
    mp.pop("last_offline_at_by_user_id", None)
    mp.pop("room_votes", None)
    mp.pop("dm_thinking", None)
    session.game_state = {
        **(session.game_state or {}),
        "multiplayer": mp,
    }
    flag_modified(session, "game_state")

    await db.execute(
        delete(SessionMember).where(SessionMember.session_id == session.id)
    )
    add_room_audit_log(
        db,
        session_id=session.id,
        event_type="room_dissolved",
        actor_user_id="system",
        details={
            "reason": "abandoned_room_cleanup",
            "member_count": len(members),
        },
    )
