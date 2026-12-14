from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_user_id
from database import get_db
from models import PlaytestFeedback
from schemas.feedback import FeedbackReportReceipt, FeedbackReportRequest
from services.playtest_feedback_service import accessible_session, capture_snapshot, receipt

router = APIRouter(prefix='/feedback/reports', tags=['feedback'])


@router.post('', response_model=FeedbackReportReceipt)
async def submit_feedback(req: FeedbackReportRequest, db: AsyncSession = Depends(get_db),
                          user_id: str = Depends(get_user_id)):
    snapshot = {}
    if req.session_id:
        session = await accessible_session(db, req.session_id, user_id)
        snapshot = await capture_snapshot(db, session, user_id, req.target_log_id)
    report = PlaytestFeedback(user_id=user_id, **req.model_dump(mode='json'), server_snapshot=snapshot)
    db.add(report)
    await db.flush()
    result = receipt(report)
    await db.commit()
    return result


@router.get('/mine', response_model=list[FeedbackReportReceipt])
async def my_feedback(session_id: str | None = Query(default=None, min_length=1, max_length=36),
                      limit: int = Query(default=20, ge=1, le=50),
                      db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    query = select(PlaytestFeedback).where(PlaytestFeedback.user_id == user_id)
    if session_id:
        await accessible_session(db, session_id, user_id)
        query = query.where(PlaytestFeedback.session_id == session_id)
    rows = await db.scalars(query.order_by(PlaytestFeedback.created_at.desc(), PlaytestFeedback.id.desc()).limit(limit))
    return [receipt(row) for row in rows]
