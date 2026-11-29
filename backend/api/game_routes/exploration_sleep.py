"""Player-selected exploration area spells checked against the current scene."""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import assert_can_act, get_session_or_404, get_user_id
from database import get_db
from models import Character
from schemas.exploration_sleep import (
    ConeDirection, ExplorationColorSprayCommand, ExplorationSleepCommand, ExplorationSleepResult, ExplorationSleepView,
)
from schemas.physical_damage import TouchPosition
from services.exploration_sleep_service import area_spell_view
from services.gameplay_lock import serialized_gameplay_mutation

router = APIRouter(prefix='/game/sessions', tags=['game'])


@router.get('/{session_id}/sleep/{character_id}', response_model=ExplorationSleepView)
@serialized_gameplay_mutation
async def get_sleep_aim(session_id: str, character_id: str,
        x: int | None = Query(None, ge=0, le=39), y: int | None = Query(None, ge=0, le=39),
        z: float | None = Query(None, ge=0, le=10000),
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    session = await get_session_or_404(session_id, db)
    await assert_can_act(session, user_id, character_id, db, require_current_turn=False, allow_incapacitated=True)
    caster = await db.get(Character, character_id)
    if caster is None:
        raise HTTPException(404, '角色不存在。')
    point = None
    if x is not None or y is not None or z is not None:
        if x is None or y is None:
            raise HTTPException(400, '请选择完整的睡眠术中心。')
        point = TouchPosition(x=x, y=y, z=z or 0)
    return await area_spell_view(db, session, caster, point)



@router.get('/{session_id}/color-spray/{character_id}', response_model=ExplorationSleepView)
@serialized_gameplay_mutation
async def get_color_spray_aim(session_id: str, character_id: str,
        direction: ConeDirection | None = None, include_origin: bool = False,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    session = await get_session_or_404(session_id, db)
    await assert_can_act(session, user_id, character_id, db, require_current_turn=False, allow_incapacitated=True)
    caster = await db.get(Character, character_id)
    if caster is None:
        raise HTTPException(404, '角色不存在。')
    return await area_spell_view(db, session, caster, direction,
        spell_name=ExplorationColorSprayCommand.spell_name, include_origin=include_origin)


@router.post('/{session_id}/sleep', response_model=ExplorationSleepResult)
@serialized_gameplay_mutation
async def cast_exploration_sleep(session_id: str, request: ExplorationSleepCommand,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    return await _cast_area_spell(session_id, request, db, user_id)


@router.post('/{session_id}/color-spray', response_model=ExplorationSleepResult)
@serialized_gameplay_mutation
async def cast_exploration_color_spray(session_id: str, request: ExplorationColorSprayCommand,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    return await _cast_area_spell(session_id, request, db, user_id)


async def _cast_area_spell(session_id, request, db, user_id):
    session = await get_session_or_404(session_id, db)
    await assert_can_act(session, user_id, request.character_id, db,
        require_current_turn=False, allow_incapacitated=True)
    caster = await db.get(Character, request.character_id)
    if caster is None:
        raise HTTPException(404, '角色不存在。')
    from services.exploration_sleep_command_service import run_area_command
    from services.state_revision_service import commit_revisioned

    try:
        result, changed = await run_area_command(db, session, caster, request, user_id)
        if changed:
            stamp = await commit_revisioned(db, session, session_changed=True, combat_changed=False)
        else:
            await db.commit()
    except BaseException:
        await db.rollback()
        raise
    if changed:
        from api.deps import broadcast_to_session
        from schemas.ws_events import GameplayUpdated
        await broadcast_to_session(session, GameplayUpdated(reason='character_changed').with_revisions(
            session_revision=stamp.session_revision, combat_revision=stamp.combat_revision))
    return result
