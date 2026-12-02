from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.combat._shared import _broadcast_combat
from api.deps import (
    assert_can_act,
    assert_character_in_session,
    assert_session_access,
    get_session_or_404,
    get_user_id,
)
from database import get_db
from models import Character, CombatState, GameLog
from schemas.ws_events import CombatUpdate
from services.combat_concentration_end_service import end_concentration_for_character
from services.state_revision_service import commit_revisioned

from api.combat.mutation_route import CombatMutationRoute

router = APIRouter(prefix="/game", tags=["combat"], route_class=CombatMutationRoute)


class EndConcentrationRequest(BaseModel):
    character_id: str
    request_id: str | None = Field(default=None, min_length=1, max_length=128)
    combat_id: str | None = None


@router.post("/combat/{session_id}/concentration/end")
async def end_concentration(
    session_id: str,
    req: EndConcentrationRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """Voluntarily end a character's concentration without spending an action."""
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)

    character = await db.get(Character, req.character_id)
    if not character:
        raise HTTPException(404, "角色不存在")
    await assert_character_in_session(character, session, db)
    await assert_can_act(
        session,
        user_id,
        character.id,
        db,
        require_current_turn=False,
        allow_incapacitated=True,
    )

    from uuid import uuid4
    from services.combat_command_service import replay_for_current_operator, remember_combat_response
    from services.combat_banishment_return_command_service import command_frame, start_return_command, finish_return_command
    from services.combat_command_service import assert_no_pending_attack, assert_no_pending_smite, assert_no_pending_spell
    from services.combat_reaction_command_service import assert_no_pending_reaction
    from services.combat_boss_command_service import assert_no_pending_boss_window
    from api.combat._shared import _project_ai_control_prompts_for_user
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session_id))
    frame = command_frame(combat)
    payload = req.model_dump()
    if req.request_id:
        key = f'concentration_end:{req.request_id}'
        replay = await replay_for_current_operator(db, session, user_id, key, payload)
        if replay is not None:
            return replay
    elif frame and frame['kind'] == 'concentration_end' and frame['actor_id'] == str(character.id):
        return await replay_for_current_operator(db, session, user_id, frame['key'], frame['payload'])
    else:
        payload['request_id'] = str(uuid4())
        key = f"concentration_end:{payload['request_id']}"
    if req.combat_id and (not combat or req.combat_id != str(combat.id)):
        raise HTTPException(409, '结束专注所属战斗已经改变，请刷新。')
    if frame:
        raise HTTPException(409, '请先完成上一次返场结算。')
    assert_no_pending_boss_window(session)
    if combat:
        assert_no_pending_attack(combat)
        assert_no_pending_smite(combat)
        assert_no_pending_spell(combat)
        await assert_no_pending_reaction(db, combat)

    result = await end_concentration_for_character(db, session, character)
    response = result.to_response()
    dice_result = {
        "type": "concentration_end",
        "actor_id": character.id,
        "actor_name": character.name,
        "actor_state": result.actor_state,
        "caster_state": result.actor_state,
        "concentration_ended": result.ended,
        "concentration_spell_name": result.spell_name,
        "concentration_effect_updates": result.concentration_effect_updates,
        "ready_action_failed": result.ready_action_failed,
    }
    response_payload = {
        **response,
        "action": "concentration_end",
        "actor_id": character.id,
        "actor_name": character.name,
        "dice_result": dice_result,
        "special_action": dice_result,
    }

    if not result.ended:
        remember_combat_response(session, key=key, combat_id=str(combat.id) if combat else 'none',
            actor_id=str(character.id), payload=payload, response=response_payload)
        await commit_revisioned(db, session, session_changed=False, combat_changed=False)
        return await _project_ai_control_prompts_for_user(db, session, user_id, response_payload)

    from services.combat_disguise_service import SUBTLE_READY_OWNER
    private_disguise = bool((result.ready_action_failed or {}).get(SUBTLE_READY_OWNER))
    db.add(GameLog(
        session_id=session_id,
        role="system",
        content=result.narration,
        log_type="combat",
        dice_result=dice_result,
        visibility={'visible_to_user_ids': [str(user_id)]} if private_disguise else None,
    ))
    if combat:
        start_return_command(combat, kind='concentration_end', actor_id=character.id,
            key=key, payload=payload, response=response_payload)
        response_payload = await finish_return_command(db, session=session, combat=combat)
    else:
        remember_combat_response(session, key=key, combat_id='none', actor_id=str(character.id),
            payload=payload, response=response_payload)
    await commit_revisioned(db, session, session_changed=False, combat_changed=True)

    combat_result = await db.execute(
        select(CombatState)
        .where(CombatState.session_id == session_id)
        .order_by(CombatState.created_at.desc())
    )
    combat = combat_result.scalars().first()
    if combat:
        await _broadcast_combat(
            session,
            combat,
            CombatUpdate() if private_disguise else CombatUpdate(
                actor_id=character.id,
                actor_name=character.name,
                narration=result.narration,
                action="concentration_end",
                actor_state=response_payload['actor_state'],
                caster_state=response_payload['caster_state'],
                concentration_ended=result.ended,
                concentration_spell_name=result.spell_name,
                concentration_effect_updates=response_payload['concentration_effect_updates'],
                ready_action_failed=result.ready_action_failed,
                dice_result=response_payload['dice_result'],
                special_action=response_payload['special_action'],
                reaction_prompt=response_payload.get('reaction_prompt'),
                pending_save=response_payload.get('pending_save', False),
                pending_after_damage=response_payload.get('pending_after_damage', False),
                banishment_return=response_payload.get('banishment_return'),
            ),
            db=db,
        )

    return await _project_ai_control_prompts_for_user(db, session, user_id, response_payload)
