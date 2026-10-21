"""Compatibility route backed by the same authoritative two-step spell command."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from database import get_db
from api.deps import get_user_id
from api.combat.schemas import SpellRequest, SpellRollRequest, SpellConfirmRequest
from api.combat.spell_rolls import spell_roll, spell_confirm
from api.combat.mutation_route import CombatMutationRoute
from services.spell_service import spell_service
from services.combat_spell_roll_service import spell_requires_attack_roll
from schemas.combat_responses import CombatActionResult

router = APIRouter(prefix="/game", tags=["combat"], route_class=CombatMutationRoute)


@router.post("/combat/{session_id}/spell", response_model=CombatActionResult)
async def cast_spell(session_id: str, req: SpellRequest, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    spell = spell_service.get(req.spell_name)
    if spell and spell_requires_attack_roll(req.spell_name, spell) and not spell.get("aoe"):
        raise HTTPException(400, "该法术需要先进行法术攻击检定，请使用 spell-roll 流程")
    prepared = await spell_roll(session_id, SpellRollRequest(
        request_id=req.request_id, combat_id=req.combat_id,
        expected_turn_token=req.expected_turn_token, caster_id=req.caster_id,
        spell_name=req.spell_name, spell_level=req.spell_level,
        target_id=req.target_id, target_ids=req.target_ids, aoe_center=req.aoe_center,
        destination=req.destination, metamagic=req.metamagic,
    ), db, user_id)
    result = await spell_confirm(session_id, SpellConfirmRequest(
        pending_spell_id=prepared["pending_spell_id"],
        use_bardic_inspiration=req.use_bardic_inspiration, bardic_target_id=req.bardic_target_id,
    ), db, user_id)
    return {**result, "spell_name": req.spell_name, "spell_level": req.spell_level,
            "spell_result": result.get("dice_result")}
