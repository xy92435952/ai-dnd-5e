from copy import deepcopy
from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_user_id, get_session_or_404, broadcast_to_session
from database import get_db
from schemas.banishment_site_review import SiteReviewCommand, SiteReviewResult, SiteReviewView
from services.gameplay_lock import serialized_gameplay_mutation
from services.banishment_site_roster_service import site_snapshot
from services.banishment_site_review_service import review_site
from services.state_revision_service import commit_revisioned

router = APIRouter(prefix='/game/sessions', tags=['game'])


@router.get('/{session_id}/banishment-return-site/{return_id}', response_model=SiteReviewView)
@serialized_gameplay_mutation
async def get_site(session_id: str, return_id: str, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    session = await get_session_or_404(session_id, db)
    view, _ = await site_snapshot(db, session, return_id, user_id=user_id)
    return view


@router.post('/{session_id}/banishment-return-site', response_model=SiteReviewResult)
@serialized_gameplay_mutation
async def confirm_site(session_id: str, request: SiteReviewCommand, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    session = await get_session_or_404(session_id, db)
    before = deepcopy(session.game_state)
    try:
        result = await review_site(db, session, request, user_id=user_id)
        changed = before != session.game_state
        if changed:
            await commit_revisioned(db, session, session_changed=True, combat_changed=False)
        else:
            await db.commit()
    except BaseException:
        await db.rollback()
        raise
    if changed:
        from schemas.ws_events import GameplayUpdated
        await broadcast_to_session(session, GameplayUpdated(reason='banishment_site_review').with_revisions(
            session_revision=session.session_revision, combat_revision=session.combat_revision))
    return {**result, 'session_revision': int(session.session_revision or 0)}
