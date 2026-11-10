"""Authenticated death saves use the shared actor-turn resolution."""
from services.combat_reaction_command_service import assert_no_pending_reaction
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from api.combat._shared import _broadcast_combat, _assert_expected_turn_token
from api.combat.schemas import DeathSaveRequest
from api.combat.mutation_route import CombatMutationRoute
from api.deps import assert_can_act, assert_session_access, get_session_or_404, get_user_id
from database import get_db
from models import Character, CombatState
from schemas.combat_responses import DeathSaveResult
from schemas.ws_events import CombatUpdate
from services.bardic_inspiration_service import BardicInspirationError
from services.combat_command_service import replay_for_current_operator, assert_no_pending_smite, assert_no_pending_attack, assert_no_pending_spell
from services.combat_death_save_service import resolve_turn_death_save
from services.state_revision_service import commit_revisioned

router = APIRouter(prefix="/game", tags=["combat"], route_class=CombatMutationRoute)


@router.post("/combat/{session_id}/death-save", response_model=DeathSaveResult)
async def death_saving_throw(session_id: str, req: DeathSaveRequest,
    db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    key = f"death-save:{req.combat_id}:{req.expected_turn_token}:{req.character_id}"
    replay = await replay_for_current_operator(db, session, user_id, key,
        req.model_dump(exclude={"d20_value", "bardic_inspiration_roll"}))
    if replay is not None:
        return replay
    await assert_can_act(session, user_id, req.character_id, db, allow_incapacitated=True)
    from services.combat_boss_command_service import assert_no_pending_boss_window
    assert_no_pending_boss_window(session)
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session_id))
    if not session.combat_active or combat is None or str(combat.id) != req.combat_id:
        raise HTTPException(409, "死亡豁免所属战斗已经变化")
    _assert_expected_turn_token(combat, req.expected_turn_token, detail_prefix="Death save")
    assert_no_pending_attack(combat)
    assert_no_pending_smite(combat)
    if not (combat.turn_states or {}).get(str(req.character_id), {}).get('pending_indomitable'):
        await assert_no_pending_reaction(db, combat)
    assert_no_pending_spell(combat)
    char = await db.get(Character, req.character_id)
    try:
        result = resolve_turn_death_save(db, session, combat, char, use_bardic_inspiration=req.use_bardic_inspiration)
    except BardicInspirationError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    from services.encounter_objectives import automatic_objective
    if automatic_objective(combat) and not result.get('pending_save'):
        from services.combat_outcome_service import check_and_cleanup_combat_outcome
        from services.combat_service import CombatService
        from services.combat_command_service import remember_combat_response
        over, outcome = await check_and_cleanup_combat_outcome(
            db, session=session, session_id=session_id,
            enemies=list((session.game_state or {}).get('enemies', [])),
            check_combat_over=CombatService().check_combat_over,
        )
        result = {**result, 'combat_over': over, **({'outcome': outcome} if over else {})}
        remember_combat_response(session, key=key, combat_id=req.combat_id, actor_id=char.id,
            payload=req.model_dump(exclude={'d20_value', 'bardic_inspiration_roll'}), response=result)
    await commit_revisioned(db, session, session_changed=bool(result.get('combat_over')), combat_changed=True)
    await _broadcast_combat(session, combat, CombatUpdate(actor_id=str(char.id), actor_name=char.name,
        narration=result["narration"], action="death_save", target_id=str(char.id), target_name=char.name,
        target_state=result["target_state"], death_save=result["dice_result"], dice_result=result["dice_result"],
        special_action=result["dice_result"], combat_over=result.get('combat_over', False),
        outcome=result.get('outcome') if result.get('combat_over') else None), db=db)
    from api.combat._shared import _project_combat_event_for_user
    return await _project_combat_event_for_user(db, session, user_id, result)
