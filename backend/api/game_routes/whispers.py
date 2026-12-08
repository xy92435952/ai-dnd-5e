"""Publish a private intuition at the request of one of its original recipients."""

from copy import deepcopy

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from api.deps import assert_session_access, broadcast_to_session, get_session_or_404, get_user_id, serialize_log
from database import get_db
from models import GameLog
from schemas.passive_whispers import SkillWhisperView
from schemas.ws_events import GameplayUpdated
from services.gameplay_lock import gameplay_session_lock
from services.state_revision_service import commit_revisioned

router = APIRouter(prefix='/game', tags=['game'])


class ShareWhisperResponse(BaseModel):
    log: SkillWhisperView
    session_revision: int


@router.post('/sessions/{session_id}/whispers/{log_id}/share', response_model=ShareWhisperResponse)
async def share_whisper(session_id: str, log_id: str, db: AsyncSession = Depends(get_db),
                        user_id: str = Depends(get_user_id)):
    async with gameplay_session_lock(session_id):
        session = await get_session_or_404(session_id, db)
        await assert_session_access(session, user_id, db)
        log = await db.scalar(select(GameLog).where(
            GameLog.id == log_id, GameLog.session_id == session_id, GameLog.role == 'whisper',
        ))
        if log is None:
            raise HTTPException(404, '这条低语不存在。')

        visibility = log.visibility or {}
        if visibility.get('scope') == 'private' and user_id in (visibility.get('visible_to_user_ids') or []):
            log.visibility = {
                'scope': 'party', 'character_ids': deepcopy(visibility.get('character_ids') or []),
                'shared_by_user_id': user_id, 'shared_from_user_ids': deepcopy(visibility['visible_to_user_ids']),
            }
            flag_modified(log, 'visibility')
            log.dice_result = {**deepcopy(log.dice_result or {}), 'shared': True, 'shared_by_user_id': user_id}
            flag_modified(log, 'dice_result')
            await commit_revisioned(db, session, session_changed=True, combat_changed=False)
            await broadcast_to_session(session, GameplayUpdated(reason='skill_whisper_shared').with_revisions(
                session_revision=session.session_revision))
        elif visibility.get('scope') != 'party' or user_id not in (visibility.get('shared_from_user_ids') or []):
            raise HTTPException(403, '只有收到低语的玩家可以公开这条直觉。')

        return {'log': serialize_log(log), 'session_revision': session.session_revision}
