from copy import deepcopy
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import assert_can_act, broadcast_to_session, get_session_or_404, get_user_id
from database import get_db
from models import Character
from schemas.exploration_approach import ApproachCommand, ApproachResult, ApproachView
from services.exploration_approach_service import approach_view, execute_approach
from services.gameplay_lock import serialized_gameplay_mutation

router = APIRouter(prefix='/game/sessions', tags=['game'])


async def _load(db, sid, actor_id, user_id):
    session = await get_session_or_404(sid, db)
    await assert_can_act(session, user_id, actor_id, db, require_current_turn=False, allow_incapacitated=True)
    actor = await db.get(Character, actor_id)
    if actor is None:
        raise HTTPException(404, '角色不存在。')
    return session, actor


@router.get('/{session_id}/approach/{character_id}', response_model=ApproachView)
@serialized_gameplay_mutation
async def get_approach(session_id: str, character_id: str, mode: Literal['walk', 'crawl'] = 'walk',
        offset: int = Query(default=0, ge=0), limit: int = Query(default=50, ge=1, le=100),
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    session, actor = await _load(db, session_id, character_id, user_id)
    return await approach_view(db, session, actor, mode=mode, offset=offset, limit=limit)


@router.post('/{session_id}/approach', response_model=ApproachResult)
@serialized_gameplay_mutation
async def approach(session_id: str, request: ApproachCommand,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    session, actor = await _load(db, session_id, request.character_id, user_id)
    before = deepcopy(session.game_state)
    try:
        result = await execute_approach(db, session, actor, request, user_id=user_id)
        changed = before != session.game_state or bool(db.new) or any(db.is_modified(obj, include_collections=True) for obj in db.dirty)
        if changed:
            from services.state_revision_service import commit_revisioned
            await commit_revisioned(db, session, session_changed=True, combat_changed=False)
        else:
            await db.commit()
    except BaseException:
        await db.rollback()
        raise
    if changed:
        from schemas.ws_events import GameplayUpdated
        await broadcast_to_session(session, GameplayUpdated(reason='exploration_approach').with_revisions(
            session_revision=session.session_revision, combat_revision=session.combat_revision))
    return {**result, 'session_revision': int(session.session_revision or 0)}
