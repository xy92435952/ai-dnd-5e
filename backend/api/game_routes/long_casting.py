"""Explicit long-spell commands; no model-generated costs, targets or time."""
from copy import deepcopy
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_user_id, get_session_or_404, assert_can_act, broadcast_to_session
from database import get_db
from models import Character, CombatState
from schemas.long_casting_command import MendingStart, MendingTouch, TactileSearch, LongCastingStep, LongCastingCancel
from schemas.long_casting_view import (
    LongCastingView, LongCastingResult, LongCastingReactionResult, MendingTouchResult, TactileSearchResult,
)
from schemas.long_casting_reaction import ExplorationCounterChoice
from services.gameplay_lock import serialized_gameplay_mutation

router = APIRouter(prefix='/game/sessions', tags=['game'])


async def _load(db, session_id, character_id, user_id):
    session = await get_session_or_404(session_id, db)
    await assert_can_act(session, user_id, character_id, db, require_current_turn=False, allow_incapacitated=True)
    caster = await db.get(Character, character_id)
    if caster is None or str(caster.session_id) != str(session.id):
        raise HTTPException(404, '角色不在当前战役。')
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session.id)
        .order_by(CombatState.created_at.desc())) if session.combat_active else None
    if session.combat_active and combat is None:
        raise HTTPException(409, '战斗状态尚未同步，请刷新。')
    return session, caster, combat


@router.get('/{session_id}/casting/{character_id}', response_model=LongCastingView)
@serialized_gameplay_mutation
async def get_casting_view(session_id: str, character_id: str, offset: int = Query(default=0, ge=0),
        limit: int = Query(default=50, ge=1, le=100), metamagic: Literal['distant', 'subtle'] | None = None,
        learning_source: str | None = Query(default=None, min_length=1, max_length=80),
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    from services.long_casting_player_service import long_casting_view
    session, caster, combat = await _load(db, session_id, character_id, user_id)
    return await long_casting_view(db, session, caster, combat, user_id=user_id, offset=offset, limit=limit,
        metamagic=metamagic, learning_source=learning_source)


async def _execute(db, session_id, req, user_id, operation):
    session, caster, combat = await _load(db, session_id, req.character_id, user_id)
    # Nested savepoints can flush ORM dirty flags before returning. Compare the
    # authoritative ledger too, so every committed spell step advances revisions.
    before = deepcopy(session.game_state)
    try:
        if operation == 'search':
            from services.tactile_search_service import search_objects
            result = await search_objects(db, session, caster, combat, req, user_id=user_id)
        elif operation == 'touch':
            from services.mending_touch_service import touch_mending_target
            result = await touch_mending_target(db, session, caster, combat, req, user_id=user_id)
        elif operation == 'start':
            from services.mending_service import start_mending
            result = await start_mending(db, session, req, user_id=user_id)
        elif operation == 'continue':
            from services.long_casting_action_service import resolve_long_casting_step
            result = await resolve_long_casting_step(db, session, req, user_id=user_id)
        elif operation == 'reaction':
            from services.exploration_counterspell_service import stage_choice
            result = await stage_choice(db, session, caster, req)
        else:
            from services.long_casting_player_service import cancel_casting_command
            result = await cancel_casting_command(db, session, caster, combat, req)
        changed = before != session.game_state or any(db.is_modified(obj, include_collections=True) for obj in db.dirty) or bool(db.new)
        if changed:
            from services.state_revision_service import commit_revisioned
            await commit_revisioned(db, session, session_changed=True, combat_changed=bool(combat))
        else:
            await db.commit()
    except BaseException:
        await db.rollback()
        raise
    if changed:
        from schemas.ws_events import GameplayUpdated, CombatUpdate
        await broadcast_to_session(session, GameplayUpdated(reason='long_casting').with_revisions(
            session_revision=session.session_revision, combat_revision=session.combat_revision))
        if combat:
            from api.combat._shared import _broadcast_combat
            await _broadcast_combat(session, combat, CombatUpdate(action='long_casting', actor_id=str(caster.id)), db=db)
    return {**result, 'session_revision': int(session.session_revision or 0), 'combat_revision': int(session.combat_revision or 0)}


@router.post('/{session_id}/casting/start', response_model=LongCastingResult)
@serialized_gameplay_mutation
async def start_casting(session_id: str, req: MendingStart, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    return await _execute(db, session_id, req, user_id, 'start')


@router.post('/{session_id}/casting/touch', response_model=MendingTouchResult)
@serialized_gameplay_mutation
async def touch_target(session_id: str, req: MendingTouch, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    return await _execute(db, session_id, req, user_id, 'touch')


@router.post('/{session_id}/casting/continue', response_model=LongCastingResult)
@serialized_gameplay_mutation
async def continue_casting(session_id: str, req: LongCastingStep, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    return await _execute(db, session_id, req, user_id, 'continue')


@router.post('/{session_id}/casting/search', response_model=TactileSearchResult)
@serialized_gameplay_mutation
async def search_nearby(session_id: str, req: TactileSearch, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    return await _execute(db, session_id, req, user_id, 'search')


@router.post('/{session_id}/casting/cancel', response_model=LongCastingResult)
@serialized_gameplay_mutation
async def cancel_casting(session_id: str, req: LongCastingCancel, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    return await _execute(db, session_id, req, user_id, 'cancel')


@router.post('/{session_id}/casting/reaction', response_model=LongCastingReactionResult,
    response_model_exclude_unset=True)
@serialized_gameplay_mutation
async def react_to_casting(session_id: str, req: ExplorationCounterChoice, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    return await _execute(db, session_id, req, user_id, 'reaction')
