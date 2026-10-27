"""End combat after saved return consequences, keeping a replayable end intent."""
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models import CombatState
from api.deps import assert_session_access, get_session_or_404, get_user_id
from api.combat._shared import _assert_ai_combat_driver, _broadcast_combat, _release_turn_advance_lock, _project_ai_control_prompts_for_user
from schemas.combat_responses import EndTurnResult
from schemas.ws_events import CombatUpdate
from services.state_revision_service import commit_revisioned
from services.combat_command_service import combat_receipt, replay_combat_response, assert_no_pending_attack, assert_no_pending_spell, assert_no_pending_smite
from services.combat_reaction_command_service import assert_no_pending_reaction
from services.combat_boss_command_service import assert_no_pending_boss_window
from services.combat_banishment_return_command_service import (
    command_frame, start_return_command, save_command_frame, finish_return_command,
)
from api.combat.mutation_route import CombatMutationRoute

router = APIRouter(prefix="/game", tags=["combat"], route_class=CombatMutationRoute)


class EndCombatRequest(BaseModel):
    request_id: str = Field(min_length=1, max_length=128)
    combat_id: str


@router.post("/combat/{session_id}/end", response_model=EndTurnResult)
async def end_combat(session_id: str, req: EndCombatRequest | None = None,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    await _assert_ai_combat_driver(db, session, user_id)
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session_id))
    frame = command_frame(combat)
    payload = req.model_dump() if req else {'request_id': str(uuid4()), 'combat_id': str(combat.id) if combat else None}
    if not req and frame and frame['kind'] == 'end_combat':
        payload = frame['payload']
    key = f"end_combat:{payload['request_id']}"
    record = combat_receipt(session, key)
    if record:
        replay = replay_combat_response(record, payload)
        if not (frame and frame['key'] == key and frame.get('waiting_placement')):
            return await _project_ai_control_prompts_for_user(db, session, user_id, replay)
    if not session.combat_active and combat is None:
        return {'ok': True, 'combat_over': True, 'outcome': 'ended'}
    if not combat or (req and str(combat.id) != req.combat_id):
        raise HTTPException(409, '结束指令所属战斗已经改变，请刷新。')
    if frame and frame['key'] != key:
        raise HTTPException(409, '请先完成上一次返场结算。')
    assert_no_pending_boss_window(session)
    assert_no_pending_attack(combat)
    assert_no_pending_smite(combat)
    assert_no_pending_spell(combat)
    await assert_no_pending_reaction(db, combat)
    from services.combat_banishment_service import finish_combat_banishments
    from services.combat_banishment_return_hazard_service import _current_turn
    await finish_combat_banishments(db, session=session, combat=combat)
    if frame:
        # A placement-only wait permits freeing a square. It has no rolled or
        # selected child to invalidate when the board/turn changes meanwhile.
        frame['turn'] = _current_turn(combat)
        save_command_frame(combat, frame)
    else:
        start_return_command(combat, kind='end_combat', actor_id=session.player_character_id or '',
            key=key, payload=payload, response={'ok': True})
    response = await finish_return_command(db, session=session, combat=combat)
    await commit_revisioned(db, session, session_changed=True, combat_changed=True)
    if response['combat_over']:
        _release_turn_advance_lock(session_id)
    await _broadcast_combat(session, None if response['combat_over'] else combat,
        CombatUpdate(action='combat_end', combat_over=response['combat_over'], outcome=response['outcome'],
            reaction_prompt=response['reaction_prompt'], pending_save=response['pending_save'],
            banishment_return=response['banishment_return']), db=db)
    if not req and response['pending_return_placement']:
        # Compatibility for old clients that navigate on any successful /end.
        raise HTTPException(409, response['narration'])
    return await _project_ai_control_prompts_for_user(db, session, user_id, response)
