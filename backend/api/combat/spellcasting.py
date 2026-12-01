"""Compatibility route backed by the same authoritative two-step spell command."""
from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from database import get_db
from api.deps import get_user_id
from api.combat.schemas import SpellRequest, SpellRollRequest, SpellConfirmRequest
from api.combat.spell_rolls import prepare_spell_command, spell_confirm
from api.combat.mutation_route import CombatMutationRoute
from schemas.combat_responses import CombatActionResult

router = APIRouter(prefix="/game", tags=["combat"], route_class=CombatMutationRoute)


@router.post("/combat/{session_id}/spell", response_model=CombatActionResult)
async def cast_spell(session_id: str, req: SpellRequest, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    prepared = await prepare_spell_command(session_id, SpellRollRequest(
        request_id=req.request_id, combat_id=req.combat_id,
        expected_turn_token=req.expected_turn_token, caster_id=req.caster_id,
        spell_name=req.spell_name, spell_level=req.spell_level,
        target_id=req.target_id, target_ids=req.target_ids, aoe_center=req.aoe_center,
        illusion_placement=req.illusion_placement,
        disguise_cast=req.disguise_cast, spell_resource=req.spell_resource,
        destination=req.destination, metamagic=req.metamagic,
        area_include_origin=req.area_include_origin,
        area_face_offset_ft=req.area_face_offset_ft,
        spell_damage_type=req.spell_damage_type,
    ), db, user_id, direct=True)
    result = await spell_confirm(session_id, SpellConfirmRequest(
        pending_spell_id=prepared["pending_spell_id"],
        use_bardic_inspiration=req.use_bardic_inspiration, bardic_target_id=req.bardic_target_id,
    ), db, user_id)
    return {**result, "spell_name": req.spell_name, "spell_level": req.spell_level,
            "spell_result": result.get("dice_result")}
