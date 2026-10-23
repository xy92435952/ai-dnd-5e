"""
api.combat.maneuvers — Battle Master maneuver combat endpoint.
"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models import CombatState, GameLog
from api.deps import assert_can_act, assert_session_access, get_session_or_404, get_user_id
from api.combat._shared import _broadcast_combat, _project_ai_control_prompts_for_user
from api.combat.schemas import ManeuverRequest
from schemas.combat_responses import CombatActionResult
from schemas.ws_events import CombatUpdate
from services.combat_maneuver_service import CombatManeuverError, resolve_maneuver
from services.state_revision_service import commit_revisioned, combat_revision_after_commit
from services.combat_command_service import (replay_for_current_operator, remember_combat_response,
    assert_no_pending_attack, assert_no_pending_spell, assert_no_pending_smite)
from services.combat_reaction_command_service import assert_no_pending_reaction
from services.combat_boss_command_service import assert_no_pending_boss_window
from services.combat_death_save_service import turn_token

from api.combat.mutation_route import CombatMutationRoute

router = APIRouter(prefix="/game", tags=["combat"], route_class=CombatMutationRoute)


@router.post("/combat/{session_id}/maneuver", response_model=CombatActionResult)
async def use_maneuver(
    session_id: str,
    req: ManeuverRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """
    Resolve a turn-bound maneuver and replay its original result on retry.
    """
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    payload = req.model_dump(exclude_none=True)
    receipt_key = f'maneuver:{req.request_id}'
    if req.request_id:
        replay = await replay_for_current_operator(db, session, user_id, receipt_key, payload)
        if replay is not None:
            return await _project_ai_control_prompts_for_user(db, session, user_id, replay)
    result_db = await db.execute(select(CombatState).where(CombatState.session_id == session_id))
    combat = result_db.scalars().first()
    if not session.combat_active or not combat or not combat.turn_order:
        raise HTTPException(400, '当前没有进行中的战斗。')
    current = combat.turn_order[(combat.current_turn_index or 0) % len(combat.turn_order)]
    actor_id = current.get('character_id')
    if req.request_id and (req.combat_id != str(combat.id) or req.expected_turn_token != turn_token(combat)
            or req.character_id != actor_id):
        raise HTTPException(409, '战技所属角色、战斗或回合已改变，请刷新。')
    await assert_can_act(session, user_id, actor_id, db)
    assert_no_pending_boss_window(session)
    assert_no_pending_attack(combat)
    assert_no_pending_spell(combat)
    assert_no_pending_smite(combat)
    await assert_no_pending_reaction(db, combat)

    try:
        result = await resolve_maneuver(
            db,
            session=session,
            combat=combat,
            maneuver_name=req.maneuver_name,
            target_id=req.target_id,
        )
    except CombatManeuverError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc

    result.payload.update(combat_id=str(combat.id), combat_revision=combat_revision_after_commit(db, session))
    if req.maneuver_name == 'rally' and result.payload.get('pending_maneuver'):
        from services.combat_rally_choice_service import bind_rally_origin
        bind_rally_origin(combat, req.target_id, receipt_key, payload)
    if req.maneuver_name == 'commanders':
        from services.combat_commanders_service import FRAME
        from services.combat_turn_state_service import get_turn_state, save_turn_state
        state = get_turn_state(combat, actor_id)
        state[FRAME] = {**state[FRAME], 'maneuver_origin': {'key': receipt_key, 'payload': payload}}
        save_turn_state(combat, actor_id, state)
    if req.request_id:
        remember_combat_response(session, key=receipt_key, combat_id=str(combat.id), actor_id=actor_id,
            payload=payload, response=result.payload)

    db.add(GameLog(
        session_id=session_id,
        role="system",
        content=result.narration,
        log_type="combat",
        dice_result=result.log_dice_result,
    ))
    await commit_revisioned(db, session, session_changed=False, combat_changed=True)
    await _broadcast_combat(
        session,
        combat,
        CombatUpdate(
            actor_id=result.payload.get("actor_id"),
            actor_name=result.payload.get("actor"),
            narration=result.narration,
            action="maneuver",
            maneuver=req.maneuver_name,
            target_id=result.payload.get("target_id"),
            target_name=result.payload.get("target_name"),
            target_state=result.payload.get("target_state"),
            dice_result=result.payload.get("dice_result"),
            special_action=result.payload.get("special_action"),
            class_resources=result.payload.get("class_resources"),
            reaction_prompt=result.payload.get('reaction_prompt'),
        ),
        db=db,
    )
    return await _project_ai_control_prompts_for_user(db, session, user_id, result.payload)
