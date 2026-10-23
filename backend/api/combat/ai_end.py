"""
api.combat.ai_end — end-combat endpoint.
"""
from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models import CombatState, GameLog
from api.deps import assert_session_access, get_session_or_404, get_user_id
from api.combat._shared import _assert_ai_combat_driver, _broadcast_combat, _release_turn_advance_lock
from schemas.combat_responses import EndTurnResult
from schemas.ws_events import CombatUpdate
from services.state_revision_service import commit_revisioned

from api.combat.mutation_route import CombatMutationRoute

router = APIRouter(prefix="/game", tags=["combat"], route_class=CombatMutationRoute)


@router.post("/combat/{session_id}/end", response_model=EndTurnResult)
async def end_combat(
    session_id: str,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    await _assert_ai_combat_driver(db, session, user_id)
    was_combat_active = bool(session.combat_active)
    combat_result = await db.execute(select(CombatState).where(CombatState.session_id == session_id))
    combat = combat_result.scalars().first()
    if not was_combat_active and combat is None:
        return {"ok": True}

    from services.combat_banishment_service import finish_combat_banishments
    if combat and not await finish_combat_banishments(db, session=session, combat=combat):
        # Ending concentration is durable even if every return square is occupied.
        # Keep the battle and signal failure so the client stays on this board.
        await commit_revisioned(db, session, session_changed=True, combat_changed=True)
        from api.combat._shared import _build_combat_snapshot
        snapshot = await _build_combat_snapshot(db, session, combat)
        await _broadcast_combat(session, combat, CombatUpdate(combat=snapshot), db=db)
        from fastapi import HTTPException
        raise HTTPException(409, '专注已结束，仍有放逐目标等待返场空格，请先腾出位置。')
    from services.encounter_objectives import settle_objective
    encounter_result = await settle_objective(db, session, combat, aborted=True) if combat else None
    from services.combat_rescue_service import clear_rescue_links
    await clear_rescue_links(db,session)
    from services.combat_source_maneuver_service import expire_source_maneuvers
    await expire_source_maneuvers(db, session, combat, clear=True)
    from services.combat_absorb_elements_service import clear_combat_absorb_elements
    await clear_combat_absorb_elements(db, session)
    session.combat_active = False
    if combat:
        await db.delete(combat)
    if not encounter_result:
        db.add(GameLog(session_id=session_id, role="system",
                       content="⚔️ 战斗结束，队伍继续前进。", log_type="system"))
    await commit_revisioned(db, session, session_changed=True, combat_changed=True)
    _release_turn_advance_lock(session_id)
    await _broadcast_combat(
        session,
        None,
        CombatUpdate(combat=None, combat_over=True, outcome="ended"),
        db=db,
    )
    return {"ok": True}
