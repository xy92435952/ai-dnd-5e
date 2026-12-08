"""Room membership, character ownership, and presence helpers."""

from datetime import datetime, timedelta
from typing import List, Optional

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.orm.exc import StaleDataError

from models import Character, Session, SessionMember, User
from services import room_group_state_utils
from services.character_control_service import set_character_control, reconcile_control_change
from services.gameplay_lock import gameplay_session_lock, serialized_gameplay_mutation
from services.gameplay_domain import controller_for
from services.room_audit_service import add_room_audit_log
from services.state_revision_service import (
    RevisionStamp,
    commit_revisioned,
    current_revision_stamp,
)


OFFLINE_THRESHOLD_SECONDS = 30


def _clear_start_ready_for_user(session: Session, user_id: str) -> None:
    state = dict(session.game_state or {})
    mp = dict(state.get("multiplayer") or {})
    ready_ids = [
        ready_user_id
        for ready_user_id in (mp.get("start_ready_user_ids") or [])
        if ready_user_id != user_id
    ]
    mp["start_ready_user_ids"] = ready_ids
    state["multiplayer"] = mp
    session.game_state = state
    flag_modified(session, "game_state")


def _record_offline_for_user(session: Session, user_id: str) -> None:
    state = dict(session.game_state or {})
    mp = dict(state.get("multiplayer") or {})
    offline_at = dict(mp.get("last_offline_at_by_user_id") or {})
    offline_at[user_id] = datetime.utcnow().isoformat() + "Z"
    mp["last_offline_at_by_user_id"] = offline_at
    state["multiplayer"] = mp
    session.game_state = state
    flag_modified(session, "game_state")


@serialized_gameplay_mutation
async def claim_character(
    db: AsyncSession,
    user_id: str,
    session_id: str,
    character_id: str,
) -> SessionMember:
    """
    认领（或接管）一个角色。允许的场景：

      1) 我自己的角色（重连续玩 / 换角色）—— 直接绑回
      2) "孤儿"角色（session_id 为 None）—— 刚从多人向导创建完，第一次绑
      3) 房间内的 AI 角色（is_player=False）—— 接管：fill_ai 生成的 / 其他玩家
         离开后降级的 / 长时间断线被托管的，都允许在线玩家拿回来玩

    拒绝的场景：
      - 角色属于别的 session
      - 角色已被**别的活跃 SessionMember** 绑（在线 / 离线但还没触发 leave）
    """
    session = await db.get(Session, session_id)
    member = await get_member(db, session_id, user_id)
    if not session or not member:
        raise HTTPException(403, "你不在该房间中")

    char = await db.get(Character, character_id)
    if not char:
        raise HTTPException(404, "角色不存在")
    if char.session_id is None and char.user_id and char.user_id != user_id:
        raise HTTPException(403, "不能认领其他账号创建的角色")
    if char.session_id is not None and char.session_id != session_id:
        raise HTTPException(404, "角色不属于该房间")

    existing = await db.execute(
        select(SessionMember).where(
            SessionMember.session_id == session_id,
            SessionMember.character_id == character_id,
        )
    )
    other = existing.scalar_one_or_none()
    if other and other.user_id != user_id:
        raise HTTPException(409, "该角色已被其他玩家认领")

    previous_control = controller_for(session, char)
    if previous_control.kind == "human" and previous_control.user_id != user_id:
        raise HTTPException(403, "不能认领其他玩家正在控制的角色")
    control_changed = member.character_id != character_id or previous_control.kind != "human" or previous_control.user_id != user_id

    if member.character_id and member.character_id != character_id:
        prev = await db.get(Character, member.character_id)
        if prev:
            set_character_control(session, prev, user_id=None)
            prev.user_id = None
            prev.is_player = False

    set_character_control(session, char, user_id=user_id)
    member.character_id = character_id
    char.user_id = user_id
    char.is_player = True
    char.session_id = session_id
    _clear_start_ready_for_user(session, user_id)
    combat_changed = await reconcile_control_change(db, session) if control_changed else False
    add_room_audit_log(
        db,
        session_id=session_id,
        event_type="character_claimed",
        actor_user_id=user_id,
        target_user_id=user_id,
        details={"character_id": character_id},
    )
    await commit_revisioned(
        db,
        session,
        session_changed=True,
        combat_changed=combat_changed,
    )
    await db.refresh(member)
    return member


@serialized_gameplay_mutation
async def kick_member(
    db: AsyncSession,
    actor_user_id: str,
    session_id: str,
    target_user_id: str,
) -> dict:
    """Vote to remove a room member; remove them once the vote passes."""
    session = await db.get(Session, session_id)
    if not session or not session.is_multiplayer:
        raise HTTPException(404, "房间不存在")
    if target_user_id == actor_user_id:
        raise HTTPException(400, "不能投票踢出自己，请使用离开房间")

    target = await get_member(db, session_id, target_user_id)
    if not target:
        raise HTTPException(404, "目标成员不在房间中")

    from services import room_vote_service

    vote_result = await room_vote_service.vote_to_kick_member(
        db,
        actor_user_id=actor_user_id,
        session_id=session_id,
        target_user_id=target_user_id,
    )
    if not vote_result["passed"]:
        add_room_audit_log(
            db,
            session_id=session_id,
            event_type="kick_vote_cast",
            actor_user_id=actor_user_id,
            target_user_id=target_user_id,
            details={
                "passed": False,
                "yes_count": vote_result.get("yes_count"),
                "threshold": vote_result.get("threshold"),
            },
        )
        await commit_revisioned(
            db,
            session,
            session_changed=True,
            combat_changed=False,
        )
        return {
            "kicked": None,
            "vote_pending": True,
            "vote": vote_result["vote"],
        }

    target = await get_member(db, session_id, target_user_id)
    if not target:
        await commit_revisioned(
            db,
            session,
            session_changed=True,
            combat_changed=False,
        )
        return {
            "kicked": target_user_id,
            "vote_pending": False,
            "vote": vote_result["vote"],
        }

    was_host = target.role == "host" or session.host_user_id == target_user_id

    if target.character_id:
        char = await db.get(Character, target.character_id)
        if char:
            set_character_control(session, char, user_id=None)
            char.user_id = None
            char.is_player = False

    await db.delete(target)
    await db.flush()

    result = await db.execute(
        select(SessionMember)
        .where(SessionMember.session_id == session_id)
        .order_by(SessionMember.joined_at.asc())
    )
    remaining_members = list(result.scalars().all())
    remaining_user_ids = [member.user_id for member in remaining_members]

    host_transferred_to = None
    room_dissolved = False
    if was_host:
        new_host = remaining_members[0] if remaining_members else None
        if new_host:
            new_host.role = "host"
            session.host_user_id = new_host.user_id
            host_transferred_to = new_host.user_id
            add_room_audit_log(
                db,
                session_id=session_id,
                event_type="host_transferred",
                actor_user_id=actor_user_id,
                target_user_id=host_transferred_to,
                details={"reason": "kick_vote", "previous_host_user_id": target_user_id},
            )
        else:
            session.room_code = None
            session.host_user_id = None
            room_dissolved = True
            add_room_audit_log(
                db,
                session_id=session_id,
                event_type="room_dissolved",
                actor_user_id=actor_user_id,
                target_user_id=target_user_id,
                details={"reason": "kick_vote"},
            )

    session.game_state = room_group_state_utils.prune_member_from_multiplayer_state(
        session.game_state,
        target_user_id,
        remaining_user_ids,
        preferred_speaker_user_id=host_transferred_to,
    )
    flag_modified(session, "game_state")
    add_room_audit_log(
        db,
        session_id=session_id,
        event_type="kick_vote_cast",
        actor_user_id=actor_user_id,
        target_user_id=target_user_id,
        details={
            "passed": True,
            "yes_count": vote_result.get("yes_count"),
            "threshold": vote_result.get("threshold"),
        },
    )
    add_room_audit_log(
        db,
        session_id=session_id,
        event_type="member_kicked",
        actor_user_id=actor_user_id,
        target_user_id=target_user_id,
        details={"host_transferred_to": host_transferred_to},
    )

    await room_vote_service.ensure_room_votes(db, session_id, commit=False)
    combat_changed = await reconcile_control_change(db, session)
    await commit_revisioned(
        db,
        session,
        session_changed=True,
        combat_changed=combat_changed,
    )
    return {
        "kicked": target_user_id,
        "vote_pending": False,
        "vote": vote_result["vote"],
        "host_transferred_to": host_transferred_to,
        "room_dissolved": room_dissolved,
    }


@serialized_gameplay_mutation
async def transfer_host(
    db: AsyncSession,
    actor_user_id: str,
    session_id: str,
    new_host_user_id: str,
) -> dict:
    """转让房主权限。"""
    session = await db.get(Session, session_id)
    if not session or not session.is_multiplayer:
        raise HTTPException(404, "房间不存在")
    if session.host_user_id != actor_user_id:
        raise HTTPException(403, "只有房主可以转让")

    actor = await get_member(db, session_id, actor_user_id)
    target = await get_member(db, session_id, new_host_user_id)
    if not target:
        raise HTTPException(404, "目标成员不在房间中")
    if actor.user_id == target.user_id:
        raise HTTPException(400, "目标已是房主")

    actor.role = "player"
    target.role = "host"
    session.host_user_id = new_host_user_id
    combat_changed = await reconcile_control_change(db, session)
    add_room_audit_log(
        db,
        session_id=session_id,
        event_type="host_transferred",
        actor_user_id=actor_user_id,
        target_user_id=new_host_user_id,
        details={"reason": "manual_transfer", "previous_host_user_id": actor_user_id},
    )
    await commit_revisioned(
        db,
        session,
        session_changed=True,
        combat_changed=combat_changed,
    )
    return {"new_host_user_id": new_host_user_id}


async def list_members(
    db: AsyncSession,
    session_id: str,
) -> List[dict]:
    """返回成员列表，包含 user 信息、character 名称、在线状态。"""
    rows = await db.execute(
        select(SessionMember, User, Character)
        .join(User, User.id == SessionMember.user_id)
        .outerjoin(Character, Character.id == SessionMember.character_id)
        .where(SessionMember.session_id == session_id)
        .order_by(SessionMember.joined_at.asc())
    )
    from services.character_appearance_service import appearance_fields
    out = []
    now = datetime.utcnow()
    threshold = now - timedelta(seconds=OFFLINE_THRESHOLD_SECONDS)
    for member, user, char in rows.all():
        seconds_since_seen = None
        if member.last_seen_at is not None:
            seconds_since_seen = max(0, int((now - member.last_seen_at).total_seconds()))
        out.append({
            "user_id": member.user_id,
            "username": user.username,
            "display_name": user.display_name or user.username,
            "role": member.role,
            "character_id": member.character_id,
            "character_name": char.name if char else None,
            "character_appearance": {**appearance_fields(char), "char_class": char.char_class} if char else None,
            "is_online": member.last_seen_at is not None and member.last_seen_at >= threshold,
            "seconds_since_seen": seconds_since_seen,
            "joined_at": member.joined_at,
        })
    return out


async def update_heartbeat(
    db: AsyncSession,
    session_id: str,
    user_id: str,
    *,
    commit: bool = True,
) -> RevisionStamp | None:
    """更新成员的 last_seen_at（由 WebSocket 心跳调用）"""
    member = await get_member(db, session_id, user_id)
    if member:
        try:
            session = await db.get(Session, session_id)
            now = datetime.utcnow()
            was_offline = (
                member.last_seen_at is None
                or member.last_seen_at < now - timedelta(seconds=OFFLINE_THRESHOLD_SECONDS)
            )
            member.last_seen_at = now
            if not commit:
                return None
            if session:
                # ``last_seen_at`` is the authoritative online signal.  Do not
                # clear the historical offline marker by rewriting game_state
                # here: this Session may hold an old JSON snapshot while a game
                # action commits newer state.  The next offline transition
                # replaces the marker with its current timestamp.
                if was_offline:
                    return await commit_revisioned(
                        db,
                        session,
                        session_changed=True,
                        combat_changed=False,
                    )
                stamp = current_revision_stamp(session)
                await db.commit()
                return stamp
            await db.commit()
        except StaleDataError:
            # Room leave/cleanup can delete the member while a WS heartbeat is
            # committing its final presence update.
            await db.rollback()
    return None


async def _stage_mark_offline(
    db: AsyncSession,
    session_id: str,
    user_id: str,
) -> tuple[Session | None, bool]:
    """Stage an offline transition without committing it."""
    member = await get_member(db, session_id, user_id)
    session = await db.get(Session, session_id)
    if member is None or member.last_seen_at is None:
        return session, False

    member.last_seen_at = None
    if session:
        _record_offline_for_user(session, user_id)
    return session, True


async def _stage_mark_offline_if_stale(
    db: AsyncSession,
    session_id: str,
    user_id: str,
    *,
    stale_before: datetime,
) -> tuple[Session | None, bool]:
    """Atomically stage offline only if the persisted heartbeat is still stale."""
    result = await db.execute(
        update(SessionMember)
        .where(
            SessionMember.session_id == session_id,
            SessionMember.user_id == user_id,
            SessionMember.last_seen_at.is_not(None),
            SessionMember.last_seen_at < stale_before,
        )
        .values(last_seen_at=None)
        .execution_options(synchronize_session="fetch")
    )
    session = await db.get(Session, session_id)
    presence_changed = bool(result.rowcount)
    if presence_changed and session:
        _record_offline_for_user(session, user_id)
    return session, presence_changed


async def mark_offline(
    db: AsyncSession,
    session_id: str,
    user_id: str,
) -> RevisionStamp | None:
    """显式断开连接时立即把成员标记为离线。"""
    try:
        # Presence owns a field in the same JSON as paid command receipts.
        # A WS closing during an action must not restore its older snapshot.
        async with gameplay_session_lock(session_id):
            session = await db.get(Session, session_id)
            if session:
                await db.refresh(session)
            session, presence_changed = await _stage_mark_offline(db, session_id, user_id)
            if session:
                if presence_changed:
                    return await commit_revisioned(
                        db, session, session_changed=True, combat_changed=False,
                    )
                return current_revision_stamp(session)
            if presence_changed:
                await db.commit()
    except StaleDataError:
        # Room leave/cleanup can delete the member while a WS disconnect is
        # committing its final presence update.
        await db.rollback()
    return None


async def list_stale_members(
    db: AsyncSession,
    *,
    stale_after_seconds: int = OFFLINE_THRESHOLD_SECONDS,
) -> list[tuple[str, str]]:
    """Return room members whose heartbeat is older than the stale window."""
    threshold = datetime.utcnow() - timedelta(seconds=stale_after_seconds)
    result = await db.execute(
        select(SessionMember.session_id, SessionMember.user_id)
        .where(SessionMember.last_seen_at.is_not(None))
        .where(SessionMember.last_seen_at < threshold)
    )
    return [(session_id, user_id) for session_id, user_id in result.all()]


async def get_member(
    db: AsyncSession,
    session_id: str,
    user_id: str,
) -> Optional[SessionMember]:
    result = await db.execute(
        select(SessionMember).where(
            SessionMember.session_id == session_id,
            SessionMember.user_id == user_id,
        )
    )
    return result.scalar_one_or_none()


async def require_member(
    db: AsyncSession,
    session_id: str,
    user_id: str,
) -> SessionMember:
    member = await get_member(db, session_id, user_id)
    if not member:
        raise HTTPException(403, "你不在该房间中")
    return member


async def list_members_raw(
    db: AsyncSession,
    session_id: str,
) -> List[SessionMember]:
    result = await db.execute(
        select(SessionMember)
        .where(SessionMember.session_id == session_id)
        .order_by(SessionMember.joined_at.asc())
    )
    return list(result.scalars().all())


async def count_members(db: AsyncSession, session_id: str) -> int:
    result = await db.execute(
        select(SessionMember).where(SessionMember.session_id == session_id)
    )
    return len(list(result.scalars().all()))
