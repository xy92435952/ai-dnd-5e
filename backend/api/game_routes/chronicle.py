"""Viewer-scoped Chronicle reads and idempotent legacy awards."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from api.deps import assert_session_access, broadcast_to_session, get_session_or_404, get_user_id
from database import get_db
from schemas.chronicle import ChronicleCommemorateRequest, SessionChronicle
from schemas.ws_events import GameplayUpdated
from services.gameplay_lock import gameplay_session_lock
from services.session_chronicle_service import award_legacy, build_chronicle
from services.state_revision_service import commit_revisioned

router = APIRouter(prefix='/game', tags=['game'])


@router.get('/sessions/{session_id}/chronicle', response_model=SessionChronicle)
async def get_chronicle(session_id: str, db: AsyncSession = Depends(get_db),
                        user_id: str = Depends(get_user_id)):
    async with gameplay_session_lock(session_id):
        session = await get_session_or_404(session_id, db)
        await assert_session_access(session, user_id, db)
        chronicle, _ = await build_chronicle(db, session, user_id)
        return chronicle


@router.post('/sessions/{session_id}/chronicle/commemorate', response_model=SessionChronicle)
async def commemorate(session_id: str, req: ChronicleCommemorateRequest | None = None,
                      db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    async with gameplay_session_lock(session_id):
        session = await get_session_or_404(session_id, db)
        await assert_session_access(session, user_id, db)
        chronicle, characters = await build_chronicle(db, session, user_id)
        selected = req.character_id if req else None
        eligible = [honor for honor in chronicle.party_honors
                    if honor.can_commemorate and (selected is None or selected == honor.character_id)]
        if not eligible:
            raise HTTPException(403, '没有可由你铭刻人物志的本局角色。')
        awards = {}
        for honor in eligible:
            receipt = award_legacy(characters[honor.character_id], chronicle.header, honor)
            if receipt:
                awards[honor.character_id] = receipt
        if awards:
            state = session.game_state or {}
            session.game_state = {**state, 'chronicle_commemorations': {
                **(state.get('chronicle_commemorations') or {}), **awards,
            }}
            flag_modified(session, 'game_state')
            await commit_revisioned(db, session, session_changed=True, combat_changed=False)
            if session.is_multiplayer:
                await broadcast_to_session(session, GameplayUpdated(reason='chronicle_commemorated').with_revisions(
                    session_revision=session.session_revision))
        return chronicle
