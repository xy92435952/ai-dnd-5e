from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_user_id
from api.character_inventory_equipment import load_character_or_404
from database import get_db
from models import Session
from schemas.character_requests import KnowYourEnemyRequest
from services.character_mutation_service import campaign_character_write
from services.know_your_enemy_service import observation_options, observe_enemy

router = APIRouter(prefix='/characters', tags=['characters'])


@router.get('/{character_id}/know-your-enemy')
async def get_observation_options(character_id: str, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    actor = await load_character_or_404(db, character_id, user_id=user_id, write=True)
    session = await db.get(Session, actor.session_id) if actor.session_id else None
    return await observation_options(db, session, actor)


@router.post('/{character_id}/know-your-enemy')
@campaign_character_write()
async def use_know_your_enemy(character_id: str, req: KnowYourEnemyRequest,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    actor = await load_character_or_404(db, character_id, user_id=user_id, write=True)
    session = await db.get(Session, actor.session_id) if actor.session_id else None
    return await observe_enemy(db, session, actor, req)
