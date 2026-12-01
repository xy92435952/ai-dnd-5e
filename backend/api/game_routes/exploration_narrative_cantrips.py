"""Explore an allowlisted cantrip, or read its actor-scoped effects and targets."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import assert_can_act, broadcast_to_session, get_session_or_404, get_user_id
from database import get_db
from models import Character, CombatState
from schemas.narrative_cantrip import (
    AppearanceInteraction, CantripIntent, CantripResult, CantripView, DisguiseSelfCast,
    EndExplorationConcentration, ExplorationCureWoundsCast,
    ExplorationDispelCast, ExplorationHideousLaughterCast, IllusionInteraction,
)
from schemas.ws_events import GameplayUpdated
from services.exploration_illusion_service import interact_illusion
from services.exploration_disguise_service import cast_disguise, project_appearances
from services.exploration_dispel_service import cast_dispel, project_dispel
from services.exploration_cure_wounds_service import cast_cure_wounds, project_cure_wounds
from services.exploration_control_spell_service import cast_laughter, project_laughter
from services.exploration_concentration_command_service import end_exploration_concentration, project_concentration
from services.exploration_narrative_cantrip_service import cast_cantrip, view_cantrips
from services.gameplay_lock import serialized_gameplay_mutation

router = APIRouter(prefix='/game/sessions', tags=['game'])


async def caster_for(db, session, user_id, character_id):
    await assert_can_act(session, user_id, character_id, db, require_current_turn=False, allow_incapacitated=True)
    caster = await db.get(Character, character_id)
    if caster is None:
        raise HTTPException(404, '角色不存在。')
    return caster


@router.get('/{session_id}/narrative-cantrip/{character_id}', response_model=CantripView)
@serialized_gameplay_mutation
async def get_narrative_cantrips(session_id: str, character_id: str,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    session = await get_session_or_404(session_id, db)
    caster = await caster_for(db, session, user_id, character_id)
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session.id)) if session.combat_active else None
    view = view_cantrips(session, caster, combat)
    await project_appearances(db, session, caster, view, combat)
    if not session.combat_active:
        await project_dispel(db, session, caster, view)
        await project_cure_wounds(db, session, caster, view)
        await project_laughter(db, session, caster, view)
        view.concentration = project_concentration(session, caster)
    return view


@router.post('/{session_id}/narrative-cantrip', response_model=CantripResult)
@serialized_gameplay_mutation
async def cast_narrative_cantrip(session_id: str,
        request: (CantripIntent | IllusionInteraction | DisguiseSelfCast | AppearanceInteraction
                  | ExplorationDispelCast | ExplorationCureWoundsCast | ExplorationHideousLaughterCast
                  | EndExplorationConcentration),
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    session = await get_session_or_404(session_id, db)
    caster = await caster_for(db, session, user_id, request.character_id)
    try:
        if isinstance(request, (IllusionInteraction, AppearanceInteraction)):
            result, stamp = await interact_illusion(db, session, caster, request, user_id)
        elif isinstance(request, DisguiseSelfCast):
            result, stamp = await cast_disguise(db, session, caster, request, user_id)
        elif isinstance(request, ExplorationDispelCast):
            result, stamp = await cast_dispel(db, session, caster, request, user_id)
        elif isinstance(request, ExplorationCureWoundsCast):
            result, stamp = await cast_cure_wounds(db, session, caster, request, user_id)
        elif isinstance(request, ExplorationHideousLaughterCast):
            result, stamp = await cast_laughter(db, session, caster, request, user_id)
        elif isinstance(request, EndExplorationConcentration):
            result, stamp = await end_exploration_concentration(db, session, caster, request)
        else:
            result, stamp = await cast_cantrip(db, session, caster, request, user_id)
        await db.commit()
    except BaseException:
        await db.rollback()
        raise
    if stamp:
        await broadcast_to_session(session, GameplayUpdated(reason='character_changed').with_revisions(
            session_revision=stamp.session_revision, combat_revision=stamp.combat_revision))
    return result
