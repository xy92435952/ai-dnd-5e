"""Authorize character creation in a joined room without granting module access."""

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from models import Module, Session
from services.room_member_service import require_member


async def require_room_module(db: AsyncSession, session_id: str, user_id: str) -> Module:
    await require_member(db, session_id, user_id)
    session = await db.get(Session, session_id)
    if not session or not session.is_multiplayer:
        raise HTTPException(404, "房间不存在")
    module = await db.get(Module, session.module_id)
    if not module:
        raise HTTPException(404, "模组不存在")
    return module
