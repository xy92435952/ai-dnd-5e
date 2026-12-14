from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from models import Session
from services.state_revision_service import commit_revisioned


async def apply_multiplayer_room_decision(
    *,
    db: AsyncSession,
    session: Session,
    actor_user_id: str,
    multiplayer_decision,
    commit: bool = True,
    broadcast: bool = True,
) -> bool:
    """Apply multiplayer table room updates and broadcast the fresh room snapshot."""
    if not multiplayer_decision:
        return False

    from services import room_group_service

    room_state_changed = False
    for group_id in multiplayer_decision.clear_pending_group_ids:
        await room_group_service.clear_group_actions(
            db,
            session_id=session.id,
            group_id=group_id,
            actor_user_id=actor_user_id,
            commit=False,
        )
        room_state_changed = True

    focus_group_id = multiplayer_decision.room_updates.get("active_group_id")
    next_ready_group_id = None
    if room_state_changed:
        mp = ((session.game_state or {}).get("multiplayer") or {})
        room_info = {
            "party_groups": list(mp.get("party_groups") or []),
            "pending_actions_by_group": dict(mp.get("pending_actions_by_group") or {}),
            "group_readiness": dict(mp.get("group_readiness") or {}),
        }
        next_ready_group_id = find_next_ready_group_id(
            room_info,
            exclude_group_ids=set(multiplayer_decision.clear_pending_group_ids or []),
        )
    if next_ready_group_id:
        focus_group_id = next_ready_group_id

    if focus_group_id:
        await room_group_service.set_active_group(
            db,
            session_id=session.id,
            group_id=focus_group_id,
            actor_user_id=actor_user_id,
            commit=False,
        )
        room_state_changed = True

    if room_state_changed and commit:
        await commit_revisioned(
            db,
            session,
            session_changed=True,
            combat_changed=False,
        )
    if room_state_changed and broadcast:
        await broadcast_multiplayer_room_state(db=db, session=session)
    return room_state_changed


async def broadcast_multiplayer_room_state(*, db: AsyncSession, session: Session) -> None:
    """Broadcast the persisted room snapshot after its owning transaction commits."""
    from schemas.ws_events import RoomStateUpdated
    from services import room_service
    from services.ws_manager import ws_manager

    try:
        room_info = await room_service.get_room_info(db, session.id)
        await ws_manager.broadcast(
            session.id,
            RoomStateUpdated(room=room_info).with_revisions(
                session_revision=session.session_revision,
            ),
        )
    except Exception:
        pass


def find_next_ready_group_id(room_info: dict, exclude_group_ids: set[str] | None = None) -> Optional[str]:
    """Pick the next group that has pending actions and every member marked ready."""
    exclude_group_ids = exclude_group_ids or set()
    pending_by_group = room_info.get("pending_actions_by_group") or {}
    readiness_by_group = room_info.get("group_readiness") or {}
    for group in room_info.get("party_groups") or []:
        group_id = group.get("id")
        if not group_id or group_id in exclude_group_ids:
            continue
        if not pending_by_group.get(group_id):
            continue
        member_ids = group.get("member_user_ids") or []
        if not member_ids:
            continue
        readiness = readiness_by_group.get(group_id) or {}
        if all(readiness.get(user_id) == "ready" for user_id in member_ids):
            return group_id
    return None


async def broadcast_multiplayer_table_message(
    *,
    session: Session,
    actor_user_id: str,
    table_message: str,
    table_reason: str = "",
    table_decision: Optional[dict] = None,
    visibility: Optional[dict] = None,
) -> None:
    """Broadcast a table-only Multiplayer DM result to room observers."""
    if not session.is_multiplayer:
        return

    from schemas.ws_events import DMResponded

    try:
        visibility = visibility or {}
        await send_dm_responded_with_visibility(
            session=session,
            visibility=visibility,
            event=DMResponded(
                by_user_id=actor_user_id,
                action_type="multiplayer_table",
                narrative=table_message,
                companion_reactions="",
                dice_display=[],
                combat_triggered=False,
                combat_ended=False,
                visibility=visibility,
                table_reason=table_reason,
                table_decision=table_decision or {},
            ),
        )
    except Exception:
        pass


async def send_dm_responded_with_visibility(
    *,
    session: Session,
    event,
    visibility: Optional[dict] = None,
) -> None:
    """Publish the authoritative, revisioned DM result."""
    from services.ws_manager import ws_manager

    event = event.with_revisions(session_revision=session.session_revision)
    visibility = visibility or {}
    if getattr(event, 'stream_id', None):
        await send_visible_dm_event(session.id, event, visibility)
        return
    visible_to = visibility.get('visible_to_user_ids') or []
    # Empty recipients on a table-only focus switch announce the new speaker group.
    focus_announcement = (
        getattr(event, 'action_type', None) == 'multiplayer_table'
        and (getattr(event, 'table_decision', None) or {}).get('decision') == 'switch_focus'
        and visibility.get('scope') == 'group' and not visible_to
    )
    if session.is_multiplayer and not focus_announcement and (
        visible_to or visibility.get('scope') in {'group', 'private', 'dm'}
    ):
        await send_visible_dm_event(session.id, event, visibility)
        return
    await ws_manager.broadcast(session.id, event)


async def send_visible_dm_event(session_id, event, visibility=None, *, exclude_user_id=None):
    """Deliver a DM event without changing its revision or widening its audience."""
    import asyncio

    from services.ws_manager import ws_manager

    visibility = visibility or {}
    visible_to = visibility.get('visible_to_user_ids') or []
    if not visible_to and visibility.get('scope') not in {'private', 'group', 'dm'}:
        if exclude_user_id is None:
            await ws_manager.broadcast(session_id, event)
            return
        visible_to = await ws_manager.online_users(session_id)
    await asyncio.gather(*(ws_manager.send_to_user(session_id, uid, event)
                           for uid in dict.fromkeys(visible_to) if uid != exclude_user_id))
