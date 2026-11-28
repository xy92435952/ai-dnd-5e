from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import assert_can_act, assert_character_access, get_user_id
from api.character_inventory_equipment import load_character_or_404
from database import get_db
from models import Session, CombatState
from schemas.character_requests import MageArmorCommand
from services.character_mutation_service import campaign_character_write
from services.gameplay_lock import gameplay_session_lock
from services.mage_armor_command_service import armor_options, resolve_armor_command

router = APIRouter(prefix='/characters', tags=['characters'])


@router.get('/{character_id}/mage-armor')
async def get_mage_armor_options(character_id: str, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    caster = await load_character_or_404(db, character_id, user_id=user_id)
    async with gameplay_session_lock(caster.session_id or f'character:{character_id}'):
        await db.refresh(caster)
        await assert_character_access(caster, user_id, db)
        session = await db.get(Session, caster.session_id) if caster.session_id else None
        if session:
            await db.refresh(session)
        reason = None
        if session:
            try:
                await assert_can_act(session, user_id, caster.id, db, require_current_turn=bool(session.combat_active))
            except HTTPException as exc:
                reason = str(exc.detail)
        combat = await db.scalar(select(CombatState).where(CombatState.session_id == session.id)
            .order_by(CombatState.created_at.desc())) if session and session.combat_active else None
        return await armor_options(db, session, caster, disabled_reason=reason, combat=combat)


@router.post('/{character_id}/mage-armor')
@campaign_character_write('item')
async def use_mage_armor(character_id: str, req: MageArmorCommand,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    caster = await load_character_or_404(db, character_id, user_id=user_id, write=True)
    session = await db.get(Session, caster.session_id) if caster.session_id else None
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session.id)
        .order_by(CombatState.created_at.desc())) if session and session.combat_active else None
    return await resolve_armor_command(db, session, caster, req, combat=combat, user_id=user_id)
