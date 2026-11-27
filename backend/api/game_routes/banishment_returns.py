from copy import deepcopy

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import assert_can_act, broadcast_to_session, get_session_or_404, get_user_id
from database import get_db
from schemas.banishment_returns import WorldReturnCommand, WorldReturnView, WorldReturnResult
from services.gameplay_lock import serialized_gameplay_mutation
from services.world_banishment_return_service import return_view, execute_return
from services.state_revision_service import commit_revisioned

router = APIRouter(prefix='/game/sessions', tags=['game'])


async def _load(db, session_id, character_id, user_id):
    session = await get_session_or_404(session_id, db)
    await assert_can_act(session, user_id, character_id, db, require_current_turn=False, allow_incapacitated=True)
    from models import Character
    if await db.get(Character, character_id) is None:
        raise HTTPException(404, '当前角色不存在。')
    return session


@router.get('/{session_id}/banishment-returns/{character_id}', response_model=WorldReturnView)
@serialized_gameplay_mutation
async def get_returns(session_id: str, character_id: str, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    session = await _load(db, session_id, character_id, user_id)
    return await return_view(db, session, user_id, character_id=character_id)


@router.post('/{session_id}/banishment-returns', response_model=WorldReturnResult)
@serialized_gameplay_mutation
async def resolve_return(session_id: str, request: WorldReturnCommand,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    session = await _load(db, session_id, request.character_id, user_id)
    before = deepcopy(session.game_state)
    try:
        result = await execute_return(db, session, request, user_id=user_id)
        from services.counterspell_cutting_words_service import CHECK_CHOICES
        if (result.get('exploration_reaction_prompt') or {}).get('type') in CHECK_CHOICES:
            from services.exploration_reaction_service import refresh_world_counterspell_prompt
            result = {**result, 'exploration_reaction_prompt': await refresh_world_counterspell_prompt(
                db, session, result['exploration_reaction_prompt'])}
        changed = before != session.game_state or bool(db.new) or any(db.is_modified(obj, include_collections=True) for obj in db.dirty)
        if changed:
            await commit_revisioned(db, session, session_changed=True, combat_changed=False)
        else:
            await db.commit()
    except BaseException:
        await db.rollback()
        raise
    from schemas.ws_events import GameplayUpdated
    if changed:
        await broadcast_to_session(session, GameplayUpdated(reason='world_banishment_return').with_revisions(
            session_revision=session.session_revision, combat_revision=session.combat_revision))
    return {**result, 'session_revision': int(session.session_revision or 0)}
